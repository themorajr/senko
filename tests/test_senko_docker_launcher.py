from __future__ import annotations

import ipaddress
import sys
from typing import TYPE_CHECKING, Any

from docker.errors import NotFound

from senko.api.docker_launcher import (
    DockerLauncher,
    container_name,
    launcher_from_env,
    reach_host,
    subnet_conflicts,
    target_ips,
    worker_argv,
)
from senko.api.runs import LocalLauncher, RunSpec


if TYPE_CHECKING:
    from pathlib import Path


class FakeContainer:
    def __init__(self, name: str, labels: dict[str, str], status: str = "running") -> None:
        self.name = name
        self.labels = labels
        self.status = status
        self.exit_code = 0
        self.removed = False
        self.signals: list[str | None] = []

    @property
    def attrs(self) -> dict[str, Any]:
        return {"State": {"Status": self.status, "ExitCode": self.exit_code}}

    def reload(self) -> None:
        pass

    def remove(self, force: bool = False) -> None:  # noqa: ARG002
        self.removed = True

    def kill(self, signal: str | None = None) -> None:
        self.signals.append(signal)
        self.status = "exited"
        self.exit_code = 130

    def wait(self, timeout: int | None = None) -> dict[str, int]:  # noqa: ARG002
        return {"StatusCode": self.exit_code}


class FakeContainers:
    def __init__(self) -> None:
        self.by_name: dict[str, FakeContainer] = {}
        self.run_kwargs: list[dict[str, Any]] = []

    def run(self, **kwargs: Any) -> FakeContainer:
        self.run_kwargs.append(kwargs)
        box = FakeContainer(kwargs["name"], kwargs["labels"])
        self.by_name[box.name] = box
        return box

    def get(self, name: str) -> FakeContainer:
        box = self.by_name.get(name)
        if box is None or box.removed:
            raise NotFound(name)
        return box

    def list(self, all: bool = False, filters: dict[str, str] | None = None) -> list[Any]:  # noqa: A002, ARG002
        label = (filters or {}).get("label", "")
        key, _, value = label.partition("=")
        return [b for b in self.by_name.values() if b.labels.get(key) == value and not b.removed]


class FakeNetworks:
    def __init__(self) -> None:
        self.created: list[str] = []

    def get(self, name: str) -> None:
        if name not in self.created:
            raise NotFound(name)

    def create(self, name: str, **_: Any) -> None:
        self.created.append(name)


class FakeDocker:
    def __init__(self) -> None:
        self.containers = FakeContainers()
        self.networks = FakeNetworks()


def _spec(tmp_path: Path, run_id: str = "run_abc") -> RunSpec:
    workdir = tmp_path / "runs" / run_id
    return RunSpec(
        run_id=run_id,
        workdir=workdir,
        argv=[sys.executable, "-c", "from strix.interface.main import main; main()", "-n"],
        env={"STRIX_LLM": "openai/gpt", "LLM_API_BASE": "http://localhost:4000/v1"},
        files={"instruction.md": "# hi\n", "guard.json": "{}"},
    )


def _launcher(tmp_path: Path, **env: str) -> tuple[DockerLauncher, FakeDocker]:
    docker = FakeDocker()
    environ = {"SENKO_DATA_VOLUME": "senko-data", **env}
    return DockerLauncher(tmp_path, client=docker, environ=environ), docker


def test_reach_host_rewrites_loopback_only() -> None:
    assert reach_host("http://localhost:4000/v1") == "http://host.docker.internal:4000/v1"
    assert reach_host("http://127.0.0.1/v1") == "http://host.docker.internal/v1"
    assert reach_host("https://u:p@localhost:8443/x") == "https://u:p@host.docker.internal:8443/x"
    assert reach_host("https://api.openai.com/v1") == "https://api.openai.com/v1"
    assert reach_host("") == ""


def test_container_name_and_argv() -> None:
    assert container_name("run_1a2b") == "senko-run-run_1a2b"
    assert container_name("a/b c") == "senko-run-a-b-c"
    assert worker_argv([sys.executable, "-c", "x"]) == ["python", "-c", "x"]
    assert worker_argv(["senko", "-n"]) == ["senko", "-n"]


def test_start_creates_one_worker_per_run(tmp_path: Path) -> None:
    launcher, docker = _launcher(tmp_path, STRIX_SANDBOX_MEM_LIMIT="4g", SENKO_WORKER_CPUS="2")
    spec = _spec(tmp_path)
    handle = launcher.start(spec)

    assert handle == "docker:senko-run-run_abc"
    assert (spec.workdir / "instruction.md").read_text() == "# hi\n"
    assert docker.networks.created == ["senko-runs"]
    kwargs = docker.containers.run_kwargs[0]
    assert kwargs["image"] == "senko-worker:latest"
    assert kwargs["network"] == "senko-runs"
    assert kwargs["working_dir"] == spec.workdir.resolve().as_posix()
    assert kwargs["volumes"]["senko-data"]["bind"] == tmp_path.resolve().as_posix()
    assert kwargs["volumes"]["/var/run/docker.sock"]["bind"] == "/var/run/docker.sock"
    assert kwargs["labels"]["senko.run-id"] == "run_abc"
    assert kwargs["init"] is True
    assert kwargs["nano_cpus"] == 2_000_000_000
    command = kwargs["command"]
    assert command[:2] == ["sh", "-c"]
    assert "engine.log" in command[2]
    assert command[4:6] == ["python", "-c"]
    env = kwargs["environment"]
    assert env["STRIX_IMAGE"] == "senko-sandbox:latest"
    assert env["STRIX_DOCKER_SANDBOX_NETWORK"] == "senko-runs"
    assert env["STRIX_RUN_ID"] == "run_abc"
    assert env["LLM_API_BASE"] == "http://host.docker.internal:4000/v1"
    assert env["STRIX_SANDBOX_MEM_LIMIT"] == "4g"


def test_poll_reads_exit_code_and_cleans_up(tmp_path: Path) -> None:
    launcher, docker = _launcher(tmp_path)
    handle = launcher.start(_spec(tmp_path))
    sandbox = FakeContainer("busy_brown", {"strix-run-id": "run_abc"})
    docker.containers.by_name[sandbox.name] = sandbox

    assert launcher.poll(handle) is None
    worker = docker.containers.by_name["senko-run-run_abc"]
    worker.status, worker.exit_code = "exited", 2
    assert launcher.poll(handle) == 2
    assert worker.removed
    assert sandbox.removed
    assert launcher.poll(handle) == 2  # remembered after the container is gone
    assert launcher.poll("docker:senko-run-unknown") == -1


def test_stop_sends_sigint(tmp_path: Path) -> None:
    launcher, docker = _launcher(tmp_path)
    handle = launcher.start(_spec(tmp_path))
    launcher.stop(handle)
    assert docker.containers.by_name["senko-run-run_abc"].signals == ["SIGINT"]
    launcher.stop(handle)  # already exited: nothing more
    assert docker.containers.by_name["senko-run-run_abc"].signals == ["SIGINT"]


def test_start_replaces_stale_container(tmp_path: Path) -> None:
    launcher, docker = _launcher(tmp_path)
    launcher.start(_spec(tmp_path))
    first = docker.containers.by_name["senko-run-run_abc"]
    launcher.start(_spec(tmp_path))
    assert first.removed
    assert len(docker.containers.run_kwargs) == 2


def test_workdir_must_be_inside_data_dir(tmp_path: Path) -> None:
    launcher, _ = _launcher(tmp_path / "data")
    try:
        launcher.container_kwargs(_spec(tmp_path / "elsewhere"))
    except ValueError as exc:
        assert "outside the data dir" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_launcher_from_env(tmp_path: Path) -> None:
    assert isinstance(launcher_from_env(tmp_path, {}), LocalLauncher)
    assert isinstance(launcher_from_env(tmp_path, {"SENKO_LAUNCHER": "local"}), LocalLauncher)
    docker = launcher_from_env(tmp_path, {"SENKO_LAUNCHER": "docker", "SENKO_RUN_NETWORK": "n1"})
    assert isinstance(docker, DockerLauncher)
    assert docker.network == "n1"
    assert docker.data_volume == str(tmp_path.resolve())


def _net(name: str, subnet: str, members: tuple[str, ...] = ()) -> dict[str, Any]:
    containers = {f"c{i}": {"IPv4Address": f"{ip}/20"} for i, ip in enumerate(members)}
    return {"Name": name, "IPAM": {"Config": [{"Subnet": subnet}]}, "Containers": containers}


def test_target_ips_takes_ip_literals_only() -> None:
    argv = [
        "python",
        "-n",
        "--target",
        "http://192.168.10.88:3388/login",
        "--target",
        "10.0.0.5",
        "--target",
        "example.com",
        "--target",
        "/sources/app",
        "--target",
        "http://localhost:3000",
        "--target",
        "[fd00::5]:80",
    ]
    assert target_ips(argv) == [
        ipaddress.ip_address("192.168.10.88"),
        ipaddress.ip_address("10.0.0.5"),
        ipaddress.ip_address("fd00::5"),
    ]


def test_subnet_conflicts_names_the_hiding_network() -> None:
    ips = target_ips(["--target", "http://192.168.10.88:3388"])
    networks = [
        _net("perf_default", "192.168.0.0/20"),
        _net("senko-runs", "192.168.0.0/16"),  # the run's own network: skipped
        _net("lab-net", "192.168.128.0/20"),
    ]
    problems = subnet_conflicts(ips, networks, {"senko-runs"})
    assert problems == ["192.168.10.88 is inside Docker network perf_default (192.168.0.0/20)"]


def test_subnet_conflicts_allows_a_container_target() -> None:
    ips = target_ips(["--target", "192.168.0.7"])
    assert subnet_conflicts(ips, [_net("lab", "192.168.0.0/20", ("192.168.0.7",))], set()) == []


def test_start_refuses_a_hidden_target(tmp_path: Path) -> None:
    class Net:
        def __init__(self, attrs: dict[str, Any]) -> None:
            self.attrs = attrs

        def reload(self) -> None:
            pass

    launcher, docker = _launcher(tmp_path)
    docker.networks.list = lambda: [Net(_net("perf_default", "192.168.0.0/20"))]  # type: ignore[attr-defined]
    spec = _spec(tmp_path)
    spec.argv += ["--target", "http://192.168.10.88:3388"]
    try:
        launcher.start(spec)
    except RuntimeError as exc:
        assert "perf_default" in str(exc)
    else:
        raise AssertionError("start should refuse the target")
    assert docker.containers.run_kwargs == []
