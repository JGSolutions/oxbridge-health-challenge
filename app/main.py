"""FastAPI application for the Health Approval project.

Each caller group has its own surface: provider offices submit requests in
:mod:`app.requests.routes`, members read their own in
:mod:`app.member.routes`, reviewers work from
:mod:`app.reviewer.routes`, and admins reassign in :mod:`app.admin.routes`.
"""

from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import db
from app.admin.routes import router as admin_router
from app.config import IS_PRODUCTION
from app.domain.validation import validation_detail
from app.member.routes import router as member_router
from app.requests.routes import router as requests_router
from app.reviewer.routes import router as reviewer_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Release pooled database connections when the process stops."""
    yield
    db.close_pool()


app = FastAPI(
    title="Health Approval API",
    version="0.1.0",
    description="REST API for the Health Approval project.",
    telemetry={"tracing": False, "metrics": False, "logs": False},
    lifespan=lifespan,
    # The schema documents the whole patient-data surface, so it stays a
    # local-only convenience.
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)

app.include_router(requests_router)
app.include_router(member_router)
app.include_router(reviewer_router)
app.include_router(admin_router)


@app.get("/healthz", include_in_schema=False)
def healthz() -> JSONResponse:
    """Answer the load balancer's health check, including the database hop."""
    try:
        db.check()
    except psycopg.Error:
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(content={"status": "ok"})


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Answer body-shape rejections with the same envelope as business ones."""
    return JSONResponse(
        status_code=422,
        content={"detail": validation_detail(exc)},
    )


__all__ = ["app"]
