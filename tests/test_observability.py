from __future__ import annotations

import json
import logging

import httpx
from fastapi.testclient import TestClient

from shared.observability import (
    FlowTracker,
    JsonLogFormatter,
    reset_current_request_id,
    set_current_request_id,
)
from tests.test_gateway import _load_gateway_app


def test_flow_tracker_emits_structured_json_logs(caplog) -> None:
    flow = FlowTracker(endpoint="lowest-attendance", service_name="test-service")
    formatter = JsonLogFormatter("test-service")
    token = set_current_request_id("req-test-123")
    try:
        with caplog.at_level(logging.INFO, logger="data_flow"):
            with flow.step(
                source="elasticsearch",
                operation="search_all_lecture_ids",
                populates=["lecture_ids"],
                term="граф",
            ) as step:
                step.set(rows_out=5)
            flow.finish(
                sources_used=["elasticsearch"],
                rows_out=5,
                field_provenance={"lecture_selection": "elasticsearch"},
            )
            formatted_logs = [json.loads(formatter.format(rec)) for rec in caplog.records]
    finally:
        reset_current_request_id(token)
    step_log = next(
        item for item in formatted_logs if item.get("event") == "data_flow.step"
    )
    summary_log = next(
        item for item in formatted_logs if item.get("event") == "data_flow.summary"
    )
    assert step_log["service"] == "test-service"
    assert step_log["request_id"] == "req-test-123"
    assert step_log["source"] == "elasticsearch"
    assert step_log["operation"] == "search_all_lecture_ids"
    assert step_log["rows_out"] == 5
    assert step_log["populates"] == ["lecture_ids"]
    assert summary_log["request_id"] == "req-test-123"
    assert summary_log["sources_used"] == ["elasticsearch"]
    assert summary_log["field_provenance"] == {"lecture_selection": "elasticsearch"}


def test_gateway_logs_and_propagates_request_id(caplog) -> None:
    gw = _load_gateway_app()
    captured_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            json={"items": [], "limit": 100, "offset": 0, "total": 0},
            headers={"X-Data-Sources": "neo4j"},
        )

    with TestClient(gw.app) as client:
        gw.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        token = client.post(
            "/api/v1/auth/token",
            json={"username": "api-user", "password": "api-password"},
        ).json()["access_token"]
        with caplog.at_level(logging.INFO, logger="gateway.flow"):
            resp = client.get(
                "/api/v1/reports/groups",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Request-ID": "req-flow-42",
                },
            )
        assert resp.status_code == 200
        assert resp.headers.get("X-Request-ID") == "req-flow-42"
        assert captured_headers.get("x-request-id") == "req-flow-42"
        assert any(
            getattr(rec, "event", None) == "gateway.proxy.forward"
            for rec in caplog.records
        )
        assert any(
            getattr(rec, "event", None) == "gateway.request.completed"
            for rec in caplog.records
        )
