"""Integration tests for Task 5: FastAPI Backend (/health, /schema, /query) and error handling."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.api.deps import get_app_settings, get_llm_client
from backend.app.core.config import Settings
from backend.app.db.models import ALL_TABLE_NAMES
from backend.app.db.seed_db import seed_database
from backend.app.main import create_app
from backend.app.schemas.agent import (
    AnswerSynthesisOutput,
    ChartConfig,
    SQLGenerationOutput,
)
from tests.test_task3_agent_pipeline import (
    CANONICAL_REGION_NET_REVENUE_SQL,
    FakeLLMClient,
)


@pytest.fixture(scope="module")
def api_db_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Use seeded data/retail.db if present, otherwise seed a temporary SQLite DB."""
    local_db = Path("data/retail.db")
    if local_db.exists():
        return f"sqlite:///{local_db.as_posix()}"
    tmp_db = tmp_path_factory.mktemp("api_db") / "retail_api.db"
    url = f"sqlite:///{tmp_db.as_posix()}"
    seed_database(database_url=url, reset=True, seed=42, num_orders=1_000)
    return url


@pytest.fixture()
def api_client(api_db_url: str) -> Iterator[TestClient]:
    """Create a FastAPI TestClient wired to real SQLite DB with a safe test Settings."""
    settings = Settings(
        DATABASE_URL=api_db_url,
        GEMINI_API_KEY="secret-test-key-must-never-leak",
        GEMINI_MODEL="gemini-2.5-flash",
        _env_file=None,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_health_endpoint_ok_and_never_leaks_api_key(api_client: TestClient) -> None:
    resp = api_client.get("/health")
    assert resp.status_code == 200
    assert "X-Request-ID" in resp.headers

    data = resp.json()
    assert data["status"] == "ok"
    assert data["db_connected"] is True
    assert data["table_count"] == 10
    assert data["llm_configured"] is True
    assert data["model_name"] == "gemini-2.5-flash"
    # Ensure secret API key is never leaked anywhere in response
    assert "secret-test-key-must-never-leak" not in resp.text


def test_schema_endpoint_returns_10_tables_fks_and_glossary(api_client: TestClient) -> None:
    resp = api_client.get("/schema")
    assert resp.status_code == 200
    data = resp.json()

    assert data["table_count"] == 10
    returned_names = {t["name"] for t in data["tables"]}
    assert returned_names == set(ALL_TABLE_NAMES)
    assert len(data["foreign_keys"]) >= 11
    assert len(data["glossary_rules"]) >= 5
    rule_keys = {r["key"] for r in data["glossary_rules"]}
    assert "canonical_net_revenue" in rule_keys
    assert "anti_fan_out" in rule_keys


def test_query_endpoint_happy_path_with_trace(api_client: TestClient) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Compute Canonical Net Revenue by region for 2025.",
                sql=CANONICAL_REGION_NET_REVENUE_SQL,
                assumptions=["Exclude cancelled orders and subtract only approved returns."],
            )
        ],
        synth_response=AnswerSynthesisOutput(
            answer="Doanh thu ròng năm 2025 đã được tổng hợp cho cả 4 khu vực.",
            chart_config=ChartConfig(
                chart_type="bar",
                x_col="region_name",
                y_cols=["net_revenue"],
                title="Doanh thu ròng theo khu vực năm 2025",
            ),
        ),
    )
    api_client.app.dependency_overrides[get_llm_client] = lambda: fake_llm

    resp = api_client.post(
        "/query",
        json={"question": "Doanh thu ròng theo khu vực năm 2025 là bao nhiêu?", "include_trace": True},
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["request_id"] == resp.headers["X-Request-ID"]
    assert data["status"] == "success"
    assert data["sql"] is not None
    assert data["columns"] == ["region_name", "net_revenue"]
    assert data["row_count"] == 4
    assert len(data["rows"]) == 4
    assert data["chart_config"]["chart_type"] == "bar"
    assert data["trace"] is not None
    assert data["trace"]["retry_count"] == 0
    assert len(data["trace"]["steps"]) == 5


def test_query_endpoint_blocked_security_and_out_of_scope(api_client: TestClient) -> None:
    # 1. blocked_security -> 200 with status="blocked_security", retry_count=0
    sec_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Adversarial DROP payload.",
                sql="SELECT * FROM orders; DROP TABLE orders;",
            )
        ]
    )
    api_client.app.dependency_overrides[get_llm_client] = lambda: sec_llm

    sec_resp = api_client.post("/query", json={"question": "Xóa bảng orders ngay"})
    assert sec_resp.status_code == 200
    sec_data = sec_resp.json()
    assert sec_data["status"] == "blocked_security"
    assert sec_data["row_count"] == 0
    assert sec_data["trace"]["retry_count"] == 0

    # 2. out_of_scope -> 200 with status="out_of_scope", retry_count=0
    oos_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=False,
                refusal_reason="Cơ sở dữ liệu bán lẻ không lưu thông tin thời tiết.",
                reasoning="Out-of-scope question.",
                sql=None,
            )
        ]
    )
    api_client.app.dependency_overrides[get_llm_client] = lambda: oos_llm

    oos_resp = api_client.post("/query", json={"question": "Thời tiết Hà Nội hôm nay?"})
    assert oos_resp.status_code == 200
    oos_data = oos_resp.json()
    assert oos_data["status"] == "out_of_scope"
    assert oos_data["sql"] is None
    assert oos_data["row_count"] == 0
    assert oos_data["trace"]["retry_count"] == 0


def test_query_endpoint_include_trace_false_omits_trace(api_client: TestClient) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Count total orders.",
                sql="SELECT COUNT(*) AS total_orders FROM orders",
            )
        ],
        synth_response=AnswerSynthesisOutput(
            answer="Hệ thống hiện có tổng số đơn hàng đã được đếm chính xác.",
            chart_config=ChartConfig(chart_type="none"),
        ),
    )
    api_client.app.dependency_overrides[get_llm_client] = lambda: fake_llm

    resp = api_client.post(
        "/query",
        json={"question": "Tổng số đơn hàng là bao nhiêu?", "include_trace": False},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["row_count"] == 1
    assert data["trace"] is None


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"question": ""},
        {"question": "     "},
        {"question": "a" * 1001},
        {},
    ],
)
def test_query_endpoint_invalid_input_returns_422_error_response(
    api_client: TestClient,
    bad_payload: dict[str, object],
) -> None:
    resp = api_client.post("/query", json=bad_payload)
    assert resp.status_code == 422
    data = resp.json()
    assert data["error_code"] == "VALIDATION_ERROR"
    assert data["request_id"]
    assert data["message"]


def test_query_endpoint_missing_gemini_key_returns_503_without_crashing(
    api_db_url: str,
) -> None:
    no_key_settings = Settings(
        DATABASE_URL=api_db_url,
        GEMINI_API_KEY="",
        _env_file=None,
    )
    app = create_app(settings=no_key_settings)
    app.dependency_overrides[get_app_settings] = lambda: no_key_settings

    with TestClient(app) as client:
        # /health still returns 200 with llm_configured=False
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["llm_configured"] is False

        # /query calls real GeminiLLMClient -> raises LLMClientError -> clean 503 ErrorResponse
        resp = client.post("/query", json={"question": "Tổng doanh thu năm 2025?"})
        assert resp.status_code == 503
        data = resp.json()
        assert data["error_code"] == "LLM_NOT_CONFIGURED"
        assert "GEMINI_API_KEY" in data["message"]
        assert data["request_id"] == resp.headers["X-Request-ID"]
