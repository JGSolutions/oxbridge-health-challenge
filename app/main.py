"""FastAPI application for the Health Approval project.

Each actor group owns its own API surface module, so one group's roadmap can
move without touching another's: provider offices submit requests in
:mod:`app.provider_office`, and member, reviewer, operations, and later auditor
surfaces plug in here the same way. Identity and the rejection envelope live in
:mod:`app.auth` and :mod:`app.errors` so every surface behaves the same.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.errors import validation_detail
from app.members import router as member_router
from app.provider_office import _record_rejected_submission
from app.provider_office import router as provider_office_router

app = FastAPI(
    title="Health Approval API",
    version="0.1.0",
    description="REST API for the Health Approval project.",
    telemetry={"tracing": False, "metrics": False, "logs": False},
)

app.include_router(provider_office_router)
app.include_router(member_router)


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Answer body-shape rejections with the same envelope as business rejections."""
    return JSONResponse(
        status_code=422,
        content={"detail": validation_detail(exc)},
    )


__all__ = ["app", "_record_rejected_submission"]
