"""Run every Senko scan in its own Docker container.

``DockerLauncher`` implements the same ``Launcher`` protocol as ``LocalLauncher``
(``start`` / ``poll`` / ``stop``), so the API does not care which one it uses.

How a run is laid out::

    senko-api  ──(docker socket)──>  senko-run-<run id>   (senko-worker image)
                                           │ engine (strix) ──(docker socket)──>
                                           └──────────────>  sandbox container (senko-sandbox image)

- The worker mounts the same data volume as the API, at the same path, so the
  run directory (``<data>/runs/<run id>/``) and everything the engine writes
  under ``strix_runs/`` is visible to the API exactly as with ``LocalLauncher``.
- The worker and its sandbox share one Docker network (``senko-runs`` by default):
  the engine reaches the sandbox's tool server by container IP on that network,
  which works from inside a container, unlike a host port published on 127.0.0.1.
- The API is NOT on that network (v0.8.1): a sandbox runs whatever the agent types,
  so it must not reach the API. The worker also joins the API's own network
  (``SENKO_CONTROL_NETWORK``, ``senko-control`` in docker-compose.yml) to report to
  the Blackboard; the sandbox stays on ``senko-runs`` only.
- Before a run starts (v0.8.2), every IP address given as ``--target`` is checked
  against the subnets of the host's other Docker networks. A network that covers
  the target (e.g. a leftover 192.168.0.0/20 when the lab is 192.168.50.20) makes
  Docker route the target's traffic into that bridge, so the agents could never
  reach it: the run fails at once with the network's name instead.
- The handle is the worker container's name, so a run survives an API restart:
  the API finds the container again and reads its exit code.

Configuration (environment of the API process, all optional):

``SENKO_WORKER_IMAGE``     worker image (default ``senko-worker:latest``)
``SENKO_SANDBOX_IMAGE``    tool sandbox image the engine starts (default ``senko-sandbox:latest``)
``SENKO_RUN_NETWORK``      network shared by a worker and its sandbox (default ``senko-runs``)
``SENKO_CONTROL_NETWORK``  network the worker also joins to reach the API (unset = none)
``SENKO_DATA_VOLUME``      named volume or host path holding the data dir
                           (default: the data dir itself, bind-mounted)
``SENKO_DOCKER_SOCKET``    socket path given to the worker (default ``/var/run/docker.sock``)
``SENKO_WORKER_MEM_LIMIT`` / ``SENKO_WORKER_CPUS``  optional caps on each worker
``STRIX_SANDBOX_*``        passed through to the engine (sandbox CPU/memory/log limits)
``SENKO_SOURCES_HOST``     whitebox: the sources folder as the Docker host names it
                           (default: read from the API container's own mount of
                           ``SENKO_SOURCES_DIR``, so it is rarely needed)

Whitebox runs: the source folder (``RunSpec.sources``, e.g. ``/sources/app`` inside
the API container) is mounted read-only into the worker at the same path, and the
engine gets ``STRIX_BIND_SOURCE_MAP=/sources/app=<host path>``: the engine bind
mounts it into its tool sandbox, and the Docker daemon resolves bind sources on
the host (``C:\\...`` on Docker Desktop shows up as ``/run/desktop/mnt/host/c/...``).
"""

from __future__ import annotations

import contextlib
import ipaddress
import itertools
import logging
import os
import re
import secrets
import socket
import sys
import threading
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit


if TYPE_CHECKING:
    from collections.abc import Mapping

    from senko.api.runs import RunSpec


logger = logging.getLogger(__name__)

HANDLE_PREFIX = "docker:"
RUN_LABEL = "senko.run-id"
SANDBOX_RUN_LABEL = "strix-run-id"  # set by strix.runtime.docker_client from STRIX_RUN_ID
DEFAULT_WORKER_IMAGE = "senko-worker:latest"
DEFAULT_SANDBOX_IMAGE = "senko-sandbox:latest"
DEFAULT_NETWORK = "senko-runs"
DEFAULT_SOCKET = "/var/run/docker.sock"
STOP_GRACE_SECONDS = 30
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}  # nosec B104 - matched, not bound
_PASSTHROUGH_PREFIXES = ("STRIX_SANDBOX_", "STRIX_DOCKER_SANDBOX_DEVICES")


def container_name(run_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "-", run_id).strip("-.") or "run"
    return f"senko-run-{safe}"


def reach_host(url: str) -> str:
    """Point a loopback URL at the Docker host.

    A gateway saved as ``http://localhost:4000`` means "this machine" to the
    operator, but inside the worker container localhost is the container
    itself. ``host.docker.internal`` is mapped to the host gateway on every
    worker, so the same gateway stays reachable.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return url
    netloc = "host.docker.internal"
    if parts.port:
        netloc += f":{parts.port}"
    if parts.username:
        auth = parts.username + (f":{parts.password}" if parts.password else "")
        netloc = f"{auth}@{netloc}"
    return urlunsplit(parts._replace(netloc=netloc))


def join_host_path(base: str, rest: str) -> str:
    """``base`` + ``rest`` (POSIX), keeping a Windows-style base's backslashes."""
    rest = rest.strip("/")
    if not rest:
        return base
    if "\\" in base and "/" not in base:
        return base.rstrip("\\") + "\\" + rest.replace("/", "\\")
    return base.rstrip("/") + "/" + rest


def host_path_from_mounts(path: str, mounts: list[dict[str, Any]]) -> str | None:
    """Where ``path`` (inside this container) lives on the Docker host, from its mounts."""
    best: tuple[int, str] | None = None
    for mount in mounts:
        dest = str(mount.get("Destination") or "").rstrip("/") or "/"
        source = str(mount.get("Source") or "")
        if not source or mount.get("Type") not in ("bind", "volume", None):
            continue
        inside = path == dest or path.startswith(dest.rstrip("/") + "/")
        if inside and (best is None or len(dest) > best[0]):
            best = (len(dest), join_host_path(source, path[len(dest) :]))
    return best[1] if best else None


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def target_ips(argv: list[str]) -> list[IPAddress]:
    """IP addresses given literally as ``--target`` (URL, ``host:port`` or bare IP)."""
    found: list[IPAddress] = []
    for flag, value in itertools.pairwise(argv):
        if flag != "--target":
            continue
        try:
            host = urlsplit(value if "://" in value else f"//{value}").hostname or ""
            ip = ipaddress.ip_address(host)
        except ValueError:
            continue  # a host name or a source folder
        if not ip.is_loopback and not ip.is_unspecified and ip not in found:
            found.append(ip)
    return found


def subnet_conflicts(
    ips: list[IPAddress], networks: list[dict[str, Any]], skip: set[str]
) -> list[str]:
    """Docker networks (inspect data) whose subnet covers a target IP.

    Such a network gets a route on the Docker host (the Docker Desktop VM), so a
    container's traffic to that IP goes into the bridge instead of out to the LAN.
    Networks in ``skip`` (the run's own) and a target that is a container on that
    network are left out.
    """
    problems: list[str] = []
    for net in networks:
        name = str(net.get("Name") or "")
        if name in skip:
            continue
        members = {
            str(c.get(key) or "").split("/")[0]
            for c in (net.get("Containers") or {}).values()
            for key in ("IPv4Address", "IPv6Address")
        }
        for config in (net.get("IPAM") or {}).get("Config") or []:
            try:
                subnet = ipaddress.ip_network(str(config.get("Subnet") or ""), strict=False)
            except ValueError:
                continue
            problems.extend(
                f"{ip} is inside Docker network {name} ({subnet})"
                for ip in ips
                if ip.version == subnet.version and ip in subnet and str(ip) not in members
            )
    return problems


def worker_argv(argv: list[str]) -> list[str]:
    """The engine command as the worker runs it (its own ``python``, not the API's)."""
    if argv and argv[0] == sys.executable:
        return ["python", *argv[1:]]
    return list(argv)


class DockerLauncher:
    """Starts one worker container per run through the Docker API."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        worker_image: str | None = None,
        sandbox_image: str | None = None,
        network: str | None = None,
        data_volume: str | None = None,
        docker_socket: str | None = None,
        client: Any = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        env: Mapping[str, str] = os.environ if environ is None else environ
        self.data_dir = Path(data_dir).resolve()
        self.worker_image = worker_image or env.get("SENKO_WORKER_IMAGE") or DEFAULT_WORKER_IMAGE
        self.sandbox_image = (
            sandbox_image or env.get("SENKO_SANDBOX_IMAGE") or DEFAULT_SANDBOX_IMAGE
        )
        self.network = network or env.get("SENKO_RUN_NETWORK") or DEFAULT_NETWORK
        self.control_network = env.get("SENKO_CONTROL_NETWORK", "").strip() or None
        self.data_volume = data_volume or env.get("SENKO_DATA_VOLUME") or str(self.data_dir)
        self.docker_socket = docker_socket or env.get("SENKO_DOCKER_SOCKET") or DEFAULT_SOCKET
        self.mem_limit = env.get("SENKO_WORKER_MEM_LIMIT", "").strip() or None
        self.cpus = env.get("SENKO_WORKER_CPUS", "").strip() or None
        self.sources_host = env.get("SENKO_SOURCES_HOST", "").strip() or None
        self.sources_dir = env.get("SENKO_SOURCES_DIR", "").strip() or None
        self.passthrough = {
            k: v for k, v in env.items() if k.startswith(_PASSTHROUGH_PREFIXES) and v.strip()
        }
        self._client = client
        self._lock = threading.Lock()
        self._exit_codes: dict[str, int] = {}

    # -- docker plumbing ---------------------------------------------------

    @property
    def client(self) -> Any:
        if self._client is None:
            from strix.runtime.docker_connection import connect_docker  # noqa: PLC0415

            self._client = connect_docker()
        return self._client

    def _ensure_network(self) -> None:
        from docker.errors import NotFound  # noqa: PLC0415

        try:
            self.client.networks.get(self.network)
        except NotFound:
            logger.info("creating run network %s", self.network)
            self.client.networks.create(self.network, driver="bridge", labels={"senko": "runs"})

    def check_targets(self, spec: RunSpec) -> None:
        """Fail early when another Docker network hides a target IP (see module doc)."""
        self.check_addresses(target_ips(spec.argv))

    def check_addresses(self, ips: list[IPAddress]) -> None:
        if not ips:
            return
        try:
            networks = []
            for net in self.client.networks.list():
                net.reload()  # the list omits attached containers
                networks.append(net.attrs)
        except Exception:  # noqa: BLE001 - a check only: never block a run on it
            logger.warning("could not list Docker networks to check the targets", exc_info=True)
            return
        problems = subnet_conflicts(ips, networks, {self.network})
        if problems:
            msg = (
                "; ".join(problems) + ". Docker routes that address into the network, so "
                "the scan cannot reach it. Remove the network if it is unused "
                "(docker network rm <name>, or docker compose -p <project> down), and set "
                "default-address-pools in Docker's engine settings to a range your LAN "
                "does not use so new networks do not take it again."
            )
            raise RuntimeError(msg)

    def _container(self, handle: str) -> Any | None:
        from docker.errors import NotFound  # noqa: PLC0415

        try:
            return self.client.containers.get(handle.removeprefix(HANDLE_PREFIX))
        except NotFound:
            return None

    def _remove_sandboxes(self, run_id: str) -> None:
        """Remove sandbox containers the engine left behind (e.g. after a kill)."""
        try:
            leftovers = self.client.containers.list(
                all=True, filters={"label": f"{SANDBOX_RUN_LABEL}={run_id}"}
            )
        except Exception:  # noqa: BLE001 - cleanup is best effort
            logger.warning("could not list sandboxes of run %s", run_id, exc_info=True)
            return
        for box in leftovers:
            with contextlib.suppress(Exception):
                box.remove(force=True)

    def _own_mounts(self) -> list[dict[str, Any]] | None:
        """This (API) container's mounts, or None when the API is not in a container."""
        if not Path("/.dockerenv").exists():
            return None
        try:
            me = self.client.containers.get(socket.gethostname())
        except Exception:  # noqa: BLE001 - not found / no permission: caller explains
            logger.warning("could not inspect the API container", exc_info=True)
            return []
        mounts: list[dict[str, Any]] = me.attrs.get("Mounts") or []
        return mounts

    def host_source(self, path: str) -> str:
        """The Docker host's name for a source folder the API sees at ``path``."""
        if self.sources_host and self.sources_dir:
            root = PurePosixPath(self.sources_dir)
            with contextlib.suppress(ValueError):
                rest = PurePosixPath(path).relative_to(root).as_posix()
                return join_host_path(self.sources_host, "" if rest == "." else rest)
        mounts = self._own_mounts()
        if mounts is None:  # API runs on the host itself: paths are host paths
            return path
        found = host_path_from_mounts(path, mounts)
        if found is None:
            msg = (
                f"Whitebox: cannot tell where {path} is on the Docker host. Mount the "
                "sources folder into the api service (docker-compose.yml does this with "
                "SENKO_SOURCES) or set SENKO_SOURCES_HOST."
            )
            raise RuntimeError(msg)
        return found

    def source_mounts(self, spec: RunSpec) -> tuple[dict[str, Any], str]:
        """Worker volumes for the run's source folders and the engine's bind map."""
        volumes: dict[str, Any] = {}
        pairs: list[str] = []
        for path in spec.sources:
            host = self.host_source(path)
            volumes[host] = {"bind": path, "mode": "ro"}
            pairs.append(f"{path}={host}")
        return volumes, ";".join(pairs)

    # -- Launcher protocol -------------------------------------------------

    def environment(self, spec: RunSpec) -> dict[str, str]:
        env = {**self.passthrough, **spec.env}
        for key in ("LLM_API_BASE", "SENKO_BLACKBOARD_URL"):
            if env.get(key):  # a loopback address means this machine, not the worker
                env[key] = reach_host(env[key])
        env.update(
            STRIX_IMAGE=self.sandbox_image,
            STRIX_DOCKER_SANDBOX_NETWORK=self.network,
            STRIX_RUN_ID=spec.run_id,
            STRIX_RUN_TYPE="senko",
            PYTHONUNBUFFERED="1",
        )
        return env

    def container_kwargs(self, spec: RunSpec) -> dict[str, Any]:
        workdir = spec.workdir.resolve()
        if not workdir.is_relative_to(self.data_dir):
            msg = f"run directory {workdir} is outside the data dir {self.data_dir}"
            raise ValueError(msg)
        log = PurePosixPath(workdir.as_posix()) / "engine.log"
        # sh only redirects output to the run's engine.log, then execs the engine,
        # so the engine is the process that receives the stop signal (via tini).
        command = ["sh", "-c", f'exec "$@" >>"{log}" 2>&1', "senko-run", *worker_argv(spec.argv)]
        kwargs: dict[str, Any] = {
            "image": self.worker_image,
            "name": container_name(spec.run_id),
            "command": command,
            "entrypoint": [],
            "working_dir": workdir.as_posix(),
            "environment": self.environment(spec),
            "labels": {RUN_LABEL: spec.run_id, "senko": "worker"},
            "network": self.network,
            "extra_hosts": {"host.docker.internal": "host-gateway"},
            "volumes": {
                self.data_volume: {"bind": self.data_dir.as_posix(), "mode": "rw"},
                self.docker_socket: {"bind": "/var/run/docker.sock", "mode": "rw"},
            },
            "init": True,
            "detach": True,
            "stdin_open": False,
            "tty": False,
        }
        if self.mem_limit:
            kwargs["mem_limit"] = self.mem_limit
        if self.cpus:
            with contextlib.suppress(ValueError):
                kwargs["nano_cpus"] = int(float(self.cpus) * 1_000_000_000)
        if spec.sources:
            volumes, path_map = self.source_mounts(spec)
            kwargs["volumes"].update(volumes)
            kwargs["environment"]["STRIX_BIND_SOURCE_MAP"] = path_map
        return kwargs

    def start(self, spec: RunSpec) -> str:
        spec.workdir.mkdir(parents=True, exist_ok=True)
        for name, content in spec.files.items():
            (spec.workdir / name).write_text(content, encoding="utf-8")
        kwargs = self.container_kwargs(spec)
        self.check_targets(spec)
        with self._lock:
            self._ensure_network()
            # A resumed run reuses its container name: forget the old exit code.
            self._exit_codes.pop(f"{HANDLE_PREFIX}{kwargs['name']}", None)
            stale = self._container(kwargs["name"])
            if stale is not None:  # a previous attempt with the same run id
                stale.remove(force=True)
            try:
                container = self._run(kwargs)
            except Exception as exc:
                if type(exc).__name__ == "ImageNotFound":
                    msg = (
                        f"Worker image {kwargs.get('image')} not found. Build the images with: "
                        "docker compose --profile build build"
                    )
                    raise RuntimeError(msg) from exc
                raise
        logger.info("run %s started in container %s", spec.run_id, container.name)
        return f"{HANDLE_PREFIX}{container.name}"

    def _run(self, kwargs: dict[str, Any]) -> Any:
        """Create and start the worker; with a control network, join it before the start."""
        if not self.control_network:
            return self.client.containers.run(**kwargs)
        from docker.errors import NotFound  # noqa: PLC0415

        try:
            control = self.client.networks.get(self.control_network)
        except NotFound as exc:
            msg = (
                f"Docker network {self.control_network} (SENKO_CONTROL_NETWORK) not found. "
                "It is the API's own network: run `docker compose up -d` again."
            )
            raise RuntimeError(msg) from exc
        container = self.client.containers.create(
            **{k: v for k, v in kwargs.items() if k != "detach"}
        )
        try:
            control.connect(container)
            container.start()
        except Exception:
            with contextlib.suppress(Exception):
                container.remove(force=True)
            raise
        return container

    def run_check(
        self,
        argv: list[str],
        env: dict[str, str],
        *,
        sandbox: bool,
        timeout: int,
    ) -> str:
        """Run a short connection test where a scan runs and return what it printed.

        ``sandbox``: in the tool sandbox image, on the sandbox's network only (how the
        agents reach a target). Else in the worker image, on the worker's networks (how
        the engine reaches the LLM). The container gets no data volume and no Docker
        socket, and is removed afterwards.
        """
        image = self.sandbox_image if sandbox else self.worker_image
        with self._lock:
            self._ensure_network()
        kwargs: dict[str, Any] = {
            "image": image,
            "name": f"senko-check-{secrets.token_hex(6)}",
            "entrypoint": [],
            "command": argv,
            "environment": env,
            "labels": {"senko": "check"},
            "network": self.network,
            "extra_hosts": {"host.docker.internal": "host-gateway"},
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges"],
            "mem_limit": "2g",
            "pids_limit": 512,
            "init": True,
        }
        from docker.errors import ImageNotFound  # noqa: PLC0415

        try:
            container = self.client.containers.create(**kwargs)
        except ImageNotFound as exc:
            msg = (
                f"Image {image} not found, so a scan could not start either. Build the "
                "images with: docker compose --profile build build"
            )
            raise RuntimeError(msg) from exc
        try:
            if not sandbox and self.control_network:
                self.client.networks.get(self.control_network).connect(container)
            container.start()
            container.wait(timeout=timeout)
            output: bytes = container.logs(stdout=True, stderr=True)
        finally:
            with contextlib.suppress(Exception):
                container.remove(force=True)
        return output.decode("utf-8", "replace")

    def poll(self, handle: str) -> int | None:
        if handle in self._exit_codes:
            return self._exit_codes[handle]
        container = self._container(handle)
        if container is None:
            return -1  # removed outside Senko: treat as ended
        container.reload()
        state = container.attrs.get("State", {})
        if state.get("Status") in ("created", "running", "restarting", "paused"):
            return None
        code = int(state.get("ExitCode", -1))
        self._exit_codes[handle] = code
        run_id = container.labels.get(RUN_LABEL, "")
        with contextlib.suppress(Exception):
            container.remove()
        if run_id:
            self._remove_sandboxes(run_id)
        return code

    def stop(self, handle: str) -> None:
        container = self._container(handle)
        if container is None:
            return
        container.reload()
        if container.status != "running":
            return
        try:
            # SIGINT lets the engine wind down and write its report, as with LocalLauncher.
            container.kill(signal="SIGINT")
            container.wait(timeout=STOP_GRACE_SECONDS)
        except Exception:  # noqa: BLE001 - timeout or API error: fall back to a hard kill
            with contextlib.suppress(Exception):
                container.kill()


def launcher_from_env(data_dir: Path | str, environ: dict[str, str] | None = None) -> Any:
    """``SENKO_LAUNCHER=docker`` selects DockerLauncher; anything else keeps LocalLauncher."""
    env = dict(os.environ) if environ is None else environ
    choice = env.get("SENKO_LAUNCHER", "local").strip().lower()
    if choice == "docker":
        return DockerLauncher(data_dir, environ=env)
    if choice not in ("", "local"):
        logger.warning("unknown SENKO_LAUNCHER=%r, using the local launcher", choice)
    from senko.api.runs import LocalLauncher  # noqa: PLC0415

    return LocalLauncher()
