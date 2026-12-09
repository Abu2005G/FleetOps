"""Orchestrates bronze -> silver -> load -> gold. Re-runnable; one run at a time."""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd

from backend.database import connect, init_db, transaction
from backend.services.data import load_bundle
from config import settings
from pipeline import analytics, cleaning, loader
from pipeline.ingestion import ingest

log = logging.getLogger("fleetops.pipeline")
reject_log = logging.getLogger("fleetops.rejects")
_run_lock = threading.Lock()


class PipelineBusy(Exception):
    pass


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name, fname in (("fleetops.pipeline", "pipeline.log"), ("fleetops.rejects", "rejected_records.log")):
        lg = logging.getLogger(name)
        lg.setLevel(logging.INFO)
        target = str(log_dir / fname)
        if not any(getattr(h, "baseFilename", None) == target for h in lg.handlers):
            for h in [h for h in lg.handlers if isinstance(h, logging.FileHandler)]:
                lg.removeHandler(h)  # log dir changed (tests) - swap handler
            fh = logging.FileHandler(target, encoding="utf-8")
            fh.setFormatter(fmt)
            lg.addHandler(fh)


def run_pipeline() -> dict:
    if not _run_lock.acquire(blocking=False):
        raise PipelineBusy("A pipeline run is already in progress")
    try:
        return _run()
    finally:
        _run_lock.release()


def _run() -> dict:
    cfg = settings()
    setup_logging(cfg.log_dir)
    init_db(cfg.db_path)
    conn = connect(cfg.db_path)
    t0 = time.perf_counter()
    started = datetime.now().isoformat(timespec="seconds")
    run_id = conn.execute("INSERT INTO pipeline_runs (started_at, status) VALUES (?, 'RUNNING')",
                          [started]).lastrowid
    log.info("run %s: started (data=%s)", run_id, cfg.data_dir)
    try:
        # ---------- bronze
        files = ingest(cfg.data_dir, cfg.bronze_dir)
        known_hashes = {r[0] for r in conn.execute("SELECT file_hash FROM ingested_files")}
        by_entity: dict[str, list[pd.DataFrame]] = {"customer": [], "agent": [], "shipment": [], "event": []}
        file_report = []
        rows_read = 0
        for f in files:
            is_new = f.file_hash not in known_hashes
            if is_new:
                conn.execute("INSERT OR IGNORE INTO ingested_files VALUES (?,?,?,?,?)",
                             [f.file_hash, f.name, str(f.bronze_path), run_id, started])
            n = 0
            if f.entity:
                df = cleaning.read_raw(f)
                n = len(df)
                by_entity[f.entity].append(df)
            rows_read += n
            file_report.append({"file": f.name, "entity": f.entity or "unrecognised", "rows": n,
                                "new_content": is_new, "bronze": f.bronze_path.name})

        # ---------- silver
        customers, rej_c = cleaning.clean_customers(by_entity["customer"])
        agents, rej_a = cleaning.clean_agents(by_entity["agent"])
        db_customers = {r[0] for r in conn.execute("SELECT customer_id FROM customers")}
        db_agents = {r[0] for r in conn.execute("SELECT agent_id FROM delivery_agents")}
        shipments, rej_s = cleaning.clean_shipments(
            by_entity["shipment"], db_customers | set(customers["customer_id"]), db_agents | set(agents["agent_id"]))
        api_ids = {r[0] for r in conn.execute("SELECT shipment_id FROM shipments WHERE origin='api'")}
        csv_ids = {r[0] for r in conn.execute("SELECT shipment_id FROM shipments WHERE origin='csv'")}
        rejected_ids = {r["record_key"] for r in rej_s if r["record_key"]}
        events, rej_e = cleaning.clean_events(by_entity["event"], (set(shipments["shipment_id"]) - api_ids) | csv_ids,
                                              rejected_ids)

        # ---------- load (single transaction: all or nothing)
        with transaction(conn):
            loader.upsert_customers(conn, customers)
            loader.upsert_agents(conn, agents)
            ship_stats, rej_l = loader.load_shipments(conn, shipments, set(events["shipment_id"]))
            events_new = loader.load_events(conn, events)
            rejects = rej_c + rej_a + rej_s + rej_e + rej_l
            rejects_new = loader.save_rejects(conn, rejects, run_id)

        for r in rejects:
            reject_log.info("run=%s %s %s:%s key=%s %s - %s", run_id, r["entity"], r["source_file"],
                            r["row_number"], r["record_key"], r["reason_code"], r["reason_detail"])

        # ---------- silver files
        cfg.silver_dir.mkdir(parents=True, exist_ok=True)
        customers.to_csv(cfg.silver_dir / "customers.csv", index=False)
        agents.to_csv(cfg.silver_dir / "delivery_agents.csv", index=False)
        shipments.to_csv(cfg.silver_dir / "shipments.csv", index=False)
        events.to_csv(cfg.silver_dir / "tracking_events.csv", index=False)
        pd.DataFrame(rejects).to_csv(cfg.silver_dir / "rejected_records.csv", index=False)

        # ---------- gold
        gold_files = write_gold(conn, cfg.gold_dir, cfg.as_of)

        reasons = Counter(r["reason_code"] for r in rejects)
        summary = {
            "run_id": run_id, "status": "SUCCESS", "started_at": started,
            "duration_seconds": round(time.perf_counter() - t0, 3),
            "files": file_report, "rows_read": rows_read,
            "valid": {"customers": len(customers), "agents": len(agents),
                      "shipments": len(shipments), "events": len(events)},
            "shipments": ship_stats, "history_events_added": events_new,
            "rejected": len(rejects), "rejected_new": rejects_new,
            "rejects_by_reason": dict(reasons.most_common()), "gold_files": gold_files,
        }
        loaded = ship_stats["inserted"] + ship_stats["updated"]
        conn.execute("""UPDATE pipeline_runs SET finished_at=?, status='SUCCESS', files_read=?, rows_read=?,
                        rows_loaded=?, rows_rejected=?, summary_json=? WHERE run_id=?""",
                     [datetime.now().isoformat(timespec="seconds"), len(files), rows_read, loaded,
                      len(rejects), json.dumps(summary), run_id])
        log.info("run %s: SUCCESS in %.2fs rows=%s inserted=%s updated=%s unchanged=%s rejected=%s (new %s) %s",
                 run_id, summary["duration_seconds"], rows_read, ship_stats["inserted"], ship_stats["updated"],
                 ship_stats["unchanged"], len(rejects), rejects_new, dict(reasons))
        return summary
    except Exception as e:
        log.exception("run %s: FAILED", run_id)
        conn.execute("UPDATE pipeline_runs SET finished_at=?, status='FAILED', error=? WHERE run_id=?",
                     [datetime.now().isoformat(timespec="seconds"), f"{type(e).__name__}: {e}", run_id])
        raise
    finally:
        conn.close()


def write_gold(conn, gold_dir: Path, as_of) -> list[str]:
    gold_dir.mkdir(parents=True, exist_ok=True)
    b = load_bundle(conn, as_of)
    df = b.shipments
    outputs = {
        "overview.csv": pd.DataFrame(list(analytics.overview(df).items()), columns=["metric", "value"]),
        "agent_performance.csv": b.agent_perf,
        "city_stats.csv": analytics.city_stats(df),
        "top_routes.csv": analytics.top_routes(df, n=25),
        "daily_trends.csv": analytics.daily_trends(df),
        "status_distribution.csv": analytics.status_distribution(df),
        "cost_efficiency.csv": analytics.cost_efficiency(df),
        "risk_scores.csv": b.risk[["shipment_id", "status", "agent_id", "route", "risk_score", "risk_level", "risk_factors"]],
        "high_risk_shipments.csv": b.risk[b.risk["risk_level"] == "HIGH"][
            ["shipment_id", "status", "agent_id", "route", "expected_date", "risk_score", "risk_factors"]],
        "delayed_shipments.csv": df[df["is_delayed"]][
            ["shipment_id", "status", "agent_id", "route", "expected_date", "actual_date", "delay_days"]],
    }
    for name, frame in outputs.items():
        frame.to_csv(gold_dir / name, index=False)
    return sorted(outputs)


if __name__ == "__main__":
    print(json.dumps(run_pipeline(), indent=2))
