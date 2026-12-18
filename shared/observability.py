from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request

_request_id_ctx: ContextVar[str | None] = ContextVar("shared_request_id", default=None)

flow_logger = logging.getLogger("data_flow")

_STANDARD_LOG_RECORD_FIELDS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


def set_current_request_id(request_id: str | None) -> Any:
    return _request_id_ctx.set(request_id)


def reset_current_request_id(token: Any) -> None:
    _request_id_ctx.reset(token)


def get_current_request_id() -> str | None:
    return _request_id_ctx.get()


class JsonLogFormatter(logging.Formatter):
    def __init__(self, service_name: str) -> None:
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if request_id := get_current_request_id():
            payload["request_id"] = request_id

        for key, value in record.__dict__.items():
            if key not in _STANDARD_LOG_RECORD_FIELDS and not key.startswith("_"):
                payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


class PrettyLogFormatter(logging.Formatter):
    def __init__(self, service_name: str) -> None:
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).strftime("%d-%m-%Y %H:%M:%S")
        req_id = get_current_request_id()
        req_part = f" | req={req_id}" if req_id else ""
        event = getattr(record, "event", None)

        if event == "data_flow.step":
            source = getattr(record, "source", "?")
            op = getattr(record, "operation", "?")
            rows_out = getattr(record, "rows_out", None)
            dur = getattr(record, "duration_ms", None)
            rows_part = f" -> {rows_out} rows" if rows_out is not None else ""
            dur_part = f" ({dur} ms)" if dur is not None else ""
            msg = f"[{source}] {op}{rows_part}{dur_part}"
        elif event == "data_flow.summary":
            ep = getattr(record, "endpoint", "?")
            sources = ",".join(getattr(record, "sources_used", []) or [])
            rows_out = getattr(record, "rows_out", None)
            dur = getattr(record, "total_duration_ms", None)
            rows_part = f" | rows={rows_out}" if rows_out is not None else ""
            dur_part = f" ({dur} ms)" if dur is not None else ""
            msg = f"DONE {ep} | sources={sources}{rows_part}{dur_part}"
        else:
            msg = record.getMessage()

        line = f"{ts} | {record.levelname:<5} | {self.service_name}{req_part} | {msg}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def configure_json_logging(service_name: str) -> None:
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    log_format = os.getenv("LOG_FORMAT", "pretty").lower()
    root = logging.getLogger()
    formatter: logging.Formatter = (
        JsonLogFormatter(service_name)
        if log_format == "json"
        else PrettyLogFormatter(service_name)
    )
    if not root.handlers:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)
    else:
        for existing_handler in root.handlers:
            existing_handler.setFormatter(formatter)
    root.setLevel(level)


class FlowStep:
    """Mutable metadata container for a single data-flow step."""

    def __init__(
        self,
        *,
        step_no: int,
        source: str,
        operation: str,
        populates: list[str],
        rows_in: int | None,
        fallback_from: str | None,
        details: dict[str, Any],
    ) -> None:
        self.step_no = step_no
        self.source = source
        self.operation = operation
        self.populates = populates
        self.rows_in = rows_in
        self.rows_out: int | None = None
        self.fallback_from = fallback_from
        self.status = "ok"
        self.details = dict(details)

    def set(
        self,
        *,
        rows_in: int | None = None,
        rows_out: int | None = None,
        status: str | None = None,
        populates: list[str] | None = None,
        fallback_from: str | None = None,
        **extra: Any,
    ) -> None:
        if rows_in is not None:
            self.rows_in = rows_in
        if rows_out is not None:
            self.rows_out = rows_out
        if status is not None:
            self.status = status
        if populates is not None:
            self.populates = populates
        if fallback_from is not None:
            self.fallback_from = fallback_from
        self.details.update(extra)


class FlowTracker:
    """Records per-step structured JSON data-flow logs."""

    def __init__(self, endpoint: str, service_name: str) -> None:
        self.endpoint = endpoint
        self.service_name = service_name
        self._step_counter = 0

    @contextmanager
    def step(
        self,
        *,
        source: str,
        operation: str,
        populates: list[str] | None = None,
        rows_in: int | None = None,
        fallback_from: str | None = None,
        **details: Any,
    ) -> Iterator[FlowStep]:
        self._step_counter += 1
        step_data = FlowStep(
            step_no=self._step_counter,
            source=source,
            operation=operation,
            populates=list(populates or []),
            rows_in=rows_in,
            fallback_from=fallback_from,
            details=details,
        )
        started = time.perf_counter()
        try:
            yield step_data
        except Exception as exc:
            step_data.status = "error"
            step_data.details["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            log_extra: dict[str, Any] = {
                "event": "data_flow.step",
                "endpoint": self.endpoint,
                "step": step_data.step_no,
                "source": step_data.source,
                "operation": step_data.operation,
                "status": step_data.status,
                "duration_ms": duration_ms,
            }
            if step_data.populates:
                log_extra["populates"] = step_data.populates
            if step_data.rows_in is not None:
                log_extra["rows_in"] = step_data.rows_in
            if step_data.rows_out is not None:
                log_extra["rows_out"] = step_data.rows_out
            if step_data.fallback_from:
                log_extra["fallback_from"] = step_data.fallback_from
            if step_data.details:
                log_extra["details"] = step_data.details

            log_level = (
                logging.WARNING
                if step_data.status in {"error", "fallback"}
                else logging.INFO
            )
            flow_logger.log(
                log_level,
                "[%s] step %d %s.%s (%s) -> %s",
                self.endpoint,
                step_data.step_no,
                step_data.source,
                step_data.operation,
                f"{duration_ms}ms",
                step_data.status,
                extra=log_extra,
            )

    def finish(
        self,
        *,
        sources_used: list[str],
        fallbacks: list[str] | None = None,
        rows_out: int | None = None,
        field_provenance: dict[str, str] | None = None,
    ) -> None:
        unique_sources = list(dict.fromkeys(sources_used))
        fb = list(fallbacks or [])
        extra: dict[str, Any] = {
            "event": "data_flow.summary",
            "endpoint": self.endpoint,
            "steps_total": self._step_counter,
            "sources_used": unique_sources,
        }
        if fb:
            extra["fallbacks"] = fb
        if rows_out is not None:
            extra["rows_out"] = rows_out
        if field_provenance:
            extra["field_provenance"] = field_provenance

        flow_logger.info(
            "[%s] flow complete: sources=%s steps=%d",
            self.endpoint,
            ",".join(unique_sources) or "none",
            self._step_counter,
            extra=extra,
        )


def install_observability(app: FastAPI, service_name: str) -> None:
    """Configure structured JSON logging and HTTP completion logs."""
    configure_json_logging(service_name)

    @app.middleware("http")
    async def observability_middleware(request: Request, call_next: Any) -> Any:
        started = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        if request.url.path != "/health":
            flow_logger.info(
                "%s %s -> %d (%.2fms)",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
                extra={
                    "event": "http.request.completed",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                    "data_sources": response.headers.get("X-Data-Sources"),
                    "fallback": response.headers.get("X-Fallback"),
                    "cache": response.headers.get("X-Cache"),
                },
            )
        return response
