"""Shipment use-cases. Every write runs in BEGIN IMMEDIATE so check-then-write is race-free,
and every status change writes a shipment_history row in the same transaction."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import date, datetime
from typing import Any

from backend.database import transaction
from backend.errors import AppError, not_found
from backend.models import ShipmentCreate, ShipmentUpdate, StatusUpdate
from backend.services import data
from backend.services.rules import (RuleViolation, check_transition, is_delayed, normalize_city,
                                    validate_shipment)

FIELDS = ["customer_id", "agent_id", "source_city", "destination_city", "shipment_date",
          "expected_date", "actual_date", "delivery_cost", "distance_km", "status"]


def _now() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _to_date(v: Any) -> date | None:
    return date.fromisoformat(v) if isinstance(v, str) else v


def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    rec = dict(row)
    for c in ("shipment_date", "expected_date", "actual_date"):
        rec[c] = _to_date(rec[c])
    return rec


def to_out(rec: dict[str, Any], as_of: date, risk: dict | None = None) -> dict[str, Any]:
    out = {k: rec[k] for k in ["shipment_id", *FIELDS, "origin", "created_at", "updated_at"]}
    out["is_delayed"] = is_delayed(rec["status"], rec["expected_date"], rec["actual_date"], as_of)
    if risk:
        out.update(risk)
    return out


def fetch(conn: sqlite3.Connection, shipment_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM shipments WHERE shipment_id = ?", [shipment_id]).fetchone()
    if row is None:
        raise not_found("shipment", shipment_id)
    return _row_to_record(row)


def history(conn: sqlite3.Connection, shipment_id: str) -> list[dict]:
    fetch(conn, shipment_id)
    rows = conn.execute("""SELECT id, event_type, from_status, to_status, changed_at, source, note
                           FROM shipment_history WHERE shipment_id = ? ORDER BY changed_at, id""", [shipment_id])
    return [dict(r) for r in rows]


def _check_refs(conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
    if conn.execute("SELECT 1 FROM customers WHERE customer_id=?", [rec["customer_id"]]).fetchone() is None:
        raise AppError(422, "UNKNOWN_CUSTOMER", f"customer_id '{rec['customer_id']}' does not exist")
    if rec["agent_id"] is not None:
        a = conn.execute("SELECT active FROM delivery_agents WHERE agent_id=?", [rec["agent_id"]]).fetchone()
        if a is None:
            raise AppError(422, "UNKNOWN_AGENT", f"agent_id '{rec['agent_id']}' does not exist")


def _check_not_future(rec: dict[str, Any], today: date) -> None:
    if rec.get("actual_date") and rec["actual_date"] > today:
        raise RuleViolation("ACTUAL_DATE_IN_FUTURE", "actual_date cannot be in the future")


def _write_history(conn, sid, event_type, from_s, to_s, note, source="api") -> None:
    conn.execute("""INSERT INTO shipment_history (shipment_id, event_type, from_status, to_status,
                    changed_at, source, note) VALUES (?,?,?,?,?,?,?)""",
                 [sid, event_type, from_s, to_s, _now(), source, note])


def create(conn: sqlite3.Connection, body: ShipmentCreate, today: date) -> dict[str, Any]:
    rec = body.model_dump()
    rec["shipment_id"] = rec["shipment_id"] or f"SHP-{uuid.uuid4().hex[:10].upper()}"
    rec["status"] = body.status.value
    rec["source_city"] = normalize_city(rec["source_city"])
    rec["destination_city"] = normalize_city(rec["destination_city"])
    validate_shipment(rec)
    _check_not_future(rec, today)
    with transaction(conn):
        if conn.execute("SELECT 1 FROM shipments WHERE shipment_id=?", [rec["shipment_id"]]).fetchone():
            raise AppError(409, "DUPLICATE_SHIPMENT_ID", f"Shipment '{rec['shipment_id']}' already exists")
        _check_refs(conn, rec)
        now = _now()
        conn.execute(f"""INSERT INTO shipments (shipment_id, {', '.join(FIELDS)}, origin, created_at, updated_at)
                         VALUES (?, {', '.join('?' * len(FIELDS))}, 'api', ?, ?)""",
                     [rec["shipment_id"], *[_sql(rec[f]) for f in FIELDS], now, now])
        _write_history(conn, rec["shipment_id"], "CREATED", None, rec["status"], "Registered via API")
    data.invalidate()
    return fetch(conn, rec["shipment_id"])


def update(conn: sqlite3.Connection, sid: str, body: ShipmentUpdate, today: date) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    for c in ("source_city", "destination_city"):
        if c in changes:
            if changes[c] is None:
                raise RuleViolation("MISSING_FIELD", f"{c} cannot be cleared")
            changes[c] = normalize_city(changes[c])
    for c in ("customer_id", "shipment_date", "expected_date"):
        if c in changes and changes[c] is None:
            raise RuleViolation("MISSING_FIELD", f"{c} cannot be cleared")
    with transaction(conn):
        cur = fetch(conn, sid)
        new = {**cur, **changes}
        validate_shipment(new)
        _check_not_future(new, today)
        _check_refs(conn, new)
        diff = {k: (cur[k], new[k]) for k in changes if cur[k] != new[k]}
        if diff:
            conn.execute(f"UPDATE shipments SET {', '.join(f'{k}=?' for k in diff)}, updated_at=? WHERE shipment_id=?",
                         [*[_sql(new[k]) for k in diff], _now(), sid])
            note = "; ".join(f"{k}: {_sql(a)} -> {_sql(b)}" for k, (a, b) in diff.items())
            _write_history(conn, sid, "UPDATE", cur["status"], cur["status"], note[:500])
    data.invalidate()
    return fetch(conn, sid)


def change_status(conn: sqlite3.Connection, sid: str, body: StatusUpdate, today: date) -> dict[str, Any]:
    new_status = body.status.value
    with transaction(conn):  # write lock held: concurrent updates serialise here
        cur = fetch(conn, sid)
        check_transition(cur["status"], new_status)
        new = {**cur, "status": new_status}
        if new_status == "DELIVERED":
            new["actual_date"] = body.actual_date or cur["actual_date"]
        elif body.actual_date is not None:
            raise RuleViolation("ACTUAL_DATE_NOT_DELIVERED", "actual_date can only be set when status is DELIVERED")
        validate_shipment(new)          # rules 1, 4, agent-assigned
        _check_not_future(new, today)
        n = conn.execute("UPDATE shipments SET status=?, actual_date=?, updated_at=? WHERE shipment_id=? AND status=?",
                         [new_status, _sql(new["actual_date"]), _now(), sid, cur["status"]]).rowcount
        if n != 1:  # defensive: should be impossible under BEGIN IMMEDIATE
            raise AppError(409, "CONCURRENT_MODIFICATION", "Shipment changed concurrently, retry")
        _write_history(conn, sid, "STATUS_CHANGE", cur["status"], new_status, body.note)
    data.invalidate()
    return fetch(conn, sid)


def _sql(v: Any) -> Any:
    return v.isoformat() if isinstance(v, date) else v

