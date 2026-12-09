"""Silver layer: standardise, validate and de-duplicate. Every dropped row becomes a reject
with a reason code. Validation uses backend.services.rules - the same code the API uses."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Iterable

import pandas as pd

from backend.services.rules import RuleViolation, is_blank, normalize_shipment, normalize_status
from pipeline.ingestion import SourceFile

HEADER_ALIASES = {"agent_name": "name", "customer_name": "name", "cost": "delivery_cost",
                  "distance": "distance_km", "timestamp": "event_time"}


def read_raw(sf: SourceFile) -> pd.DataFrame:
    """Everything as text, nothing coerced: raw values survive into rejects untouched."""
    df = pd.read_csv(sf.bronze_path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df.columns = [HEADER_ALIASES.get(c.strip().lower(), c.strip().lower()) for c in df.columns]
    df["_source_file"] = sf.name
    df["_file_hash"] = sf.file_hash
    df["_row_number"] = range(2, len(df) + 2)  # line number in the file (header = 1)
    return df


def make_reject(entity: str, row: dict, code: str, detail: str) -> dict:
    raw = {k: v for k, v in row.items() if not k.startswith("_")}
    return {
        "entity": entity, "source_file": row["_source_file"], "file_hash": row["_file_hash"],
        "row_number": int(row["_row_number"]),
        "record_key": str(raw.get(f"{entity}_id") or raw.get("shipment_id") or "") or None,
        "raw_data": json.dumps(raw, ensure_ascii=False), "reason_code": code, "reason_detail": detail,
    }


def _rows(frames: Iterable[pd.DataFrame]) -> list[dict]:
    out: list[dict] = []
    for df in frames:
        out.extend(df.to_dict("records"))
    return out


def _dedupe(entity: str, key: str, valid: list[tuple[dict, dict]],
            rejects: list[dict]) -> list[tuple[dict, dict]]:
    """valid = [(raw_row, clean_record)]. Exact copies are dropped; for conflicting copies
    of one ID the most complete row wins, ties go to the LAST one seen (newer extract)."""
    groups: dict[str, list[tuple[dict, dict]]] = {}
    for raw, rec in valid:
        groups.setdefault(rec[key], []).append((raw, rec))
    kept: list[tuple[dict, dict]] = []
    for rid, items in groups.items():
        seen: set[str] = set()
        unique: list[tuple[dict, dict]] = []
        for raw, rec in items:
            sig = json.dumps(rec, sort_keys=True, default=str)
            if sig in seen:
                rejects.append(make_reject(entity, raw, "EXACT_DUPLICATE", f"Duplicate of an earlier row for {rid}"))
                continue
            seen.add(sig)
            unique.append((raw, rec))
        if len(unique) > 1:
            best_i = max(range(len(unique)), key=lambda i: (sum(v is not None for v in unique[i][1].values()), i))
            keep_raw = unique[best_i][0]
            for i, (raw, _) in enumerate(unique):
                if i != best_i:
                    rejects.append(make_reject(
                        entity, raw, "CONFLICTING_DUPLICATE",
                        f"{rid} appears with different data; kept {keep_raw['_source_file']} line {keep_raw['_row_number']}"))
        kept.append(unique[0] if len(unique) == 1 else unique[best_i])
    return kept


def clean_customers(frames: list[pd.DataFrame]) -> tuple[pd.DataFrame, list[dict]]:
    rejects: list[dict] = []
    valid = []
    for row in _rows(frames):
        if is_blank(row.get("customer_id")) or is_blank(row.get("name")):
            missing = "customer_id" if is_blank(row.get("customer_id")) else "name"
            rejects.append(make_reject("customer", row, "MISSING_FIELD", f"Mandatory field '{missing}' is missing"))
            continue
        rec = {"customer_id": row["customer_id"].strip(), "name": row["name"].strip(),
               "city": (row.get("city") or "").strip() or None,
               "phone": (row.get("phone") or "").strip() or None,
               "email": (row.get("email") or "").strip().lower() or None}
        valid.append((row, rec))
    kept = [rec for _, rec in _dedupe("customer", "customer_id", valid, rejects)]
    return pd.DataFrame(kept, columns=["customer_id", "name", "city", "phone", "email"]), rejects


def clean_agents(frames: list[pd.DataFrame]) -> tuple[pd.DataFrame, list[dict]]:
    rejects: list[dict] = []
    valid = []
    for row in _rows(frames):
        if is_blank(row.get("agent_id")) or is_blank(row.get("name")):
            rejects.append(make_reject("agent", row, "MISSING_FIELD", "agent_id and name are mandatory"))
            continue
        active = str(row.get("active", "true")).strip().lower() not in ("false", "0", "no", "n")
        rec = {"agent_id": row["agent_id"].strip(), "name": row["name"].strip(),
               "base_city": (row.get("base_city") or "").strip() or None,
               "vehicle_type": (row.get("vehicle_type") or "").strip() or None, "active": int(active)}
        valid.append((row, rec))
    kept = [rec for _, rec in _dedupe("agent", "agent_id", valid, rejects)]
    return pd.DataFrame(kept, columns=["agent_id", "name", "base_city", "vehicle_type", "active"]), rejects


SHIPMENT_COLS = ["shipment_id", "customer_id", "agent_id", "source_city", "destination_city",
                 "shipment_date", "expected_date", "actual_date", "delivery_cost", "distance_km",
                 "status", "source_row_hash"]


META_COLS = ["_source_file", "_file_hash", "_row_number"]


def row_hash(rec: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()[:16]


def clean_shipments(frames: list[pd.DataFrame], known_customers: set[str],
                    known_agents: set[str]) -> tuple[pd.DataFrame, list[dict]]:
    rejects: list[dict] = []
    valid = []
    for row in _rows(frames):
        try:
            rec = normalize_shipment(row)
        except RuleViolation as e:
            rejects.append(make_reject("shipment", row, e.code, e.message))
            continue
        if rec["customer_id"] not in known_customers:
            rejects.append(make_reject("shipment", row, "UNKNOWN_CUSTOMER", f"customer_id {rec['customer_id']} not found"))
            continue
        if rec["agent_id"] is not None and rec["agent_id"] not in known_agents:
            rejects.append(make_reject("shipment", row, "UNKNOWN_AGENT", f"agent_id {rec['agent_id']} not found"))
            continue
        valid.append((row, rec))
    kept = []
    for raw, rec in _dedupe("shipment", "shipment_id", valid, rejects):
        rec["source_row_hash"] = row_hash(rec)
        for d in ("shipment_date", "expected_date", "actual_date"):
            rec[d] = rec[d].isoformat() if rec[d] else None
        rec.update({k: raw[k] for k in META_COLS})  # lineage back to the bronze file/line
        kept.append(rec)
    return pd.DataFrame(kept, columns=SHIPMENT_COLS + META_COLS), rejects


_TS_FORMATS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"]


def _parse_ts(v: str) -> datetime:
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(v.strip(), fmt)
        except ValueError:
            continue
    raise RuleViolation("INVALID_DATE", f"event_time: cannot parse '{v}'")


def clean_events(frames: list[pd.DataFrame], known_shipments: set[str],
                 rejected_shipments: set[str] | None = None) -> tuple[pd.DataFrame, list[dict]]:
    rejected_shipments = rejected_shipments or set()
    rejects: list[dict] = []
    rows: list[dict] = []
    seen: set[tuple] = set()
    for row in _rows(frames):
        sid = (row.get("shipment_id") or "").strip()
        try:
            if not sid:
                raise RuleViolation("MISSING_FIELD", "shipment_id is missing")
            status = normalize_status(row.get("status"))
            if status is None:
                raise RuleViolation("MISSING_FIELD", "status is missing")
            ts = _parse_ts(row.get("event_time") or "")
        except RuleViolation as e:
            rejects.append(make_reject("event", row, e.code, e.message))
            continue
        if sid not in known_shipments and sid in rejected_shipments:
            rejects.append(make_reject("event", row, "PARENT_SHIPMENT_REJECTED",
                                       f"{sid} was rejected in this run; its events are held back"))
            continue
        if sid not in known_shipments:
            rejects.append(make_reject("event", row, "UNKNOWN_SHIPMENT", f"{sid} is not a known shipment"))
            continue
        key = (sid, status, ts)
        if key in seen:
            rejects.append(make_reject("event", row, "EXACT_DUPLICATE", "Duplicate tracking event"))
            continue
        seen.add(key)
        rows.append({"shipment_id": sid, "to_status": status, "changed_at": ts.isoformat(sep=" "),
                     "location": (row.get("location") or "").strip() or None})
    df = pd.DataFrame(rows, columns=["shipment_id", "to_status", "changed_at", "location"])
    if not df.empty:
        df = df.sort_values(["shipment_id", "changed_at"]).reset_index(drop=True)
        df["from_status"] = df.groupby("shipment_id")["to_status"].shift(1)
        df["from_status"] = df["from_status"].astype(object).where(df["from_status"].notna(), None)
    else:
        df["from_status"] = pd.Series(dtype=object)
    return df, rejects
