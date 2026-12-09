from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool

from backend.database import get_db
from backend.errors import AppError
from backend.services import data
from pipeline.runner import PipelineBusy, run_pipeline

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


@router.post("/run")
async def run():
    """Run bronze -> silver -> load -> gold over every CSV in /data. Safe to repeat."""
    try:
        summary = await run_in_threadpool(run_pipeline)
    except PipelineBusy as e:
        raise AppError(409, "PIPELINE_BUSY", str(e)) from None
    except Exception as e:
        raise AppError(500, "PIPELINE_FAILED", f"{type(e).__name__}: {e}") from None
    data.invalidate()
    return summary


@router.get("/runs")
def runs(limit: int = Query(20, ge=1, le=200), conn=Depends(get_db)):
    rows = conn.execute("""SELECT run_id, started_at, finished_at, status, files_read, rows_read, rows_loaded,
                           rows_rejected, error FROM pipeline_runs ORDER BY run_id DESC LIMIT ?""", [limit])
    return [dict(r) for r in rows]


@router.get("/runs/{run_id}")
def run_detail(run_id: int, conn=Depends(get_db)):
    r = conn.execute("SELECT * FROM pipeline_runs WHERE run_id=?", [run_id]).fetchone()
    if r is None:
        raise AppError(404, "RUN_NOT_FOUND", f"Pipeline run {run_id} not found")
    out = dict(r)
    out["summary"] = json.loads(out.pop("summary_json") or "null")
    return out


@router.get("/rejects")
def rejects(reason: Optional[str] = Query(None, max_length=60), entity: Optional[str] = Query(None, max_length=20),
            limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), conn=Depends(get_db)):
    where, args = [], []
    if reason:
        where.append("reason_code = ?"); args.append(reason)
    if entity:
        where.append("entity = ?"); args.append(entity)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    total = conn.execute(f"SELECT count(*) FROM rejected_records {clause}", args).fetchone()[0]
    rows = conn.execute(f"""SELECT id, run_id, entity, source_file, row_number, record_key, reason_code,
                            reason_detail, raw_data, rejected_at FROM rejected_records {clause}
                            ORDER BY id LIMIT ? OFFSET ?""", [*args, limit, offset])
    by_reason = conn.execute("""SELECT reason_code, entity, count(*) AS n FROM rejected_records
                                GROUP BY reason_code, entity ORDER BY n DESC""")
    items = []
    for r in rows:
        d = dict(r)
        d["raw_data"] = json.loads(d["raw_data"])
        items.append(d)
    return {"total": total, "by_reason": [dict(r) for r in by_reason], "items": items}
