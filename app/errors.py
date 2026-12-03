"""All errors leave the API as RFC 7807 application/problem+json."""
import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("app")


class Problem(Exception):
    def __init__(self, status: int, title: str, detail: str = "", headers: dict | None = None):
        self.status, self.title, self.detail, self.headers = status, title, detail, headers


def _resp(status: int, title: str, detail: str, request: Request, headers=None, **extra):
    body = {"type": "about:blank", "title": title, "status": status, "detail": detail,
            "instance": str(request.url.path), **extra}
    return JSONResponse(body, status_code=status, media_type="application/problem+json", headers=headers)


def install(app: FastAPI) -> None:
    @app.exception_handler(Problem)
    async def _problem(request: Request, exc: Problem):
        return _resp(exc.status, exc.title, exc.detail, request, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        errors = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return _resp(422, "Validation failed", "One or more fields are invalid.", request, errors=errors)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return _resp(exc.status_code, "Not found" if exc.status_code == 404 else "HTTP error", str(exc.detail), request)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        rid = uuid.uuid4().hex[:12]
        log.exception("unhandled error request_id=%s", rid)  # stack trace goes to logs, never the client
        return _resp(500, "Internal error", f"Something went wrong. Quote request id {rid} to support.", request, request_id=rid)
