"""Gold-layer analytics. Pure functions: DataFrame in, DataFrame/dict out.

Used by the pipeline (to write /gold/*.csv) AND by the API (live numbers), so the
dashboard and the gold files can never disagree about what a metric means.
"""
from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from backend.services.rules import ACTIVE, STATUSES

MIN_COMPLETED_FOR_RANKING = 5     # agents with fewer completed jobs are not ranked / flagged
HIGH_FAILURE_RATE = 0.15


def enrich(ship: pd.DataFrame, agents: pd.DataFrame | None, as_of: date) -> pd.DataFrame:
    df = ship.copy()
    for c in ("shipment_date", "expected_date", "actual_date"):
        df[c] = pd.to_datetime(df[c], errors="coerce")
    for c in ("delivery_cost", "distance_km"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    asof = pd.Timestamp(as_of)
    delivered = df["status"].eq("DELIVERED")
    active = df["status"].isin(ACTIVE)
    df["is_delivered"] = delivered
    df["is_failed"] = df["status"].eq("FAILED")
    df["is_cancelled"] = df["status"].eq("CANCELLED")
    df["is_delayed_delivery"] = delivered & (df["actual_date"] > df["expected_date"])
    df["is_overdue"] = active & (asof > df["expected_date"])
    df["is_delayed"] = df["is_delayed_delivery"] | df["is_overdue"]
    df["delivery_days"] = (df["actual_date"] - df["shipment_date"]).dt.days.where(delivered)
    df["delay_days"] = np.where(
        delivered, (df["actual_date"] - df["expected_date"]).dt.days.clip(lower=0),
        np.where(df["is_overdue"], (asof - df["expected_date"]).dt.days, 0))
    df["age_days"] = (asof - df["shipment_date"]).dt.days
    df["route"] = df["source_city"] + " → " + df["destination_city"]
    df["cost_per_km"] = (df["delivery_cost"] / df["distance_km"]).where(df["distance_km"] > 0)
    if agents is not None and not agents.empty:
        df = df.merge(agents[["agent_id", "name", "vehicle_type"]].rename(columns={"name": "agent_name"}),
                      on="agent_id", how="left")
    else:
        df["agent_name"] = None
        df["vehicle_type"] = None
    return df


def apply_filters(df: pd.DataFrame, f: dict[str, Any] | None) -> pd.DataFrame:
    if not f:
        return df
    m = pd.Series(True, index=df.index)
    if f.get("date_from"):
        m &= df["shipment_date"] >= pd.Timestamp(f["date_from"])
    if f.get("date_to"):
        m &= df["shipment_date"] <= pd.Timestamp(f["date_to"])
    for col in ("source_city", "destination_city", "agent_id", "status"):
        vals = f.get(col)
        if vals:
            m &= df[col].isin(vals if isinstance(vals, (list, tuple, set)) else [vals])
    return df[m]


def _r(x: Any, n: int = 2) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), n)


def _pct(num: float, den: float) -> float | None:
    return round(100.0 * num / den, 2) if den else None


def overview(df: pd.DataFrame) -> dict[str, Any]:
    total = len(df)
    s = df["status"]
    delivered = int(s.eq("DELIVERED").sum())
    failed = int(s.eq("FAILED").sum())
    cancelled = int(s.eq("CANCELLED").sum())
    delayed = int(df["is_delayed_delivery"].sum())
    costed = df["delivery_cost"].dropna()
    return {
        "total_shipments": total,
        "successful_deliveries": delivered,
        "delivery_success_rate": _pct(delivered, total),                       # spec: delivered / total
        "completion_success_rate": _pct(delivered, delivered + failed + cancelled),
        "delayed_shipments": delayed,                                           # delivered after expected
        "on_time_rate": _pct(delivered - delayed, delivered),
        "overdue_open_shipments": int(df["is_overdue"].sum()),
        "failed_deliveries": failed,
        "cancelled_shipments": cancelled,
        "active_shipments": int(s.isin(ACTIVE).sum()) - failed,
        "avg_delivery_days": _r(df["delivery_days"].mean()),
        "avg_delivery_cost": _r(costed.mean()),                                 # over shipments with a cost
        "total_delivery_cost": _r(costed.sum()),
        "avg_cost_per_km": _r(df["cost_per_km"].mean(), 3),
        "shipments_missing_cost": int(df["delivery_cost"].isna().sum()),
    }


def agent_performance(df: pd.DataFrame, agents: pd.DataFrame) -> pd.DataFrame:
    g = df[df["agent_id"].notna()].groupby("agent_id")
    perf = pd.DataFrame({
        "total": g.size(),
        "delivered": g["is_delivered"].sum(),
        "failed": g["is_failed"].sum(),
        "cancelled": g["is_cancelled"].sum(),
        "delayed_deliveries": g["is_delayed_delivery"].sum(),
        "overdue_open": g["is_overdue"].sum(),
        "avg_delivery_days": g["delivery_days"].mean(),
        "avg_cost": g["delivery_cost"].mean(),
        "total_cost": g["delivery_cost"].sum(),
        "cost_per_km": g["cost_per_km"].mean(),
    })
    base = agents[["agent_id", "name", "base_city", "vehicle_type"]].set_index("agent_id")
    perf = base.join(perf, how="left")
    count_cols = ["total", "delivered", "failed", "cancelled", "delayed_deliveries", "overdue_open"]
    perf[count_cols] = perf[count_cols].apply(pd.to_numeric, errors="coerce").fillna(0).astype(int)
    completed = perf["delivered"] + perf["failed"]
    perf["completed"] = completed
    perf["success_rate"] = (100 * perf["delivered"] / completed.replace(0, np.nan)).round(2)
    perf["failure_rate"] = (100 * perf["failed"] / completed.replace(0, np.nan)).round(2)
    perf["on_time_rate"] = (100 * (perf["delivered"] - perf["delayed_deliveries"])
                            / perf["delivered"].replace(0, np.nan)).round(2)
    eligible = completed >= MIN_COMPLETED_FOR_RANKING
    perf["score"] = (0.6 * perf["success_rate"] + 0.4 * perf["on_time_rate"].fillna(0)).round(1).where(eligible)
    fr = perf.loc[eligible, "failure_rate"]
    std = fr.std(ddof=0) if len(fr) > 1 else 0
    perf["failure_zscore"] = ((perf["failure_rate"] - fr.mean()) / std).round(2).where(eligible) if std else np.nan
    perf["high_failure"] = eligible & (perf["failure_rate"] > HIGH_FAILURE_RATE * 100)
    perf["rank"] = perf["score"].rank(ascending=False, method="min")
    for c in ("avg_delivery_days", "avg_cost", "total_cost", "cost_per_km"):
        perf[c] = perf[c].round(2)
    return perf.reset_index().sort_values(["rank", "agent_id"], na_position="last").reset_index(drop=True)


def city_stats(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["city", "inbound", "outbound", "delivered", "failed",
                                     "delayed_deliveries", "overdue_open", "delay_rate", "success_rate",
                                     "avg_cost", "avg_delivery_days"])
    g = df.groupby("destination_city")
    out = pd.DataFrame({
        "inbound": g.size(),
        "delivered": g["is_delivered"].sum(),
        "failed": g["is_failed"].sum(),
        "delayed_deliveries": g["is_delayed_delivery"].sum(),
        "overdue_open": g["is_overdue"].sum(),
        "avg_cost": g["delivery_cost"].mean().round(2),
        "avg_delivery_days": g["delivery_days"].mean().round(2),
    })
    out["outbound"] = df.groupby("source_city").size()
    out = out.fillna({"outbound": 0}).astype({"outbound": int})
    out["delay_rate"] = (100 * out["delayed_deliveries"] / out["delivered"].replace(0, np.nan)).round(2)
    out["success_rate"] = (100 * out["delivered"] / out["inbound"]).round(2)
    out.index.name = "city"
    return out.reset_index().sort_values(["delayed_deliveries", "city"], ascending=[False, True]).reset_index(drop=True)


def top_routes(df: pd.DataFrame, n: int = 10) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["source_city", "destination_city", "route", "shipments"])
    g = df.groupby(["source_city", "destination_city"])
    out = pd.DataFrame({
        "shipments": g.size(),
        "avg_distance_km": g["distance_km"].mean().round(1),
        "avg_cost": g["delivery_cost"].mean().round(2),
        "cost_per_km": g["cost_per_km"].mean().round(3),
        "avg_delivery_days": g["delivery_days"].mean().round(2),
        "delayed_deliveries": g["is_delayed_delivery"].sum(),
    }).reset_index()
    out["route"] = out["source_city"] + " → " + out["destination_city"]
    return out.sort_values(["shipments", "route"], ascending=[False, True]).head(n).reset_index(drop=True)


def daily_trends(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["date", "shipments", "delivered", "delayed_deliveries"])
    created = df.groupby(df["shipment_date"].dt.normalize()).size().rename("shipments")
    dl = df[df["status"] == "DELIVERED"]
    delivered = dl.groupby(dl["actual_date"].dt.normalize()).size().rename("delivered")
    late = dl[dl["is_delayed_delivery"]]
    delayed = late.groupby(late["actual_date"].dt.normalize()).size().rename("delayed_deliveries")
    out = pd.concat([created, delivered, delayed], axis=1)
    idx = pd.date_range(out.index.min(), out.index.max(), freq="D")
    out = out.reindex(idx).fillna(0).astype(int)
    out.index.name = "date"
    out = out.reset_index()
    out["date"] = out["date"].dt.date.astype(str)
    return out


def status_distribution(df: pd.DataFrame) -> pd.DataFrame:
    counts = df["status"].value_counts().reindex(STATUSES, fill_value=0)
    total = int(counts.sum())
    return pd.DataFrame({"status": counts.index, "count": counts.values.astype(int),
                         "percent": [(_pct(c, total) or 0.0) for c in counts.values]})


DISTANCE_BANDS = [0, 100, 500, 1000, 1500, float("inf")]
BAND_LABELS = ["0-100 km", "100-500 km", "500-1000 km", "1000-1500 km", "1500+ km"]


def cost_efficiency(df: pd.DataFrame) -> pd.DataFrame:
    d = df.dropna(subset=["distance_km"]).copy()
    if d.empty:
        return pd.DataFrame(columns=["distance_band", "shipments", "avg_cost", "cost_per_km", "on_time_rate"])
    d["distance_band"] = pd.cut(d["distance_km"], DISTANCE_BANDS, labels=BAND_LABELS, right=False)
    g = d.groupby("distance_band", observed=False)
    out = pd.DataFrame({
        "shipments": g.size(),
        "avg_cost": g["delivery_cost"].mean().round(2),
        "cost_per_km": g["cost_per_km"].mean().round(3),
        "avg_delivery_days": g["delivery_days"].mean().round(2),
        "delivered": g["is_delivered"].sum(),
        "delayed": g["is_delayed_delivery"].sum(),
    })
    out["on_time_rate"] = (100 * (out["delivered"] - out["delayed"]) / out["delivered"].replace(0, np.nan)).round(2)
    return out.reset_index().astype({"distance_band": str})


def to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """JSON-safe records: NaN/NaT -> None, numpy scalars -> python, timestamps -> ISO date."""
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[c]):
            out[c] = out[c].dt.strftime("%Y-%m-%d")
    out = out.astype(object).where(out.notna(), None)
    recs = out.to_dict("records")
    for r in recs:
        for k, v in r.items():
            if isinstance(v, np.generic):
                r[k] = v.item()
    return recs
