from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_DIR = ROOT / "gateway"


def _load_gateway_app():
    if str(GATEWAY_DIR) in sys.path:
        sys.path.remove(str(GATEWAY_DIR))
    sys.path.insert(0, str(GATEWAY_DIR))
    # Remove any cached 'app' module from other services
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    spec = importlib.util.spec_from_file_location("app.main", GATEWAY_DIR / "app/main.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["app.main"] = module
    spec.loader.exec_module(module)
    return module


def test_gateway_auth_and_routing_resolution() -> None:
    gw = _load_gateway_app()
    assert gw.resolve_report_upstream("lowest-attendance")[0] == "report-service"
    assert gw.resolve_report_upstream("lectures/123/materials")[0] == "report-service"
    assert gw.resolve_report_upstream("students/by-card/SEED-000001")[0] == "report-service"
    assert gw.resolve_report_upstream("classroom-capacity")[0] == "room-report-service"
    assert gw.resolve_report_upstream("courses")[0] == "room-report-service"
    assert gw.resolve_report_upstream("group-lecture-hours")[0] == "group-hours-report-service"
    assert gw.resolve_report_upstream("groups")[0] == "group-hours-report-service"
    assert gw.resolve_report_upstream("unknown-endpoint") is None

    with TestClient(gw.app) as client:
        assert client.get("/health").status_code == 200
        # Missing JWT -> 401
        resp = client.get("/api/v1/reports/lowest-attendance")
        assert resp.status_code == 401
        # Invalid creds -> 401
        bad = client.post(
            "/api/v1/auth/token",
            json={"username": "api-user", "password": "wrong-password"},
        )
        assert bad.status_code == 401
        # Valid creds -> 200 Bearer JWT
        ok = client.post(
            "/api/v1/auth/token",
            json={"username": "api-user", "password": "api-password"},
        )
        assert ok.status_code == 200
        token = ok.json()["access_token"]
        # Unknown report path with valid JWT -> 404
        not_found = client.get(
            "/api/v1/reports/does-not-exist",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert not_found.status_code == 404


def test_gateway_openapi_merge_and_proxy_passthrough() -> None:
    gw = _load_gateway_app()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            host = request.url.host
            if host == "report-service":
                path = "/api/v1/reports/lowest-attendance"
            elif host == "room-report-service":
                path = "/api/v1/reports/classroom-capacity"
            else:
                path = "/api/v1/reports/group-lecture-hours"
            return httpx.Response(
                200,
                json={
                    "openapi": "3.1.0",
                    "info": {"title": host, "version": "1.0.0"},
                    "paths": {path: {"get": {"operationId": "run", "responses": {"200": {"description": "ok"}}}}},
                },
            )
        return httpx.Response(
            200,
            json={"ok": True, "path": request.url.path},
            headers={
                "X-Cache": "HIT",
                "X-Data-Sources": "postgresql",
                "X-Fallback": "neo4j->postgresql",
            },
        )

    with TestClient(gw.app) as client:
        gw.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        schema = client.get("/openapi.json")
        assert schema.status_code == 200
        paths = schema.json()["paths"]
        assert "/api/v1/reports/lowest-attendance" in paths
        assert "/api/v1/reports/classroom-capacity" in paths
        assert "/api/v1/reports/group-lecture-hours" in paths
        assert paths["/api/v1/reports/lowest-attendance"]["get"]["security"] == [
            {"BearerAuth": []}
        ]

        token = client.post(
            "/api/v1/auth/token",
            json={"username": "api-user", "password": "api-password"},
        ).json()["access_token"]
        proxied = client.get(
            "/api/v1/reports/students/by-card/SEED-000001",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert proxied.status_code == 200
        assert proxied.headers["X-Cache"] == "HIT"
        assert proxied.headers["X-Data-Sources"] == "postgresql"
        assert proxied.headers["X-Fallback"] == "neo4j->postgresql"
