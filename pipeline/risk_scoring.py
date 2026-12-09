"""Rule-based shipment risk scoring (no ML). Only open shipments are scored:
delivered and cancelled shipments carry no delivery risk any more."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from backend.services.rules import ACTIVE


@dataclass(frozen=True)
class RiskRule:
    code: str
    points: int
    description: str


RULES = [
    RiskRule("ALREADY_DELAYED", 40, "Open shipment past its expected date"),
    RiskRule("LONG_DISTANCE", 20, "Distance greater than 500 km"),
    RiskRule("UNRELIABLE_AGENT", 20, "Assigned agent's failure rate is above 15%"),
    RiskRule("HIGH_COST", 10, "Delivery cost above the average"),
    RiskRule("PENDING_TOO_LONG", 10, "Pending for more than 3 days since shipment date"),
]
POINTS = {r.code: r.points for r in RULES}
LONG_DISTANCE_KM = 500
AGENT_FAILURE_THRESHOLD = 15.0  # percent
PENDING_DAYS = 3


def classify(score: int) -> str:
    if score <= 20:
        return "LOW"
    if score <= 50:
        return "MEDIUM"
    return "HIGH"


def score_shipments(df: pd.DataFrame, agent_perf: pd.DataFrame, as_of: date,
                    avg_cost: float | None = None) -> pd.DataFrame:
    """df must come from analytics.enrich over ALL shipments (risk must not move with filters).
    avg_cost may be passed in when scoring a subset (e.g. one shipment) against the fleet average.
    Returns the open shipments with risk_score, risk_level and risk_factors."""
    risky_agents = set(agent_perf.loc[agent_perf["high_failure"].astype(bool), "agent_id"])
    if avg_cost is None:
        avg_cost = df["delivery_cost"].mean()
    open_ = df[df["status"].isin(ACTIVE)].copy()
    asof = pd.Timestamp(as_of)
    checks = {
        "ALREADY_DELAYED": open_["expected_date"] < asof,
        "LONG_DISTANCE": open_["distance_km"].fillna(0) > LONG_DISTANCE_KM,
        "UNRELIABLE_AGENT": open_["agent_id"].isin(risky_agents),
        "HIGH_COST": open_["delivery_cost"].fillna(0) > (avg_cost if pd.notna(avg_cost) else float("inf")),
        "PENDING_TOO_LONG": (asof - open_["shipment_date"]).dt.days > PENDING_DAYS,
    }
    open_["risk_score"] = 0
    factors = pd.Series([[] for _ in range(len(open_))], index=open_.index, dtype=object)
    for code, mask in checks.items():
        open_.loc[mask, "risk_score"] += POINTS[code]
        for i in open_.index[mask]:
            factors[i].append(code)
    open_["risk_score"] = open_["risk_score"].clip(upper=100).astype(int)
    open_["risk_level"] = open_["risk_score"].map(classify)
    open_["risk_factors"] = factors.map(lambda f: ", ".join(f))
    return open_.sort_values(["risk_score", "age_days"], ascending=[False, False])
