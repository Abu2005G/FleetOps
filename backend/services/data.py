"""Read the DB into DataFrames and compute the shared analytics bundle."""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import date

import pandas as pd

from pipeline import analytics
from pipeline.risk_scoring import score_shipments

SHIPMENT_SELECT = """SELECT shipment_id, customer_id, agent_id, source_city, destination_city,
    shipment_date, expected_date, actual_date, delivery_cost, distance_km, status, origin,
    created_at, updated_at FROM shipments"""


@dataclass
class Bundle:
    shipments: pd.DataFrame   # enriched, ALL shipments
    agents: pd.DataFrame
    agent_perf: pd.DataFrame  # over ALL shipments (used for risk)
    risk: pd.DataFrame        # open shipments, scored


def load_agents(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM delivery_agents ORDER BY agent_id", conn)


def load_bundle(conn: sqlite3.Connection, as_of: date) -> Bundle:
    agents = load_agents(conn)
    ship = pd.read_sql_query(SHIPMENT_SELECT, conn)
    df = analytics.enrich(ship, agents, as_of)
    perf = analytics.agent_performance(df, agents)
    risk = score_shipments(df, perf, as_of)
    return Bundle(df, agents, perf, risk)


# ---- cache: analytics over the whole table is cheap, but not free at 50k rows.
# Key = a fingerprint of the DB state, so writes from ANY process (CLI pipeline) are seen.
_cache: dict = {"key": None, "bundle": None}
_cache_lock = threading.Lock()
_generation = 0


def invalidate() -> None:
    global _generation
    with _cache_lock:
        _generation += 1


def _fingerprint(conn: sqlite3.Connection, as_of: date) -> tuple:
    row = conn.execute("""SELECT (SELECT count(*) FROM shipments), (SELECT max(updated_at) FROM shipments),
                                 (SELECT count(*) FROM delivery_agents),
                                 (SELECT max(run_id) FROM pipeline_runs WHERE status='SUCCESS')""").fetchone()
    return (_generation, tuple(row), as_of)


_build_lock = threading.Lock()


def get_bundle(conn: sqlite3.Connection, as_of: date) -> Bundle:
    """Fresh analytics for the current DB state. Single-flight: when the cache is stale,
    ONE thread rebuilds while the others wait for its result (no thundering herd)."""
    key = _fingerprint(conn, as_of)
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["bundle"]
    with _build_lock:
        key = _fingerprint(conn, as_of)  # someone may have rebuilt while we waited
        with _cache_lock:
            if _cache["key"] == key:
                return _cache["bundle"]
        bundle = load_bundle(conn, as_of)
        with _cache_lock:
            _cache.update(key=key, bundle=bundle)
        return bundle


def risk_for_one(conn: sqlite3.Connection, rec: dict, as_of: date) -> dict:
    """Score ONE shipment from its live row against the fleet context (agent failure rates,
    average cost) of the last built bundle. Writes stay O(1) instead of rebuilding analytics
    over the whole table; the context lags by at most the writes since the last rebuild."""
    with _cache_lock:
        b = _cache["bundle"] if _cache["bundle"] is not None and _cache["key"][2] == as_of else None
    if b is None:
        b = get_bundle(conn, as_of)
    one = analytics.enrich(pd.DataFrame([{k: rec[k] for k in (
        "shipment_id", "customer_id", "agent_id", "source_city", "destination_city", "shipment_date",
        "expected_date", "actual_date", "delivery_cost", "distance_km", "status")}]), b.agents, as_of)
    scored = score_shipments(one, b.agent_perf, as_of, avg_cost=b.shipments["delivery_cost"].mean())
    if scored.empty:
        return {}
    r = scored.iloc[0]
    return {"risk_score": int(r["risk_score"]), "risk_level": r["risk_level"], "risk_factors": r["risk_factors"]}
