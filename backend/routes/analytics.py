from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from backend.database import get_db
from backend.routes.deps import as_of, filters
from backend.services import data
from pipeline import analytics as an
from pipeline.risk_scoring import AGENT_FAILURE_THRESHOLD, RULES

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _scoped(conn, f: dict, today: date):
    b = data.get_bundle(conn, today)
    return b, an.apply_filters(b.shipments, f)


@router.get("/overview")
def overview(f: dict = Depends(filters), conn=Depends(get_db), today: date = Depends(as_of)):
    b, df = _scoped(conn, f, today)
    out = an.overview(df)
    risk = an.apply_filters(b.risk, f)
    out["high_risk_shipments"] = int((risk["risk_level"] == "HIGH").sum())
    out["as_of"] = today.isoformat()
    return out


@router.get("/agents")
def agents(f: dict = Depends(filters), top: int = Query(5, ge=1, le=50),
           conn=Depends(get_db), today: date = Depends(as_of)):
    b, df = _scoped(conn, f, today)
    perf = an.agent_performance(df, b.agents)
    if f.get("agent_id"):
        perf = perf[perf["agent_id"].isin(f["agent_id"])]
    ranked = perf[perf["score"].notna()]
    return {
        "agents": an.to_records(perf),
        "top_performers": an.to_records(ranked.head(top)),
        "high_failure_agents": an.to_records(perf[perf["high_failure"]].sort_values("failure_rate", ascending=False)),
        "rules": {"min_completed_for_ranking": an.MIN_COMPLETED_FOR_RANKING,
                  "high_failure_rate_percent": an.HIGH_FAILURE_RATE * 100,
                  "score": "0.6 x success_rate + 0.4 x on_time_rate"},
    }


@router.get("/risk")
def risk(f: dict = Depends(filters), level: Optional[Literal["LOW", "MEDIUM", "HIGH"]] = None,
         limit: int = Query(100, ge=1, le=1000), conn=Depends(get_db), today: date = Depends(as_of)):
    b = data.get_bundle(conn, today)
    r = an.apply_filters(b.risk, f)
    counts = r["risk_level"].value_counts().reindex(["HIGH", "MEDIUM", "LOW"], fill_value=0)
    if level:
        r = r[r["risk_level"] == level]
    cols = ["shipment_id", "status", "agent_id", "agent_name", "source_city", "destination_city", "shipment_date",
            "expected_date", "distance_km", "delivery_cost", "delay_days", "risk_score", "risk_level", "risk_factors"]
    return {
        "as_of": today.isoformat(),
        "counts": {k: int(v) for k, v in counts.items()},
        "scored_open_shipments": int(counts.sum()),
        "rules": [{"code": x.code, "points": x.points, "description": x.description} for x in RULES],
        "levels": {"LOW": "0-20", "MEDIUM": "21-50", "HIGH": "51-100"},
        "agent_failure_threshold_percent": AGENT_FAILURE_THRESHOLD,
        "total": int(len(r)),
        "shipments": an.to_records(r[cols].head(limit)),
    }


@router.get("/cities")
def cities(f: dict = Depends(filters), conn=Depends(get_db), today: date = Depends(as_of)):
    _, df = _scoped(conn, f, today)
    return an.to_records(an.city_stats(df))


@router.get("/routes")
def routes(f: dict = Depends(filters), limit: int = Query(10, ge=1, le=100),
           conn=Depends(get_db), today: date = Depends(as_of)):
    _, df = _scoped(conn, f, today)
    return an.to_records(an.top_routes(df, limit))


@router.get("/trends")
def trends(f: dict = Depends(filters), conn=Depends(get_db), today: date = Depends(as_of)):
    _, df = _scoped(conn, f, today)
    return an.to_records(an.daily_trends(df))


@router.get("/status-distribution")
def status_distribution(f: dict = Depends(filters), conn=Depends(get_db), today: date = Depends(as_of)):
    _, df = _scoped(conn, f, today)
    return an.to_records(an.status_distribution(df))


@router.get("/cost-efficiency")
def cost_efficiency(f: dict = Depends(filters), conn=Depends(get_db), today: date = Depends(as_of)):
    _, df = _scoped(conn, f, today)
    return an.to_records(an.cost_efficiency(df))


@router.get("/alerts")
def alerts(f: dict = Depends(filters), limit: int = Query(50, ge=1, le=500),
           conn=Depends(get_db), today: date = Depends(as_of)):
    """Delayed-shipment alerts (open & overdue, worst first), recent late deliveries, failed report."""
    _, df = _scoped(conn, f, today)
    cols = ["shipment_id", "status", "agent_id", "agent_name", "source_city", "destination_city",
            "shipment_date", "expected_date", "actual_date", "delay_days", "delivery_cost"]
    overdue = df[df["is_overdue"]].sort_values("delay_days", ascending=False)
    late = df[df["is_delayed_delivery"]].sort_values("actual_date", ascending=False)
    failed = df[df["status"] == "FAILED"].sort_values("shipment_date", ascending=False)
    by_agent = failed.groupby(["agent_id", "agent_name"]).size().rename("failed").reset_index() \
        .sort_values("failed", ascending=False)
    by_city = failed.groupby("destination_city").size().rename("failed").reset_index() \
        .sort_values("failed", ascending=False)
    return {
        "overdue_open": {"total": int(len(overdue)), "items": an.to_records(overdue[cols].head(limit))},
        "late_deliveries": {"total": int(len(late)), "items": an.to_records(late[cols].head(limit))},
        "failed": {"total": int(len(failed)), "items": an.to_records(failed[cols].head(limit)),
                   "by_agent": an.to_records(by_agent), "by_destination": an.to_records(by_city)},
    }
