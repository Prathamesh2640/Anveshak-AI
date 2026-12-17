"""The one error shape of the API: {"error": {code, message, details, trace_id}}."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

_CODE_FOR_STATUS = {
    400: "invalid_request",
    403: "forbidden",
    404: "not_found",
    405: "invalid_request",
    413: "payload_too_large",
}


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details
        self.headers = headers


def error_response(
    code: str,
    message: str,
    status: int,
    trace_id: str,
    details: Any = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = {"code": code, "message": message, "details": details, "trace_id": trace_id}
    return JSONResponse({"error": body}, status_code=status, headers=headers)


async def _app_error(request: Request, exc: AppError) -> JSONResponse:
    return error_response(
        exc.code, exc.message, exc.status, request.state.request_id, exc.details, exc.headers
    )


async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    code = _CODE_FOR_STATUS.get(exc.status_code, "internal")
    headers = dict(exc.headers or {})
    return error_response(code, str(exc.detail), exc.status_code, request.state.request_id, headers=headers)


async def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    # field and reason only: echoing the input could repeat a secret back
    details = [{"field": ".".join(map(str, e["loc"])), "problem": e["msg"]} for e in exc.errors()]
    return error_response(
        "invalid_request", "The request is not valid.", 422, request.state.request_id, details
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)  # type: ignore[arg-type]
    app.add_exception_handler(HTTPException, _http_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _invalid_request)  # type: ignore[arg-type]
