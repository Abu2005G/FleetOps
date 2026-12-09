"""One error envelope for every failure: {"error": {"code", "message", "details"}}."""
from __future__ import annotations

import logging
import sqlite3

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.services.rules import RuleViolation

log = logging.getLogger("fleetops.api")


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def not_found(what: str, key: str) -> AppError:
    return AppError(404, f"{what.upper()}_NOT_FOUND", f"{what.capitalize()} '{key}' not found")


def _body(code: str, message: str, details=None) -> dict:
    return {"error": {"code": code, "message": message, "details": details}}


def register(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app(_: Request, e: AppError):
        return JSONResponse(_body(e.code, e.message, e.details), status_code=e.status)

    @app.exception_handler(RuleViolation)
    async def _rule(_: Request, e: RuleViolation):
        return JSONResponse(_body(e.code, e.message), status_code=422)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in err["loc"] if p != "body"), "message": err["msg"]}
                   for err in e.errors()]
        msg = "; ".join(f"{d['field']}: {d['message']}" for d in details[:5])
        return JSONResponse(_body("VALIDATION_ERROR", msg or "Invalid request", details), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(e.status_code, "HTTP_ERROR")
        return JSONResponse(_body(code, str(e.detail)), status_code=e.status_code)

    @app.exception_handler(sqlite3.IntegrityError)
    async def _integrity(_: Request, e: sqlite3.IntegrityError):
        log.warning("integrity error: %s", e)
        return JSONResponse(_body("CONSTRAINT_VIOLATION", f"Database constraint failed: {e}"), status_code=409)

    @app.exception_handler(sqlite3.OperationalError)
    async def _operational(_: Request, e: sqlite3.OperationalError):
        log.error("database operational error: %s", e)
        if "locked" in str(e) or "busy" in str(e):
            return JSONResponse(_body("DATABASE_BUSY", "Database is busy, retry shortly"), status_code=503)
        return JSONResponse(_body("DATABASE_ERROR", "Database error"), status_code=500)

    @app.exception_handler(sqlite3.Error)
    async def _db(_: Request, e: sqlite3.Error):
        log.error("database error: %s", e)
        return JSONResponse(_body("DATABASE_ERROR", "Database error"), status_code=500)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, e: Exception):
        log.exception("unhandled error")
        return JSONResponse(_body("INTERNAL_ERROR", "Unexpected server error"), status_code=500)
