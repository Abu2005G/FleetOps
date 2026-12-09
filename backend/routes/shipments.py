from __future__ import annotations

import sqlite3
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from backend.database import get_db
from backend.models import (ErrorResponse, HistoryEntry, Shipment, ShipmentCreate, ShipmentDetail,
                            ShipmentPage, ShipmentUpdate, StatusUpdate)
from backend.routes.deps import as_of, filters
from backend.services import data, shipments as svc
from pipeline import analytics

router = APIRouter(prefix="/shipments", tags=["shipments"])
ERRORS = {404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}}
RISK_COLS = ["risk_score", "risk_level", "risk_factors"]


def _detail(conn: sqlite3.Connection, sid: str, today: date) -> dict:
    rec = svc.fetch(conn, sid)
    out = svc.to_out(rec, today, data.risk_for_one(conn, rec, today))
    out["history"] = svc.history(conn, sid)
    return out


@router.post("", status_code=201, response_model=ShipmentDetail, responses=ERRORS)
def create_shipment(body: ShipmentCreate, conn=Depends(get_db), today: date = Depends(as_of)):
    rec = svc.create(conn, body, today)
    return _detail(conn, rec["shipment_id"], today)


@router.get("", response_model=ShipmentPage)
def list_shipments(
    f: dict = Depends(filters),
    q: Optional[str] = Query(None, max_length=40, description="Shipment ID contains (case-insensitive)"),
    risk_level: Optional[Literal["LOW", "MEDIUM", "HIGH"]] = None,
    delayed_only: bool = False,
    sort: Literal["shipment_date", "-shipment_date", "risk_score", "-risk_score", "shipment_id"] = "-shipment_date",
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    conn=Depends(get_db), today: date = Depends(as_of),
):
    b = data.get_bundle(conn, today)
    df = analytics.apply_filters(b.shipments, f)
    if q:
        df = df[df["shipment_id"].str.contains(q, case=False, regex=False)]
    df = df.merge(b.risk[["shipment_id", *RISK_COLS]], on="shipment_id", how="left")
    if risk_level:
        df = df[df["risk_level"] == risk_level]
    if delayed_only:
        df = df[df["is_delayed"]]
    key = sort.lstrip("-")
    df = df.sort_values([key, "shipment_id"], ascending=[not sort.startswith("-"), True], na_position="last")
    page = df.iloc[offset: offset + limit]
    cols = ["shipment_id", *svc.FIELDS, "origin", "created_at", "updated_at", "is_delayed", *RISK_COLS]
    items = analytics.to_records(page[cols])
    for it in items:
        if it["risk_score"] is not None:
            it["risk_score"] = int(it["risk_score"])
    return {"items": items, "total": int(len(df)), "limit": limit, "offset": offset}


@router.get("/{shipment_id}", response_model=ShipmentDetail, responses=ERRORS)
def get_shipment(shipment_id: str, conn=Depends(get_db), today: date = Depends(as_of)):
    return _detail(conn, shipment_id, today)


@router.put("/{shipment_id}", response_model=ShipmentDetail, responses=ERRORS)
def update_shipment(shipment_id: str, body: ShipmentUpdate, conn=Depends(get_db), today: date = Depends(as_of)):
    svc.update(conn, shipment_id, body, today)
    return _detail(conn, shipment_id, today)


@router.patch("/{shipment_id}/status", response_model=ShipmentDetail, responses=ERRORS)
def update_status(shipment_id: str, body: StatusUpdate, conn=Depends(get_db), today: date = Depends(as_of)):
    svc.change_status(conn, shipment_id, body, today)
    return _detail(conn, shipment_id, today)


@router.get("/{shipment_id}/history", response_model=list[HistoryEntry], responses=ERRORS)
def get_history(shipment_id: str, conn=Depends(get_db)):
    return svc.history(conn, shipment_id)
