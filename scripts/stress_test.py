"""Evaluator-style stress test against a LIVE server on a large generated dataset.

    python scripts/stress_test.py                 # 50k shipments (default)
    python scripts/stress_test.py --shipments 5000

Everything runs in a throwaway directory; your real ./data and DB are untouched.
Exits non-zero if any check fails.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import socket
import sqlite3
import statistics
import string
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}  {detail}")


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shipments", type=int, default=50_000)
    args = ap.parse_args()
    home = Path(tempfile.mkdtemp(prefix="fleetops_stress_"))
    as_of = date.today().isoformat()
    os.environ.update(FLEETOPS_HOME=str(home), FLEETOPS_AS_OF=as_of)
    from scripts.generate_data import generate
    from pipeline.runner import run_pipeline

    # ------------------------------------------------------------ 1. pipeline at scale
    print(f"\n[1] Pipeline at scale: {args.shipments:,} shipments  (home={home})")
    gen = generate(home / "data", args.shipments, seed=7, end=date.today())
    t = time.perf_counter(); s1 = run_pipeline(); t1 = time.perf_counter() - t
    t = time.perf_counter(); s2 = run_pipeline(); t2 = time.perf_counter() - t
    print(f"      first run {t1:.1f}s, re-run {t2:.1f}s; rows read {s1['rows_read']:,}")
    check("first run loads shipments", s1["shipments"]["inserted"] > 0.85 * args.shipments,
          f"{s1['shipments']['inserted']:,} inserted")
    check("re-run inserts/updates nothing", s2["shipments"]["inserted"] == 0 and s2["shipments"]["updated"] == 0)
    check("re-run adds no rejects / history", s2["rejected_new"] == 0 and s2["history_events_added"] == 0)
    ship_rows = sum(f["rows"] for f in s1["files"] if f["entity"] == "shipment")
    db = sqlite3.connect(home / "fleetops.db")
    ship_rej = db.execute("SELECT count(*) FROM rejected_records WHERE entity='shipment'").fetchone()[0]
    check("every input shipment row is loaded or rejected (no silent loss)",
          ship_rows == s1["valid"]["shipments"] + ship_rej,
          f"{ship_rows:,} rows = {s1['valid']['shipments']:,} valid + {ship_rej:,} rejected")
    check("pipeline < 60s at this scale", t1 < 60, f"{t1:.1f}s")

    # ------------------------------------------------------------ 2. live server
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port),
                            "--log-level", "warning"], cwd=ROOT, env=os.environ.copy())
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        cli = httpx.Client(base_url=base, timeout=60)
        cli.get("/analytics/overview")  # warm the analytics cache

        print("\n[2] Read load: 600 mixed GETs, 16 threads")
        agents = [a["agent_id"] for a in cli.get("/agents").json()]
        paths = [("/analytics/overview", {}), ("/analytics/agents", {}), ("/analytics/risk", {"level": "HIGH"}),
                 ("/analytics/cities", {}), ("/analytics/routes", {}), ("/analytics/trends", {}),
                 ("/analytics/alerts", {}), ("/shipments", {"limit": 50}),
                 ("/analytics/overview", {"destination_city": "Kolkata", "status": "DELIVERED"}),
                 ("/shipments", {"q": "SHP0001", "sort": "-risk_score"})]
        lat: dict[str, list[float]] = {}
        codes = Counter()

        def hit(i):
            p, prm = paths[i % len(paths)]
            prm = dict(prm)
            if i % 7 == 0:
                prm["agent_id"] = random.choice(agents)
            t0 = time.perf_counter()
            r = httpx.get(base + p, params=prm, timeout=60)
            return p, r.status_code, (time.perf_counter() - t0) * 1000

        t = time.perf_counter()
        with ThreadPoolExecutor(16) as ex:
            for p, code, ms in ex.map(hit, range(600)):
                lat.setdefault(p, []).append(ms); codes[code] += 1
        wall = time.perf_counter() - t
        allms = [m for v in lat.values() for m in v]
        for p, v in lat.items():
            print(f"      {p:<24} p50 {pct(v, 50):6.0f} ms   p95 {pct(v, 95):6.0f} ms")
        check("all reads succeed", set(codes) == {200}, str(dict(codes)))
        check("read p95 < 2000 ms", pct(allms, 95) < 2000, f"p95 {pct(allms, 95):.0f} ms, {600 / wall:.0f} req/s")

        print("\n[3] Race: 25 concurrent DELIVERED on one shipment")
        new = {"shipment_id": "RACE1", "customer_id": "C00001", "agent_id": agents[0], "source_city": "Mumbai",
               "destination_city": "Pune", "shipment_date": as_of, "expected_date": as_of,
               "delivery_cost": 100, "distance_km": 150}
        check("create", cli.post("/shipments", json=new).status_code == 201)
        for st in ("PICKED_UP", "IN_TRANSIT", "OUT_FOR_DELIVERY"):
            cli.patch("/shipments/RACE1/status", json={"status": st})
        with ThreadPoolExecutor(25) as ex:
            rs = list(ex.map(lambda _: httpx.patch(f"{base}/shipments/RACE1/status", timeout=60,
                                                   json={"status": "DELIVERED", "actual_date": as_of}), range(25)))
        c = Counter(r.status_code for r in rs)
        check("exactly one wins, rest get 422", c == Counter({200: 1, 422: 24}), str(dict(c)))
        h = cli.get("/shipments/RACE1/history").json()
        check("exactly one DELIVERED history row", sum(x["to_status"] == "DELIVERED" for x in h) == 1)

        print("\n[4] Race: 25 concurrent creates with the same ID")
        with ThreadPoolExecutor(25) as ex:
            rs = list(ex.map(lambda _: httpx.post(f"{base}/shipments", json={**new, "shipment_id": "RACE2"},
                                                  timeout=60), range(25)))
        c = Counter(r.status_code for r in rs)
        check("exactly one 201, rest 409", c == Counter({201: 1, 409: 24}), str(dict(c)))

        print("\n[5] Concurrent pipeline runs (3 at once)")
        with ThreadPoolExecutor(3) as ex:
            rs = list(ex.map(lambda _: httpx.post(f"{base}/pipeline/run", timeout=300), range(3)))
        c = Counter(r.status_code for r in rs)
        busy = [r.json()["error"]["code"] for r in rs if r.status_code == 409]
        check("one run executes, others get 409 PIPELINE_BUSY", c[200] >= 1 and c[200] + c[409] == 3
              and set(busy) <= {"PIPELINE_BUSY"}, str(dict(c)))

        print("\n[6] Mixed writes + reads during a pipeline run")
        def writer(i):
            body = {**new, "shipment_id": f"W{i:04d}"}
            r = httpx.post(f"{base}/shipments", json=body, timeout=60)
            if r.status_code == 201:
                r = httpx.patch(f"{base}/shipments/W{i:04d}/status", json={"status": "PICKED_UP"}, timeout=60)
            return r.status_code
        with ThreadPoolExecutor(12) as ex:
            pipe = ex.submit(lambda: httpx.post(f"{base}/pipeline/run", timeout=300).status_code)
            ws = list(ex.map(writer, range(150)))
            rs = list(ex.map(lambda i: hit(i)[1], range(150)))
        c = Counter(ws) + Counter(rs)
        check("no 5xx under mixed load", all(k < 500 for k in c), f"{dict(c)}, pipeline={pipe.result()}")
        check("all 150 writes landed", Counter(ws)[200] == 150, str(dict(Counter(ws))))

        print("\n[7] Fuzzing: 400 malformed requests")
        rnd = random.Random(1)
        junk = [None, "", " ", -1, -1e308, 1e308, "NaN", "Infinity", [], {}, {"$gt": ""}, True, "x" * 100_000,
                "'; DROP TABLE shipments; --", "../../etc/passwd", "😀🚚", "2026-02-30", "0000-00-00", 0, "\x00"]
        fields = list(new) + ["status", "actual_date", "extra"]
        fcodes = Counter()
        five = []
        for i in range(400):
            body = dict(new) if i % 2 else {}
            for _ in range(rnd.randint(1, 4)):
                body[rnd.choice(fields)] = rnd.choice(junk)
            kind = i % 4
            if kind == 0:
                r = cli.post("/shipments", json=body)
            elif kind == 1:
                r = cli.put(f"/shipments/SHP{rnd.randint(1, 999):06d}", json=body)
            elif kind == 2:
                r = cli.patch(f"/shipments/RACE2/status", json=body)
            else:
                r = cli.post("/shipments", content=bytes(rnd.getrandbits(8) for _ in range(rnd.randint(0, 300))),
                             headers={"content-type": "application/json"})
            fcodes[r.status_code] += 1
            if r.status_code >= 500:
                five.append((body, r.text[:200]))
            elif r.status_code >= 400 and "error" not in r.json():
                five.append(("no envelope", r.text[:200]))
        check("fuzz: zero 5xx and every error uses the envelope", not five, f"{dict(fcodes)} {five[:2]}")
        weird = ["' OR 1=1 --", "%00", "..%2F..%2Fetc", "😀", "A" * 5000]
        wc = [cli.get(f"/shipments/{w}").status_code for w in weird]
        check("hostile IDs in path -> 404, not 500", all(c in (404, 422) for c in wc), str(wc))
        qc = [cli.get("/shipments", params={"q": "%' OR '1'='1"}).status_code,
              cli.get("/pipeline/rejects", params={"reason": "x' OR 1=1 --"}).json()["total"]]
        check("SQL injection in query params is inert", qc == [200, 0], str(qc))
    finally:
        srv.terminate(); srv.wait(10)

    # ------------------------------------------------------------ 8. data integrity
    print("\n[8] Database integrity after the onslaught")
    db = sqlite3.connect(home / "fleetops.db")
    q = lambda sql: db.execute(sql).fetchone()[0]
    check("PRAGMA integrity_check", q("PRAGMA integrity_check") == "ok")
    check("no foreign-key violations", db.execute("PRAGMA foreign_key_check").fetchall() == [])
    rules = {
        "rule 1: DELIVERED has actual_date": "SELECT count(*) FROM shipments WHERE status='DELIVERED' AND actual_date IS NULL",
        "rule 4: actual >= shipment date": "SELECT count(*) FROM shipments WHERE actual_date < shipment_date",
        "rule 6: no negative cost/distance": "SELECT count(*) FROM shipments WHERE delivery_cost < 0 OR distance_km < 0",
        "rule 3: unique IDs": "SELECT count(*) - count(DISTINCT shipment_id) FROM shipments",
        "every shipment has history": "SELECT count(*) FROM shipments s WHERE NOT EXISTS (SELECT 1 FROM shipment_history h WHERE h.shipment_id=s.shipment_id)",
        "current status matches latest API status change": """SELECT count(*) FROM shipments s JOIN (
              SELECT shipment_id, to_status FROM shipment_history h1 WHERE source='api' AND event_type IN ('CREATED','STATUS_CHANGE')
              AND id = (SELECT max(id) FROM shipment_history h2 WHERE h2.shipment_id=h1.shipment_id AND source='api'
                        AND event_type IN ('CREATED','STATUS_CHANGE'))) last ON last.shipment_id=s.shipment_id
              WHERE s.origin='api' AND last.to_status <> s.status""",
    }
    for name, sql in rules.items():
        n = q(sql)
        check(name, n == 0, f"{n} violations")
    dupes = q("""SELECT count(*) FROM (SELECT file_hash, row_number, reason_code FROM rejected_records
                 GROUP BY 1,2,3 HAVING count(*) > 1)""")
    check("no duplicated rejects after 5+ runs", dupes == 0)

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "stress_report.json").write_text(json.dumps(
        {"shipments": args.shipments, "first_run_s": round(t1, 2), "rerun_s": round(t2, 2),
         "results": [{"check": n, "ok": ok, "detail": d} for n, ok, d in RESULTS]}, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
