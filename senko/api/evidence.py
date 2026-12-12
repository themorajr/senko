"""Finding evidence store (v0.9.0e).

The engine writes ``<run dir>/evidence/index.jsonl`` (one line per link between a
finding and a recorded request) and ``evidence/blobs/<sha256>.json`` (the request
and response, named by the SHA-256 of their canonical JSON); see
``strix/tools/blackboard/evidence.py``. Each sync copies new lines into the
``finding_evidence`` table and the blobs into ``<data>/evidence/<sha[:2]>/<sha>.json``,
after checking the hash. That store outlives the run, its traffic log and a run delete.

A line names a filed report (``report_id``), a Grid finding (``finding_id``) or, in an
on-demand Sentinel run, nothing: then it is the finding the Sentinel was sent to check.
It is linked to the finding in its run's findings list (a verify run's findings live on
its parent run) and to that finding's fingerprint; a line whose finding is not filed
yet is resolved on a later sync.

The operator can attach a request from the Traffic tab (snapshotted from the recorded
raw request/response) and remove a link (the blob stays).
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from typing import TYPE_CHECKING, Any

from senko.api.db import now
from senko.api.findings import finding_key


if TYPE_CHECKING:
    from pathlib import Path

    from senko.api.board import Board
    from senko.api.db import Store


logger = logging.getLogger(__name__)

EVIDENCE_DIR = "evidence"
INDEX_FILE = "index.jsonl"
BLOB_DIR = "blobs"
ROLES = ("baseline", "proof", "verification", "supporting")
ROLE_ORDER = {r: i for i, r in enumerate(("baseline", "proof", "verification", "supporting"))}
SOURCES = {"report": "agent", "attach": "agent", "sentinel": "sentinel", "operator": "operator"}
MAX_BLOB = 256 * 1024


def blob_hash(snapshot: dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON (same rule as the engine)."""
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class EvidenceStore:
    """Copies engine evidence into the DB and the blob store; reads it back."""

    def __init__(self, store: Store, board: Board, data_dir: Path) -> None:
        self.store = store
        self.board = board
        self.root = data_dir / EVIDENCE_DIR
        self._offsets: dict[str, int] = {}

    # -- blobs ------------------------------------------------------------------

    def blob_path(self, digest: str) -> Path:
        return self.root / digest[:2] / f"{digest}.json"

    def read_blob(self, digest: str) -> dict[str, Any] | None:
        if len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest):
            return None
        try:
            data = json.loads(self.blob_path(digest).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _keep_blob(self, source: Path, digest: str) -> bool:
        """Copy one engine blob after checking its hash; True when stored."""
        target = self.blob_path(digest)
        if target.is_file():
            return True
        try:
            if source.stat().st_size > MAX_BLOB:
                return False
            snapshot = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(snapshot, dict) or blob_hash(snapshot) != digest:
            logger.warning("evidence blob %s does not match its hash; skipped", source.name)
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        shutil.copyfile(source, tmp)
        tmp.replace(target)
        return True

    def save_snapshot(self, snapshot: dict[str, Any]) -> str:
        digest = blob_hash(snapshot)
        target = self.blob_path(digest)
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
            tmp.replace(target)
        return digest

    # -- ingest -------------------------------------------------------------------

    def _owner(self, run: dict[str, Any]) -> dict[str, Any]:
        if run.get("mode") == "verify" and run.get("parent_run_id"):
            return self.store.get_run(str(run["parent_run_id"])) or run
        return run

    def _run_finding(
        self, run: dict[str, Any], owner: dict[str, Any], report_id: str, finding_id: str
    ) -> dict[str, Any] | None:
        """The entry of ``owner['findings']`` this link is about, if it is filed."""
        findings = owner.get("findings") or []
        wanted: list[str] = []
        if report_id:
            # A verify run's reports join the parent run as "<verify run>:<report id>".
            wanted.append(f"{run['id']}:{report_id}" if owner is not run else report_id)
        if finding_id:
            grid = self.board.get_finding(finding_id) or {}
            for ref in str(grid.get("report_ref") or "").split():
                wanted += [ref, ref.rpartition(":")[2]]
        for want in wanted:
            for entry in findings:
                if str(entry.get("id")) == want:
                    return dict(entry)
        return None

    def ingest(self, run: dict[str, Any], run_dir: Path | None) -> int:
        """Copy new evidence lines of one run; returns how many links were added."""
        owner = self._owner(run)
        added = 0
        index = run_dir / EVIDENCE_DIR / INDEX_FILE if run_dir is not None else None
        if index is not None and index.is_file():
            added = self._read_index(run, owner, index)
        self.resolve(run, owner)
        return added

    def _read_index(self, run: dict[str, Any], owner: dict[str, Any], index: Path) -> int:
        start = self._offsets.get(str(index), 0)
        try:
            with index.open("rb") as fh:
                fh.seek(start)
                chunk = fh.read()
        except OSError:
            return 0
        end = chunk.rfind(b"\n") + 1  # only whole lines; the engine may be writing
        self._offsets[str(index)] = start + end
        added = 0
        for raw in chunk[:end].splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and self._add_line(run, owner, index.parent, line):
                added += 1
        return added

    def _add_line(
        self, run: dict[str, Any], owner: dict[str, Any], folder: Path, line: dict[str, Any]
    ) -> bool:
        digest = str(line.get("sha256") or "")
        if len(digest) != 64 or not self._keep_blob(folder / BLOB_DIR / f"{digest}.json", digest):
            return False
        kind = str(line.get("kind") or "report")
        report_id = str(line.get("report_id") or "")
        finding_id = str(line.get("finding_id") or "")
        if run.get("mode") == "verify" and not report_id and not finding_id:
            finding_id = str(run.get("verify_finding_id") or "")
        role = str(line.get("role") or "proof")
        request_id = str(line.get("request_id") or "")[:40]
        dedup = "|".join((run["id"], kind, report_id, finding_id, request_id, role, digest))
        status = line.get("status")
        return self.store.add_evidence(
            {
                "target_id": run["target_id"],
                "run_id": run["id"],
                "owner_run_id": owner["id"],
                "finding_id": finding_id,
                "run_finding": report_id,
                "role": role if role in ROLES else "supporting",
                "request_id": request_id,
                "method": str(line.get("method") or "")[:16],
                "url": str(line.get("url") or "")[:2000],
                "status": status if isinstance(status, int) else None,
                "sha256": digest,
                "note": str(line.get("note") or "")[:500],
                "agent": str(line.get("agent") or line.get("agent_id") or "")[:120],
                "source": SOURCES.get(kind, "agent"),
                "dedup": hashlib.sha256(dedup.encode("utf-8")).hexdigest(),
                "created_at": str(line.get("at") or now()),
            }
        )

    def resolve(self, run: dict[str, Any], owner: dict[str, Any] | None = None) -> None:
        """Link rows of this run's findings that were not filed yet to their fingerprint."""
        owner = owner or self._owner(run)
        retest = str(run.get("verify_finding_id") or "")
        for row in self.store.evidence_unresolved(owner["id"]):
            if row["run_id"] != run["id"]:
                continue
            if retest.startswith("retest:"):
                # A retest run's requests are the retested finding's new evidence (v0.9.0h).
                self.store.resolve_evidence(row["id"], "", retest[len("retest:") :])
                continue
            entry = self._run_finding(run, owner, row["run_finding"], row["finding_id"])
            if entry is not None:
                self.store.resolve_evidence(row["id"], str(entry["id"]), finding_key(entry))

    # -- operator -----------------------------------------------------------------

    def attach(
        self,
        *,
        run: dict[str, Any],
        finding: dict[str, Any],
        traffic: dict[str, Any],
        role: str,
        note: str,
    ) -> bool:
        """Link a recorded request (with its raw request/response) to a finding."""
        raw = traffic.get("raw") or {}
        request_id = str(traffic.get("id") or "")
        method = str(traffic.get("method") or "")
        url = str(traffic.get("url") or "")
        status = traffic.get("status")
        snapshot = {
            "request_id": request_id,
            "method": method,
            "url": url,
            "status": status,
            "request": str(raw.get("request") or ""),
            "response": str(raw.get("response") or ""),
        }
        digest = self.save_snapshot(snapshot)
        owner = self._owner(run)
        dedup = "|".join((owner["id"], "operator", finding["fkey"], request_id, role))
        return self.store.add_evidence(
            {
                "target_id": run["target_id"],
                "run_id": run["id"],
                "owner_run_id": str(finding.get("run_id") or owner["id"]),
                "run_finding": str(finding.get("id") or ""),
                "finding_id": "",
                "fkey": finding["fkey"],
                "role": role,
                "request_id": request_id[:40],
                "method": method[:16],
                "url": url[:2000],
                "status": status if isinstance(status, int) else None,
                "sha256": digest,
                "note": note[:500],
                "agent": "operator",
                "source": "operator",
                "dedup": hashlib.sha256(dedup.encode("utf-8")).hexdigest(),
            }
        )

    # -- read -------------------------------------------------------------------

    def rows(self, target_id: str, fkey: str, *, with_blobs: bool = False) -> list[dict[str, Any]]:
        """Evidence of one finding, in reading order (baseline, proof, verification...)."""
        rows = sorted(
            self.store.evidence_for(target_id, fkey),
            key=lambda r: (ROLE_ORDER.get(r["role"], 9), r["created_at"]),
        )
        out = []
        for row in rows:
            item = dict(row)
            item.pop("dedup", None)
            if with_blobs:
                blob = self.read_blob(row["sha256"]) or {}
                item["request"] = blob.get("request", "")
                item["response"] = blob.get("response", "")
                item["missing"] = not blob
            out.append(item)
        return out

    def summary(self, target_ids: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        """Per (target, fingerprint): ``count``, ``roles`` and ``latest`` (newest link)."""
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for row in self.store.evidence_of_targets(target_ids):
            key = (row["target_id"], row["fkey"])
            entry = out.setdefault(key, {"count": 0, "roles": [], "latest": ""})
            entry["count"] += 1
            if row["role"] not in entry["roles"]:
                entry["roles"].append(row["role"])
            entry["latest"] = max(entry["latest"], str(row["created_at"]))
        return out


__all__ = ["ROLES", "EvidenceStore", "blob_hash"]
