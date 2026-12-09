from datetime import date

import pandas as pd
import pytest

from pipeline import analytics as an
from pipeline.risk_scoring import classify, score_shipments

AS_OF = date(2026, 12, 9)
AGENTS = pd.DataFrame([{"agent_id": "A1", "name": "Good", "base_city": "Mumbai", "vehicle_type": "Van", "active": 1},
                       {"agent_id": "A2", "name": "Bad", "base_city": "Delhi", "vehicle_type": "Truck", "active": 1},
                       {"agent_id": "A3", "name": "Idle", "base_city": "Pune", "vehicle_type": "Bike", "active": 1}])


def ship(sid, agent, status, sd, ed, ad=None, cost=100.0, dist=100.0, src="Mumbai", dst="Pune"):
    return {"shipment_id": sid, "customer_id": "C1", "agent_id": agent, "source_city": src, "destination_city": dst,
            "shipment_date": sd, "expected_date": ed, "actual_date": ad, "delivery_cost": cost,
            "distance_km": dist, "status": status}


@pytest.fixture
def df():
    rows = [ship(f"G{i}", "A1", "DELIVERED", "2026-11-01", "2026-11-03", "2026-11-03") for i in range(4)]
    rows.append(ship("G4", "A1", "DELIVERED", "2026-11-01", "2026-11-03", "2026-11-05", dst="Kochi"))  # late, 4 days
    rows += [ship(f"B{i}", "A2", "DELIVERED", "2026-11-01", "2026-11-03", "2026-11-03", src="Delhi", dst="Jaipur")
             for i in range(3)]
    rows += [ship(f"F{i}", "A2", "FAILED", "2026-11-01", "2026-11-03", src="Delhi", dst="Jaipur") for i in range(2)]
    rows.append(ship("X1", "A1", "CANCELLED", "2026-11-01", "2026-11-03"))
    rows.append(ship("O1", "A2", "IN_TRANSIT", "2026-11-20", "2026-11-25", cost=5000, dist=2000))  # overdue, risky
    rows.append(ship("O2", "A1", "PICKED_UP", "2026-12-08", "2026-12-10", cost=50, dist=20))       # fresh, safe
    return an.enrich(pd.DataFrame(rows), AGENTS, AS_OF)


def test_overview_metrics(df):
    ov = an.overview(df)
    assert ov["total_shipments"] == 13
    assert ov["successful_deliveries"] == 8
    assert ov["delivery_success_rate"] == round(100 * 8 / 13, 2)
    assert ov["delayed_shipments"] == 1
    assert ov["failed_deliveries"] == 2 and ov["cancelled_shipments"] == 1
    assert ov["overdue_open_shipments"] == 3  # O1 + the two FAILED (still open, past expected)
    assert ov["avg_delivery_days"] == round((7 * 2 + 4) / 8, 2)
    assert ov["avg_delivery_cost"] == round((11 * 100 + 5000 + 50) / 13, 2)


def test_overview_empty_does_not_crash():
    empty = an.enrich(pd.DataFrame(columns=list(ship("x", "A1", "DELIVERED", "2026-01-01", "2026-01-01"))),
                      AGENTS, AS_OF)
    ov = an.overview(empty)
    assert ov["total_shipments"] == 0 and ov["delivery_success_rate"] is None
    assert an.daily_trends(empty).empty and an.city_stats(empty).empty and an.top_routes(empty).empty


def test_agent_performance(df):
    perf = an.agent_performance(df, AGENTS).set_index("agent_id")
    assert perf.loc["A2", "failure_rate"] == 40.0 and bool(perf.loc["A2", "high_failure"])
    assert perf.loc["A1", "failure_rate"] == 0.0 and not perf.loc["A1", "high_failure"]
    assert perf.loc["A1", "on_time_rate"] == 80.0
    assert perf.loc["A1", "rank"] == 1 and perf.loc["A2", "rank"] == 2
    assert perf.loc["A3", "total"] == 0 and pd.isna(perf.loc["A3", "score"])  # idle agent listed, not ranked


def test_agent_needs_min_volume_to_be_flagged():
    rows = [ship("F1", "A2", "FAILED", "2026-11-01", "2026-11-03")]  # 1/1 = 100% but only 1 job
    perf = an.agent_performance(an.enrich(pd.DataFrame(rows), AGENTS, AS_OF), AGENTS).set_index("agent_id")
    assert perf.loc["A2", "failure_rate"] == 100.0 and not perf.loc["A2", "high_failure"]


def test_city_stats_delayed(df):
    cs = an.city_stats(df).set_index("city")
    assert cs.loc["Kochi", "delayed_deliveries"] == 1 and cs.loc["Kochi", "delay_rate"] == 100.0
    assert an.city_stats(df).iloc[0]["city"] == "Kochi"  # most delayed first


def test_top_routes(df):
    r = an.top_routes(df, 2)
    assert list(r["route"]) == ["Mumbai → Pune", "Delhi → Jaipur"] and r.iloc[0]["shipments"] == 7


def test_filters(df):
    assert len(an.apply_filters(df, {"agent_id": ["A2"]})) == 6
    assert len(an.apply_filters(df, {"status": ["FAILED", "CANCELLED"]})) == 3
    assert len(an.apply_filters(df, {"date_from": date(2026, 11, 15)})) == 2
    assert len(an.apply_filters(df, {"source_city": ["Delhi"], "destination_city": ["Jaipur"]})) == 5


def test_daily_trends_fill_gaps(df):
    t = an.daily_trends(df)
    assert t["date"].iloc[0] == "2026-11-01" and t["date"].iloc[-1] == "2026-12-08"
    assert len(t) == 38 and t["shipments"].sum() == 13


@pytest.mark.parametrize("score,level", [(0, "LOW"), (20, "LOW"), (21, "MEDIUM"), (50, "MEDIUM"),
                                         (51, "HIGH"), (100, "HIGH")])
def test_risk_classification_boundaries(score, level):
    assert classify(score) == level


def test_risk_scoring(df):
    perf = an.agent_performance(df, AGENTS)
    r = score_shipments(df, perf, AS_OF).set_index("shipment_id")
    assert set(r.index) == {"O1", "O2", "F0", "F1"}  # delivered/cancelled are not scored
    o1 = r.loc["O1"]
    assert o1["risk_score"] == 100 and o1["risk_level"] == "HIGH"   # 40+20+20+10+10
    assert set(o1["risk_factors"].split(", ")) == {"ALREADY_DELAYED", "LONG_DISTANCE", "UNRELIABLE_AGENT",
                                                    "HIGH_COST", "PENDING_TOO_LONG"}
    assert r.loc["O2", "risk_score"] == 0 and r.loc["O2", "risk_level"] == "LOW"
    assert r.loc["F0", "risk_score"] == 70  # delayed 40 + bad agent 20 + pending 10


def test_risk_individual_rules():
    agents = AGENTS
    base = [ship(f"G{i}", "A1", "DELIVERED", "2026-11-01", "2026-11-03", "2026-11-03", cost=100) for i in range(5)]
    cases = {
        "LONG": (ship("T", "A1", "REGISTERED", "2026-12-08", "2026-12-12", cost=10, dist=501), 20),
        "EDGE500": (ship("T", "A1", "REGISTERED", "2026-12-08", "2026-12-12", cost=10, dist=500), 0),
        "COST": (ship("T", "A1", "REGISTERED", "2026-12-08", "2026-12-12", cost=1000, dist=10), 10),
        "PENDING4": (ship("T", "A1", "REGISTERED", "2026-12-05", "2026-12-12", cost=10, dist=10), 10),
        "PENDING3": (ship("T", "A1", "REGISTERED", "2026-12-06", "2026-12-12", cost=10, dist=10), 0),
    }
    for name, (row, pts) in cases.items():
        d = an.enrich(pd.DataFrame(base + [row]), agents, AS_OF)
        r = score_shipments(d, an.agent_performance(d, agents), AS_OF).set_index("shipment_id")
        assert r.loc["T", "risk_score"] == pts, name


def test_cost_efficiency_bands(df):
    ce = an.cost_efficiency(df).set_index("distance_band")
    assert ce.loc["100-500 km", "shipments"] == 11 and ce.loc["1500+ km", "shipments"] == 1
