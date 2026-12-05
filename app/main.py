"""FastAPI application for the Health Approval project.

Each caller group has its own surface: provider offices submit requests in
:mod:`app.requests.routes`; member, reviewer, and admin surfaces plug in the
same way as their roadmaps start.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.admin.routes import router as admin_router
from app.domain.validation import validation_detail
from app.requests.routes import router as requests_router
from app.reviewer.routes import router as reviewer_router

app = FastAPI(
    title="Health Approval API",
    version="0.1.0",
    description="REST API for the Health Approval project.",
    telemetry={"tracing": False, "metrics": False, "logs": False},
)

app.include_router(requests_router)
app.include_router(reviewer_router)
app.include_router(admin_router)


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
