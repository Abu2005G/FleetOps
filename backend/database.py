"""SQLite connection + schema. Constraints mirror rules.py as a backstop for bugs."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    city        TEXT,
    phone       TEXT,
    email       TEXT
);

CREATE TABLE IF NOT EXISTS delivery_agents (
    agent_id     TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    base_city    TEXT,
    vehicle_type TEXT,
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS shipments (
    shipment_id      TEXT PRIMARY KEY,
    customer_id      TEXT NOT NULL REFERENCES customers(customer_id),
    agent_id         TEXT REFERENCES delivery_agents(agent_id),
    source_city      TEXT NOT NULL,
    destination_city TEXT NOT NULL,
    shipment_date    TEXT NOT NULL,
    expected_date    TEXT NOT NULL,
    actual_date      TEXT,
    delivery_cost    REAL CHECK (delivery_cost IS NULL OR delivery_cost >= 0),
    distance_km      REAL CHECK (distance_km IS NULL OR distance_km >= 0),
    status           TEXT NOT NULL CHECK (status IN ('REGISTERED','PICKED_UP','IN_TRANSIT',
                         'OUT_FOR_DELIVERY','DELIVERED','FAILED','CANCELLED')),
    origin           TEXT NOT NULL DEFAULT 'api' CHECK (origin IN ('csv', 'api')),
    source_row_hash  TEXT,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f', 'now')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f', 'now')),
    CHECK (expected_date >= shipment_date),
    CHECK (actual_date IS NULL OR actual_date >= shipment_date),
    CHECK (status <> 'DELIVERED' OR actual_date IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS ix_ship_status ON shipments(status);
CREATE INDEX IF NOT EXISTS ix_ship_agent  ON shipments(agent_id);
CREATE INDEX IF NOT EXISTS ix_ship_date   ON shipments(shipment_date);

CREATE TABLE IF NOT EXISTS shipment_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id TEXT NOT NULL REFERENCES shipments(shipment_id) ON DELETE CASCADE,
    event_type  TEXT NOT NULL CHECK (event_type IN ('CREATED', 'STATUS_CHANGE', 'UPDATE')),
    from_status TEXT,
    to_status   TEXT,
    changed_at  TEXT NOT NULL,
    source      TEXT NOT NULL,           -- api | pipeline | tracking_events
    note        TEXT,
    UNIQUE (shipment_id, event_type, to_status, changed_at)
);
CREATE INDEX IF NOT EXISTS ix_hist_ship ON shipment_history(shipment_id);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    files_read    INTEGER DEFAULT 0,
    rows_read     INTEGER DEFAULT 0,
    rows_loaded   INTEGER DEFAULT 0,
    rows_rejected INTEGER DEFAULT 0,
    summary_json  TEXT,
    error         TEXT
);

CREATE TABLE IF NOT EXISTS ingested_files (
    file_hash   TEXT PRIMARY KEY,
    file_name   TEXT NOT NULL,
    bronze_path TEXT NOT NULL,
    first_run   INTEGER REFERENCES pipeline_runs(run_id),
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rejected_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER REFERENCES pipeline_runs(run_id),
    entity        TEXT NOT NULL,          -- shipment | customer | agent | event
    source_file   TEXT NOT NULL,
    file_hash     TEXT NOT NULL,
    row_number    INTEGER NOT NULL,
    record_key    TEXT,
    raw_data      TEXT NOT NULL,
    reason_code   TEXT NOT NULL,
    reason_detail TEXT,
    rejected_at   TEXT NOT NULL,
    UNIQUE (file_hash, row_number, reason_code)
);
CREATE INDEX IF NOT EXISTS ix_rej_reason ON rejected_records(reason_code);
"""


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: FastAPI may open the connection (dependency) on one threadpool
    # thread and run the endpoint on another. Each connection still serves ONE request at a time.
    conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)  # autocommit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_db(db_path: Path | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE takes the write lock up front, so read-check-write is race-free."""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: one connection per request."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
