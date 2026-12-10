"""
lapsemon.db - SQLite storage: state.db (inventory, events, alerts; LibreNMS-derived
schema) and metrics.db (time series). One writer process; readers use WAL.

Connections from connect() are in autocommit mode (isolation_level=None): a
statement outside write() commits on its own. Group writes with write(), which
opens the transaction with BEGIN IMMEDIATE so the write lock is taken up front
and a busy database waits out busy_timeout instead of failing on a deferred
read-to-write upgrade.
"""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
STATE_DB = "state.db"
METRICS_DB = "metrics.db"

DAY = 86400


def connect(path: "str | Path", readonly: bool = False) -> sqlite3.Connection:
    """Open a database with the per-connection settings the schema expects."""
    path = Path(path)
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0, isolation_level=None)
    else:
        conn = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def write(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """
    One write transaction: BEGIN IMMEDIATE, COMMIT on success, ROLLBACK on any
    exception. Nesting is an error; a caller that needs one transaction per
    device opens it once and passes the connection down.
    """
    if conn.in_transaction:
        raise RuntimeError("write() called inside an open transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _apply(path: Path, schema_file: str) -> None:
    conn = connect(path)
    try:
        conn.executescript((SCHEMA_DIR / schema_file).read_text(encoding="utf-8"))
    finally:
        conn.close()


def init_state(path: "str | Path") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _apply(path, "state_schema.sql")
    return path


def init_metrics(path: "str | Path") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _apply(path, "metrics_schema.sql")
    return path


def init_all(data_dir: "str | Path") -> tuple:
    """Create (or upgrade in place: every statement is IF NOT EXISTS) both databases."""
    data_dir = Path(data_dir)
    return init_state(data_dir / STATE_DB), init_metrics(data_dir / METRICS_DB)


def table_names(conn: sqlite3.Connection) -> list:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
    return [r[0] for r in rows]


def split_sql(text: str) -> list:
    """Split a .sql file into statements. Comment lines are dropped."""
    text = re.sub(r"--[^\n]*", "", text)
    return [s.strip() for s in text.split(";") if s.strip()]


def run_maintenance(
    conn: sqlite3.Connection,
    now: Optional[int] = None,
    raw_keep: int = 7 * DAY,
    hour_keep: int = 90 * DAY,
) -> dict:
    """
    Roll raw samples up to 1h and 1d, then prune what has been rolled up.
    Runs as one transaction on a metrics.db connection. Returns rows touched
    per step.
    """
    params = {"now": int(now if now is not None else time.time()), "raw_keep": int(raw_keep), "hour_keep": int(hour_keep)}
    statements = split_sql((SCHEMA_DIR / "metrics_maint.sql").read_text(encoding="utf-8"))
    labels = ["rollup_1h", "mark_1h", "rollup_1d", "mark_1d", "prune_raw", "prune_1h"]
    if len(statements) != len(labels):
        raise RuntimeError(f"metrics_maint.sql has {len(statements)} statements, expected {len(labels)}")
    result = {}
    with write(conn):
        for label, stmt in zip(labels, statements):
            used = {k: v for k, v in params.items() if f":{k}" in stmt}
            result[label] = conn.execute(stmt, used).rowcount
    return result
