"""Unit and architecture-boundary tests for Task 6: Streamlit Frontend API client & Plotly charts."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import plotly.graph_objects as go
import pytest

from frontend.api_client import (
    DEFAULT_HEALTH_TIMEOUT,
    DEFAULT_QUERY_TIMEOUT,
    DEFAULT_SCHEMA_TIMEOUT,
    BackendAPIError,
    RetailAPIClient,
)
from frontend.charts import build_plotly_chart


# ---------------------------------------------------------------------------
# 1. API Client Tests (httpx.MockTransport — 100% offline)
# ---------------------------------------------------------------------------


def test_api_client_success_endpoints_via_mock_transport() -> None:
    captured_requests: list[tuple[str, str, dict | None]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured_requests.append((request.method, request.url.path, body))

        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "db_connected": True,
                    "table_count": 10,
                    "llm_configured": True,
                    "model_name": "gemini-2.5-flash",
                },
            )
        if request.url.path == "/schema":
            return httpx.Response(
                200,
                json={"table_count": 10, "tables": [], "foreign_keys": [], "glossary_rules": []},
            )
        if request.url.path == "/query":
            return httpx.Response(
                200,
                json={
                    "request_id": "req-123",
                    "question": body["question"],
                    "status": "success",
                    "answer": "OK",
                    "sql": "SELECT 1",
                    "columns": ["c"],
                    "rows": [{"c": 1}],
                    "row_count": 1,
                    "chart_config": {"chart_type": "none", "x_col": None, "y_cols": [], "title": None},
                    "trace": {"total_duration_ms": 12.5, "retry_count": 0, "steps": []},
                },
            )
        return httpx.Response(404, json={"detail": "Not found"})

    client = RetailAPIClient(
        base_url="http://mock-backend:8000",
        transport=httpx.MockTransport(_handler),
    )

    health = client.get_health()
    assert health["status"] == "ok"
    assert health["table_count"] == 10

    schema = client.get_schema()
    assert schema["table_count"] == 10

    query_resp = client.run_query("Doanh thu năm 2025?", include_trace=True)
    assert query_resp["request_id"] == "req-123"
    assert query_resp["status"] == "success"
    assert captured_requests[-1] == (
        "POST",
        "/query",
        {"question": "Doanh thu năm 2025?", "include_trace": True},
    )


@pytest.mark.parametrize(
    "status_code,error_code,message",
    [
        (422, "VALIDATION_ERROR", "body.question: Question must not be empty"),
        (503, "LLM_NOT_CONFIGURED", "GEMINI_API_KEY is missing"),
        (500, "INTERNAL_SERVER_ERROR", "An internal server error occurred."),
    ],
)
def test_api_client_handles_http_errors_cleanly(
    status_code: int,
    error_code: str,
    message: str,
) -> None:
    def _error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            headers={"X-Request-ID": "err-req-999"},
            json={
                "request_id": "err-req-999",
                "error_code": error_code,
                "message": message,
            },
        )

    client = RetailAPIClient(
        base_url="http://mock-backend:8000",
        transport=httpx.MockTransport(_error_handler),
    )

    with pytest.raises(BackendAPIError) as exc_info:
        client.run_query("test")

    err = exc_info.value
    assert err.status_code == status_code
    assert err.error_code == error_code
    assert err.request_id == "err-req-999"
    assert message in str(err)
    assert "err-req-999" in str(err)


def test_api_client_handles_connection_and_timeout_errors() -> None:
    def _connect_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    client_conn = RetailAPIClient(
        base_url="http://localhost:8000",
        transport=httpx.MockTransport(_connect_fail),
    )
    with pytest.raises(BackendAPIError) as exc_conn:
        client_conn.get_health()
    assert exc_conn.value.error_code == "CONNECTION_ERROR"

    def _timeout_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=request)

    client_to = RetailAPIClient(
        base_url="http://localhost:8000",
        timeout=5.0,
        transport=httpx.MockTransport(_timeout_fail),
    )
    with pytest.raises(BackendAPIError) as exc_to:
        client_to.run_query("slow query")
    assert exc_to.value.error_code == "TIMEOUT"


def test_api_client_per_endpoint_timeout_defaults() -> None:
    client = RetailAPIClient(base_url="http://localhost:8000")
    assert DEFAULT_HEALTH_TIMEOUT == 10.0
    assert DEFAULT_SCHEMA_TIMEOUT == 10.0
    assert DEFAULT_QUERY_TIMEOUT >= 120.0
    assert client._health_timeout == 10.0
    assert client._schema_timeout == 10.0
    assert client._query_timeout == 120.0


# ---------------------------------------------------------------------------
# 2. Plotly Chart Builder Tests
# ---------------------------------------------------------------------------


def test_build_plotly_chart_bar_line_pie_and_multi_series() -> None:
    rows = [
        {"region_name": "Miền Nam", "net_revenue": 30_000.0, "rev_2024": 25_000.0},
        {"region_name": "Miền Bắc", "net_revenue": 25_000.0, "rev_2024": 22_000.0},
        {"region_name": "Miền Trung", "net_revenue": 18_000.0, "rev_2024": 15_000.0},
    ]
    cols = ["region_name", "net_revenue", "rev_2024"]

    fig_bar = build_plotly_chart(
        rows,
        cols,
        {"chart_type": "bar", "x_col": "region_name", "y_cols": ["net_revenue"], "title": "Bar"},
    )
    assert isinstance(fig_bar, go.Figure)
    assert fig_bar.data[0].type == "bar"

    fig_multi_bar = build_plotly_chart(
        rows,
        cols,
        {"chart_type": "bar", "x_col": "region_name", "y_cols": ["net_revenue", "rev_2024"], "title": "Multi"},
    )
    assert isinstance(fig_multi_bar, go.Figure)
    assert len(fig_multi_bar.data) == 2

    fig_line = build_plotly_chart(
        rows,
        cols,
        {"chart_type": "line", "x_col": "region_name", "y_cols": ["net_revenue"], "title": "Line"},
    )
    assert isinstance(fig_line, go.Figure)
    assert fig_line.data[0].type == "scatter"

    fig_pie = build_plotly_chart(
        rows,
        cols,
        {"chart_type": "pie", "x_col": "region_name", "y_cols": ["net_revenue"], "title": "Pie"},
    )
    assert isinstance(fig_pie, go.Figure)
    assert fig_pie.data[0].type == "pie"


@pytest.mark.parametrize(
    "rows,cols,cfg",
    [
        # Empty rows
        ([], ["region_name", "net_revenue"], {"chart_type": "bar", "x_col": "region_name", "y_cols": ["net_revenue"]}),
        # None / table chart types
        ([{"a": "x", "b": 1}], ["a", "b"], {"chart_type": "none", "x_col": "a", "y_cols": ["b"]}),
        ([{"a": "x", "b": 1}], ["a", "b"], {"chart_type": "table", "x_col": "a", "y_cols": ["b"]}),
        ([{"a": "x", "b": 1}], ["a", "b"], None),
        # Non-existent x_col or y_cols
        ([{"a": "x", "b": 1}], ["a", "b"], {"chart_type": "bar", "x_col": "missing_x", "y_cols": ["b"]}),
        ([{"a": "x", "b": 1}], ["a", "b"], {"chart_type": "bar", "x_col": "a", "y_cols": ["missing_y"]}),
        # Non-numeric y_col
        ([{"a": "x", "b": "not_a_number"}], ["a", "b"], {"chart_type": "bar", "x_col": "a", "y_cols": ["b"]}),
    ],
)
def test_build_plotly_chart_returns_none_safely_on_edge_cases(
    rows: list[dict],
    cols: list[str],
    cfg: dict | None,
) -> None:
    assert build_plotly_chart(rows, cols, cfg) is None


# ---------------------------------------------------------------------------
# 3. Static Architecture Boundary Test (Zero backend / DB imports in frontend/)
# ---------------------------------------------------------------------------


def test_frontend_has_strict_be_fe_boundary_no_backend_or_db_imports() -> None:
    frontend_dir = Path("frontend")
    py_files = sorted(frontend_dir.rglob("*.py"))
    assert len(py_files) >= 3

    forbidden_roots = {"backend", "sqlalchemy", "sqlite3"}
    violations: list[str] = []

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    if root in forbidden_roots:
                        violations.append(f"{py_file}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                if root in forbidden_roots:
                    violations.append(f"{py_file}: from {node.module} import ...")

    assert violations == [], f"Forbidden BE/DB imports found in frontend/: {violations}"
