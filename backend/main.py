"""FleetOps API. Run:  uvicorn backend.main:app --reload   (from the FleetOps folder)"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from backend import errors
from backend.database import init_db
from backend.routes import analytics, meta, pipeline, shipments
from config import settings

log = logging.getLogger("fleetops.api")


def _setup_logging() -> None:
    cfg = settings()
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    if not log.handlers:
        h = logging.FileHandler(cfg.log_dir / "api.log", encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    _setup_logging()
    init_db()
    log.info("API started, db=%s", settings().db_path)
    yield


app = FastAPI(title="FleetOps API", version="1.0.0", lifespan=lifespan,
              description="Logistics & delivery intelligence: shipments, analytics, risk, pipeline.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
errors.register(app)


@app.middleware("http")
async def access_log(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    if request.method != "GET" or response.status_code >= 400:
        log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code,
                 (time.perf_counter() - t0) * 1000)
    return response


for r in (shipments.router, analytics.router, pipeline.router, meta.router):
    app.include_router(r)
