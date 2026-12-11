from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, Security
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse

from app.auth import (
    LoginRequest,
    TokenResponse,
    authenticate_account,
    create_access_token,
    require_access_token,
)
from app.observability import (
    configure_gateway_logging,
    gateway_logger,
    logging_middleware,
)
from app.openapi import fetch_service_schemas, merge_openapi_schemas
from app.request_id import REQUEST_ID_HEADER, get_request_id, request_id_middleware

REPORT_SERVICE_URL = os.getenv("REPORT_SERVICE_URL", "http://report-service:8000")
ROOM_REPORT_SERVICE_URL = os.getenv(
    "ROOM_REPORT_SERVICE_URL", "http://room-report-service:8000"
)
GROUP_HOURS_REPORT_SERVICE_URL = os.getenv(
    "GROUP_HOURS_REPORT_SERVICE_URL", "http://group-hours-report-service:8000"
)

REPORT_SERVICES = {
    "reports_lab1": REPORT_SERVICE_URL,
    "reports_lab2": ROOM_REPORT_SERVICE_URL,
    "reports_lab3": GROUP_HOURS_REPORT_SERVICE_URL,
}


def resolve_report_upstream(path: str) -> tuple[str, str] | None:
    """Route /api/v1/reports/{path} to the owning report container."""
    clean = path.strip("/")
    if clean in {"group-lecture-hours", "groups"}:
        return "group-hours-report-service", GROUP_HOURS_REPORT_SERVICE_URL
    if clean in {"classroom-capacity", "courses"}:
        return "room-report-service", ROOM_REPORT_SERVICE_URL
    if (
        clean == "lowest-attendance"
        or clean.startswith("lectures/")
        or clean.startswith("students/by-card/")
    ):
        return "report-service", REPORT_SERVICE_URL
    return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    timeout = float(os.getenv("UPSTREAM_TIMEOUT_SECONDS", "5"))
    app.state.client = httpx.AsyncClient(timeout=timeout, trust_env=False)
    app.state.merged_openapi = None
    yield
    await app.state.client.aclose()


configure_gateway_logging()

app = FastAPI(
    title="University Reports API Gateway",
    version="1.0.0",
    lifespan=lifespan,
    openapi_url=None,
    docs_url=None,
    redoc_url=None,
)
# Register logging first, request_id second so request_id runs outermost.
app.middleware("http")(logging_middleware)
app.middleware("http")(request_id_middleware)


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
    detail = (
        exc.detail
        if isinstance(exc.detail, dict)
        else {"code": "HTTP_ERROR", "message": str(exc.detail), "details": {}}
    )
    detail.setdefault("request_id", get_request_id())
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": detail},
        headers=exc.headers,
    )


@app.get("/health", tags=["system"], summary="Gateway health check")
async def health() -> dict[str, str]:
    """Return the health status of the gateway."""
    return {"status": "ok"}


@app.post("/api/v1/auth/token", response_model=TokenResponse, tags=["auth"])
async def issue_token(payload: LoginRequest) -> TokenResponse:
    """Authenticate a configured account and issue a short-lived access token."""
    account = authenticate_account(payload.username, payload.password)
    return create_access_token(account)


@app.get("/openapi.json", include_in_schema=False)
async def openapi_schema(request: Request) -> JSONResponse:
    """Return one public contract assembled from all report services."""
    if request.app.state.merged_openapi is None:
        try:
            service_schemas = await fetch_service_schemas(
                request.app.state.client, REPORT_SERVICES
            )
            request.app.state.merged_openapi = merge_openapi_schemas(
                request.app.routes, service_schemas
            )
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(
                503,
                {
                    "code": "OPENAPI_UNAVAILABLE",
                    "message": "Unable to assemble the API documentation",
                    "details": {"reason": str(exc)},
                },
            ) from exc
    return JSONResponse(request.app.state.merged_openapi)


@app.get("/docs", include_in_schema=False)
async def swagger_ui() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="University Reports API Gateway - Swagger UI",
    )


@app.get("/redoc", include_in_schema=False)
async def redoc() -> HTMLResponse:
    return get_redoc_html(
        openapi_url="/openapi.json",
        title="University Reports API Gateway - ReDoc",
    )


@app.api_route(
    "/api/v1/reports/{path:path}",
    methods=["GET"],
    dependencies=[Security(require_access_token)],
    include_in_schema=False,
)
async def proxy_reports(request: Request, path: str) -> Response:
    """Forward an authenticated report request to the owning report container."""
    target = resolve_report_upstream(path)
    if target is None:
        raise HTTPException(
            404,
            {
                "code": "REPORT_NOT_FOUND",
                "message": "Unknown report endpoint",
                "details": {"path": path},
            },
        )
    service_name, base_url = target
    upstream = f"{base_url}/api/v1/reports/{path}"
    gateway_logger.info(
        "Forwarding %s /api/v1/reports/%s -> %s",
        request.method,
        path,
        service_name,
        extra={
            "event": "gateway.proxy.forward",
            "upstream_service": service_name,
            "upstream_url": upstream,
        },
    )
    try:
        response = await request.app.state.client.request(
            request.method,
            upstream,
            timeout=float(os.getenv("REPORT_TIMEOUT_SECONDS", "60")),
            params=request.query_params.multi_items(),
            content=await request.body(),
            headers={
                "content-type": request.headers.get("content-type", "application/json"),
                REQUEST_ID_HEADER: get_request_id(),
            },
        )
    except httpx.TimeoutException as exc:
        raise HTTPException(
            503,
            {
                "code": "UPSTREAM_TIMEOUT",
                "message": f"{service_name} timed out",
                "details": {"service": service_name},
            },
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            503,
            {
                "code": "DEPENDENCY_UNAVAILABLE",
                "message": f"{service_name} is unavailable",
                "details": {"service": service_name},
            },
        ) from exc
    passthrough_headers = {
        "content-type": response.headers.get("content-type", "application/json"),
        REQUEST_ID_HEADER: get_request_id(),
    }
    for header_name in ("X-Cache", "X-Data-Sources", "X-Fallback"):
        if value := response.headers.get(header_name):
            passthrough_headers[header_name] = value
    return Response(
        content=response.content,
        status_code=response.status_code,
        headers=passthrough_headers,
    )
