import sqlite3
from collections import Counter

from backend.database import connect


def counts(home):
    conn = connect(home / "fleetops.db")
    out = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
           for t in ("customers", "delivery_agents", "shipments", "shipment_history", "rejected_records")}
    conn.close()
    return out


def reasons(home):
    conn = connect(home / "fleetops.db")
    out = Counter({r[0]: r[1] for r in conn.execute(
        "SELECT reason_code, count(*) FROM rejected_records WHERE entity='shipment' GROUP BY reason_code")})
    conn.close()
    return out


def test_first_run_loads_and_rejects(env, loaded):
    c = counts(env)
    assert c["customers"] == 2 and c["delivery_agents"] == 2
    assert c["shipments"] == 13
    assert loaded["shipments"] == {"inserted": 13, "updated": 0, "unchanged": 0}
    r = reasons(env)
    assert r["EXACT_DUPLICATE"] == 1 and r["CONFLICTING_DUPLICATE"] == 1
    for code in ("DELIVERED_WITHOUT_DATE", "ACTUAL_BEFORE_SHIPMENT", "NEGATIVE_COST", "NEGATIVE_DISTANCE",
                 "UNKNOWN_CITY", "INVALID_DATE", "UNKNOWN_CUSTOMER", "UNKNOWN_AGENT", "INVALID_COST",
                 "INVALID_STATUS", "MISSING_FIELD"):
        assert r[code] == 1, code


def test_standardisation(env, loaded):
    conn = connect(env / "fleetops.db")
    s02 = dict(conn.execute("SELECT * FROM shipments WHERE shipment_id='S02'").fetchone())
    s03 = dict(conn.execute("SELECT * FROM shipments WHERE shipment_id='S03'").fetchone())
    s04 = dict(conn.execute("SELECT * FROM shipments WHERE shipment_id='S04'").fetchone())
    assert s02["source_city"] == "Mumbai" and s02["status"] == "DELIVERED"
    assert s03["actual_date"] == "2026-11-07"
    assert s04["delivery_cost"] == 1000.5
    # conflicting duplicate S05: equally complete -> the later row wins
    assert conn.execute("SELECT delivery_cost FROM shipments WHERE shipment_id='S05'").fetchone()[0] == 999


def test_bronze_is_exact_copy(env, loaded):
    bronze = sorted((env / "bronze").glob("*shipments.csv"))
    assert len(bronze) == 1 and bronze[0].read_bytes() == (env / "data" / "shipments.csv").read_bytes()


def test_rerun_is_idempotent(env, loaded):
    from pipeline.runner import run_pipeline
    before = counts(env)
    second = run_pipeline()
    third = run_pipeline()
    assert counts(env) == before
    assert second["shipments"] == {"inserted": 0, "updated": 0, "unchanged": 13}
    assert third["rejected_new"] == 0 and third["history_events_added"] == 0
    assert len(list((env / "bronze").glob("*.csv"))) == 4  # no extra bronze copies


def test_rerun_does_not_undo_api_changes(env, loaded):
    from pipeline.runner import run_pipeline
    conn = connect(env / "fleetops.db")
    conn.execute("UPDATE shipments SET status='OUT_FOR_DELIVERY', updated_at='x' WHERE shipment_id='S12'")
    conn.close()
    run_pipeline()
    conn = connect(env / "fleetops.db")
    assert conn.execute("SELECT status FROM shipments WHERE shipment_id='S12'").fetchone()[0] == "OUT_FOR_DELIVERY"


def test_changed_source_row_updates_and_logs_history(env, loaded):
    from pipeline.runner import run_pipeline
    p = env / "data" / "shipments.csv"
    p.write_text(p.read_text().replace("S12,C2,Mumbai,Pune,A1,2026-12-08,2026-12-10,,200,150,PICKED_UP",
                                       "S12,C2,Mumbai,Pune,A1,2026-12-08,2026-12-10,,200,150,IN_TRANSIT"))
    s = run_pipeline()
    assert s["shipments"]["updated"] == 1
    conn = connect(env / "fleetops.db")
    h = conn.execute("""SELECT from_status, to_status, source FROM shipment_history
                        WHERE shipment_id='S12' AND event_type='STATUS_CHANGE'""").fetchall()
    assert [tuple(r) for r in h] == [("PICKED_UP", "IN_TRANSIT", "pipeline")]


def test_source_cannot_move_terminal_shipment(env, loaded):
    from pipeline.runner import run_pipeline
    p = env / "data" / "shipments.csv"
    p.write_text(p.read_text().replace("S13,C2,Mumbai,Pune,A1,2026-12-08,2026-12-10,,200,150,CANCELLED",
                                       "S13,C2,Mumbai,Pune,A1,2026-12-08,2026-12-10,2026-12-09,200,150,DELIVERED"))
    s = run_pipeline()
    assert s["rejects_by_reason"].get("CANCELLED_TO_DELIVERED") == 1
    conn = connect(env / "fleetops.db")
    assert conn.execute("SELECT status FROM shipments WHERE shipment_id='S13'").fetchone()[0] == "CANCELLED"


def test_events(env, loaded):
    conn = connect(env / "fleetops.db")
    h = conn.execute("""SELECT event_type, from_status, to_status FROM shipment_history
                        WHERE shipment_id='S11' ORDER BY changed_at""").fetchall()
    assert [tuple(r) for r in h] == [("CREATED", None, "REGISTERED"), ("STATUS_CHANGE", "REGISTERED", "PICKED_UP"),
                                     ("STATUS_CHANGE", "PICKED_UP", "IN_TRANSIT")]
    ev = Counter(r[0] for r in conn.execute("SELECT reason_code FROM rejected_records WHERE entity='event'"))
    assert ev == {"EXACT_DUPLICATE": 1, "PARENT_SHIPMENT_REJECTED": 1, "UNKNOWN_SHIPMENT": 1, "INVALID_STATUS": 1}


def test_shipments_without_events_get_created_history(env, loaded):
    conn = connect(env / "fleetops.db")
    assert conn.execute("SELECT count(*) FROM shipment_history WHERE shipment_id='S01'").fetchone()[0] == 1


def test_gold_and_silver_and_logs_written(env, loaded):
    for f in ("overview.csv", "agent_performance.csv", "high_risk_shipments.csv", "delayed_shipments.csv"):
        assert (env / "gold" / f).exists()
    assert (env / "silver" / "rejected_records.csv").exists()
    assert "SUCCESS" in (env / "logs" / "pipeline.log").read_text()
    assert "NEGATIVE_COST" in (env / "logs" / "rejected_records.log").read_text()


def test_empty_data_dir(env):
    from pipeline.runner import run_pipeline
    for f in (env / "data").glob("*.csv"):
        f.unlink()
    s = run_pipeline()
    assert s["rows_read"] == 0 and s["shipments"]["inserted"] == 0


def test_unrecognised_and_header_only_files(env):
    from pipeline.runner import run_pipeline
    (env / "data" / "random.csv").write_text("foo,bar\n1,2\n")
    (env / "data" / "shipments_empty.csv").write_text(
        "shipment_id,customer_id,source_city,destination_city,agent_id,shipment_date,expected_date,actual_date,"
        "delivery_cost,distance_km,status\n")
    s = run_pipeline()
    ent = {f["file"]: f["entity"] for f in s["files"]}
    assert ent["random.csv"] == "unrecognised" and ent["shipments_empty.csv"] == "shipment"
    assert s["shipments"]["inserted"] == 13


def test_failed_run_rolls_back(env, loaded, monkeypatch):
    import pytest
    from pipeline import loader, runner
    p = env / "data" / "shipments.csv"
    p.write_text(p.read_text() + "S99,C1,Mumbai,Pune,A1,2026-11-01,2026-11-03,,10,10,REGISTERED\n")

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error (simulated)")
    monkeypatch.setattr(loader, "load_events", boom)
    with pytest.raises(sqlite3.OperationalError):
        runner.run_pipeline()
    conn = connect(env / "fleetops.db")
    assert conn.execute("SELECT count(*) FROM shipments WHERE shipment_id='S99'").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM pipeline_runs ORDER BY run_id DESC").fetchone()[0] == "FAILED"
