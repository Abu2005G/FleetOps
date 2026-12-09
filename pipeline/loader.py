"""Load silver data into SQLite idempotently.

Re-run safety:
  * customers / agents: UPSERT on primary key.
  * shipments: each CSV row carries a content hash. If the hash matches what was loaded
    last time, the row is skipped - so a re-run can never undo a status change made
    through the API since the last load. A *changed* row is applied, unless it would move
    a terminal shipment (DELIVERED / CANCELLED) to another status.
  * history + rejects: natural UNIQUE keys + INSERT OR IGNORE.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pandas as pd

from backend.services.rules import TERMINAL

DATA_COLS = ["customer_id", "agent_id", "source_city", "destination_city", "shipment_date",
             "expected_date", "actual_date", "delivery_cost", "distance_km", "status"]


def _now() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _clean(v):
    return None if v is None or (isinstance(v, float) and v != v) or v is pd.NaT else v


def upsert_customers(conn: sqlite3.Connection, df: pd.DataFrame) -> int:
    conn.executemany(
        """INSERT INTO customers (customer_id, name, city, phone, email) VALUES (?,?,?,?,?)
           ON CONFLICT(customer_id) DO UPDATE SET name=excluded.name, city=excluded.city,
           phone=excluded.phone, email=excluded.email""",
        [tuple(_clean(v) for v in r) for r in df[["customer_id", "name", "city", "phone", "email"]].itertuples(index=False)])
    return len(df)


def upsert_agents(conn: sqlite3.Connection, df: pd.DataFrame) -> int:
    conn.executemany(
        """INSERT INTO delivery_agents (agent_id, name, base_city, vehicle_type, active) VALUES (?,?,?,?,?)
           ON CONFLICT(agent_id) DO UPDATE SET name=excluded.name, base_city=excluded.base_city,
           vehicle_type=excluded.vehicle_type, active=excluded.active""",
        [tuple(_clean(v) for v in r) for r in df[["agent_id", "name", "base_city", "vehicle_type", "active"]].itertuples(index=False)])
    return len(df)


def _reject(rec: dict, code: str, detail: str) -> dict:
    raw = {k: rec[k] for k in ["shipment_id"] + DATA_COLS}
    return {"entity": "shipment", "source_file": rec["_source_file"], "file_hash": rec["_file_hash"],
            "row_number": int(rec["_row_number"]), "record_key": rec["shipment_id"],
            "raw_data": json.dumps(raw, default=str), "reason_code": code, "reason_detail": detail}


def load_shipments(conn: sqlite3.Connection, df: pd.DataFrame, ids_with_events: set[str]) -> tuple[dict, list[dict]]:
    existing = {r["shipment_id"]: r for r in conn.execute(
        "SELECT shipment_id, status, origin, source_row_hash FROM shipments")}
    stats = {"inserted": 0, "updated": 0, "unchanged": 0}
    rejects: list[dict] = []
    now = _now()
    for rec in df.to_dict("records"):
        rec = {k: _clean(v) for k, v in rec.items()}
        sid = rec["shipment_id"]
        values = [rec[c] for c in DATA_COLS]
        ex = existing.get(sid)
        if ex is None:
            conn.execute(
                f"""INSERT INTO shipments (shipment_id, {', '.join(DATA_COLS)}, origin, source_row_hash,
                    created_at, updated_at) VALUES ({', '.join('?' * (len(DATA_COLS) + 5))})""",
                [sid, *values, "csv", rec["source_row_hash"], now, now])
            stats["inserted"] += 1
            if sid not in ids_with_events:
                conn.execute("""INSERT OR IGNORE INTO shipment_history
                    (shipment_id, event_type, from_status, to_status, changed_at, source, note)
                    VALUES (?, 'CREATED', NULL, ?, ?, 'pipeline', ?)""",
                             [sid, rec["status"], rec["shipment_date"], f"Loaded from {rec['_source_file']}"])
            continue
        if ex["origin"] == "api":
            rejects.append(_reject(rec, "ID_CONFLICT", f"{sid} already exists (created via API)"))
            continue
        if ex["source_row_hash"] == rec["source_row_hash"]:
            stats["unchanged"] += 1
            continue
        if ex["status"] != rec["status"] and ex["status"] in TERMINAL:
            code = "CANCELLED_TO_DELIVERED" if (ex["status"], rec["status"]) == ("CANCELLED", "DELIVERED") \
                else "TERMINAL_STATUS_CHANGE"
            rejects.append(_reject(rec, code, f"{sid} is {ex['status']} and cannot become {rec['status']}"))
            continue
        conn.execute(
            f"""UPDATE shipments SET {', '.join(f'{c}=?' for c in DATA_COLS)}, source_row_hash=?, updated_at=?
                WHERE shipment_id=?""", [*values, rec["source_row_hash"], now, sid])
        stats["updated"] += 1
        if ex["status"] != rec["status"] and sid not in ids_with_events:
            conn.execute("""INSERT OR IGNORE INTO shipment_history
                (shipment_id, event_type, from_status, to_status, changed_at, source, note)
                VALUES (?, 'STATUS_CHANGE', ?, ?, ?, 'pipeline', ?)""",
                         [sid, ex["status"], rec["status"], now, f"Updated from {rec['_source_file']}"])
    return stats, rejects


def load_events(conn: sqlite3.Connection, df: pd.DataFrame) -> int:
    before = conn.total_changes
    conn.executemany(
        """INSERT OR IGNORE INTO shipment_history
           (shipment_id, event_type, from_status, to_status, changed_at, source, note)
           VALUES (?, ?, ?, ?, ?, 'tracking_events', ?)""",
        [(r["shipment_id"], "CREATED" if r["from_status"] is None else "STATUS_CHANGE", r["from_status"],
          r["to_status"], r["changed_at"], f"at {r['location']}" if r["location"] else None)
         for r in df.to_dict("records")])
    return conn.total_changes - before


def save_rejects(conn: sqlite3.Connection, rejects: list[dict], run_id: int) -> int:
    before = conn.total_changes
    now = _now()
    conn.executemany(
        """INSERT OR IGNORE INTO rejected_records (run_id, entity, source_file, file_hash, row_number,
           record_key, raw_data, reason_code, reason_detail, rejected_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        [(run_id, r["entity"], r["source_file"], r["file_hash"], r["row_number"], r["record_key"],
          r["raw_data"], r["reason_code"], r["reason_detail"], now) for r in rejects])
    return conn.total_changes - before
