"""One small database wrapper for SQLite and PostgreSQL.

Senko stores everything through :class:`Database`. With ``SENKO_DATABASE_URL``
set (``postgresql://user:pass@host:5432/db``, the Docker Compose default since
v0.7.0) it talks to PostgreSQL through psycopg 3; without it, it keeps the
single-file SQLite database next to the run data (``senko serve`` on a laptop,
tests). SQL is written once with ``?`` placeholders and translated for psycopg.

Both backends share one connection behind a lock: the API's request threads
and the run poller use it, and the load is a handful of statements a second.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path


logger = logging.getLogger(__name__)

URL_ENV = "SENKO_DATABASE_URL"
CONNECT_ATTEMPTS = 30  # Postgres may still be starting when the API starts
_PLACEHOLDER = re.compile(r"\?")


def database_url(environ: dict[str, str] | None = None) -> str | None:
    value = (environ if environ is not None else os.environ).get(URL_ENV, "").strip()
    return value or None


def safe_url(url: str) -> str:
    """The URL with its password hidden, for logs."""
    return re.sub(r"(://[^:/@]+:)[^@]*@", r"\1***@", url)


class Database:
    """``all``/``one``/``execute`` plus ``transaction()``, the same on both backends."""

    kind: str

    def __init__(self, *, sqlite_path: Path | None = None, url: str | None = None) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self.url = url
        if url:
            self.kind = "postgres"
            self._conn: Any = self._connect_postgres(url)
        else:
            if sqlite_path is None:
                raise ValueError("sqlite_path is required without a database URL")
            self.kind = "sqlite"
            sqlite_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(sqlite_path, check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            self._conn = conn

    @property
    def postgres(self) -> bool:
        return self.kind == "postgres"

    @staticmethod
    def _connect_postgres(url: str) -> Any:
        import psycopg  # noqa: PLC0415 - only needed with PostgreSQL
        from psycopg.rows import dict_row  # noqa: PLC0415

        last: Exception | None = None
        for attempt in range(CONNECT_ATTEMPTS):
            try:
                return psycopg.connect(url, autocommit=True, row_factory=dict_row)
            except psycopg.OperationalError as exc:
                last = exc
                logger.warning(
                    "database %s not ready (%s), retrying", safe_url(url), str(exc).strip()
                )
                time.sleep(min(1 + attempt, 5))
        raise RuntimeError(f"cannot connect to {safe_url(url)}: {last}")

    def _sql(self, sql: str) -> str:
        return _PLACEHOLDER.sub("%s", sql) if self.postgres else sql

    def _reconnect_if_broken(self) -> None:
        if self.postgres and self._depth == 0 and getattr(self._conn, "closed", False):
            assert self.url is not None
            logger.warning("database connection lost, reconnecting")
            self._conn = self._connect_postgres(self.url)

    def _run(self, sql: str, args: Sequence[Any]) -> Any:
        with self._lock:
            self._reconnect_if_broken()
            return self._conn.execute(self._sql(sql), tuple(args))

    def execute(self, sql: str, args: Sequence[Any] = ()) -> int:
        """Run a statement; returns the number of rows it changed."""
        with self._lock:
            cur = self._run(sql, args)
            return int(cur.rowcount or 0)

    def all(self, sql: str, args: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._run(sql, args).fetchall()]

    def one(self, sql: str, args: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._run(sql, args).fetchone()
            return dict(row) if row is not None else None

    def script(self, sql: str) -> None:
        """Several statements separated by ``;`` (schema DDL; no parameters)."""
        with self._lock:
            if self.postgres:
                for statement in (s.strip() for s in sql.split(";")):
                    if statement:
                        self._conn.execute(statement)
            else:
                self._conn.executescript(sql)

    @contextmanager
    def transaction(self) -> Iterator[Database]:
        """Group statements: all of them commit, or none (nested calls join the outer one)."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            self._reconnect_if_broken()
            if self.postgres:
                with self._conn.transaction():
                    self._depth = 1
                    try:
                        yield self
                    finally:
                        self._depth = 0
                return
            self._conn.execute("BEGIN")
            self._depth = 1
            try:
                yield self
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    def columns(self, table: str) -> set[str]:
        if self.postgres:
            rows = self.all(
                "SELECT column_name AS name FROM information_schema.columns"
                " WHERE table_schema = current_schema() AND table_name = ?",
                (table,),
            )
        else:
            rows = self.all(f"PRAGMA table_info({table})")
        return {str(r["name"]) for r in rows}

    def tables(self) -> set[str]:
        if self.postgres:
            rows = self.all(
                "SELECT table_name AS name FROM information_schema.tables"
                " WHERE table_schema = current_schema()"
            )
        else:
            rows = self.all("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")
        return {str(r["name"]) for r in rows}

    def has_fts5(self) -> bool:
        if self.postgres:
            return False
        try:
            self._conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._fts_probe USING fts5(x)")
            self._conn.execute("DROP TABLE IF EXISTS temp._fts_probe")
        except sqlite3.OperationalError:
            return False
        return True

    def close(self) -> None:
        with self._lock:
            self._conn.close()


__all__ = ["URL_ENV", "Database", "database_url", "safe_url"]
