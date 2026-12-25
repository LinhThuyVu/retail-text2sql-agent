"""HTTP client for Streamlit Frontend to communicate strictly with FastAPI Backend."""

from __future__ import annotations

import os
from typing import Any

import httpx

DEFAULT_BACKEND_URL = "http://localhost:8000"
DEFAULT_HEALTH_TIMEOUT = 10.0
DEFAULT_SCHEMA_TIMEOUT = 10.0
DEFAULT_QUERY_TIMEOUT = 120.0


def resolve_backend_url(base_url: str | None = None) -> str:
    """Resolve FastAPI backend base URL from explicit arg or BACKEND_URL env var."""
    url = (base_url or os.getenv("BACKEND_URL") or DEFAULT_BACKEND_URL).strip()
    return url.rstrip("/")


class BackendAPIError(RuntimeError):
    """User-friendly structured error raised when backend API calls fail."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.request_id = request_id
        super().__init__(self.format_display_message())

    def format_display_message(self) -> str:
        parts: list[str] = []
        if self.status_code is not None:
            parts.append(f"HTTP {self.status_code}")
        if self.error_code:
            parts.append(self.error_code)
        prefix = f"[{' | '.join(parts)}] " if parts else ""
        suffix = f" (request_id: {self.request_id})" if self.request_id else ""
        return f"{prefix}{self.message}{suffix}"


class RetailAPIClient:
    """Thin httpx client for /health, /schema, and /query endpoints with per-endpoint timeouts."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
        schema_timeout: float = DEFAULT_SCHEMA_TIMEOUT,
        query_timeout: float = DEFAULT_QUERY_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = resolve_backend_url(base_url)
        self._health_timeout = timeout if timeout is not None else health_timeout
        self._schema_timeout = timeout if timeout is not None else schema_timeout
        self._query_timeout = timeout if timeout is not None else query_timeout
        self._transport = transport

    def _build_client(self, timeout: float) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=self._transport,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: float,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            with self._build_client(timeout) as client:
                response = client.request(method, path, json=json_body)
        except httpx.TimeoutException as exc:
            raise BackendAPIError(
                f"Yêu cầu tới Backend ({self.base_url}{path}) bị quá thời gian chờ ({timeout:.0f}s). "
                "Mô hình LLM có thể đang phản hồi chậm — vui lòng thử lại hoặc kiểm tra log uvicorn.",
                error_code="TIMEOUT",
            ) from exc
        except httpx.ConnectError as exc:
            raise BackendAPIError(
                f"Không thể kết nối tới FastAPI Backend tại {self.base_url} (Backend chưa bật hoặc sai cổng). "
                "Hãy chạy `uvicorn backend.app.main:app --host 0.0.0.0 --port 8000`.",
                error_code="CONNECTION_ERROR",
            ) from exc
        except httpx.HTTPError as exc:
            raise BackendAPIError(
                f"Lỗi giao tiếp HTTP tới Backend ({self.base_url}{path}): {exc}",
                error_code="HTTP_ERROR",
            ) from exc

        if response.status_code >= 400:
            self._raise_for_error_response(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise BackendAPIError(
                "Backend trả về phản hồi không phải JSON hợp lệ.",
                status_code=response.status_code,
                error_code="INVALID_JSON",
                request_id=response.headers.get("X-Request-ID"),
            ) from exc

        if not isinstance(data, dict):
            raise BackendAPIError(
                "Định dạng phản hồi JSON từ Backend không đúng kỳ vọng.",
                status_code=response.status_code,
                error_code="INVALID_PAYLOAD",
                request_id=response.headers.get("X-Request-ID"),
            )
        return data

    @staticmethod
    def _raise_for_error_response(response: httpx.Response) -> None:
        req_id = response.headers.get("X-Request-ID")
        error_code: str | None = None
        message = f"Backend trả về lỗi HTTP {response.status_code}."

        try:
            payload = response.json()
            if isinstance(payload, dict):
                error_code = payload.get("error_code")
                req_id = payload.get("request_id") or req_id
                if payload.get("message"):
                    message = str(payload["message"])
                elif payload.get("detail"):
                    message = str(payload["detail"])
        except ValueError:
            if response.text.strip():
                message = response.text.strip()[:300]

        if response.status_code == 503:
            if error_code == "LLM_NOT_CONFIGURED" or "API_KEY" in message:
                message = f"Chưa cấu hình API Key LLM hợp lệ trong file `.env`: {message}"
            else:
                message = f"Dịch vụ LLM hoặc Backend tạm thời không sẵn sàng (503): {message}"

        raise BackendAPIError(
            message,
            status_code=response.status_code,
            error_code=error_code,
            request_id=req_id,
        )

    def get_health(self) -> dict[str, Any]:
        """Call GET /health to check database and LLM readiness (short 10s timeout)."""
        return self._request("GET", "/health", timeout=self._health_timeout)

    def get_schema(self) -> dict[str, Any]:
        """Call GET /schema to fetch dynamic 10-table metadata and Business Glossary (short 10s timeout)."""
        return self._request("GET", "/schema", timeout=self._schema_timeout)

    def run_query(
        self,
        question: str,
        *,
        include_trace: bool = True,
    ) -> dict[str, Any]:
        """Call POST /query to execute a natural language retail analytics query (120s timeout)."""
        return self._request(
            "POST",
            "/query",
            timeout=self._query_timeout,
            json_body={"question": question, "include_trace": include_trace},
        )


def get_health(
    base_url: str | None = None,
    timeout: float = DEFAULT_HEALTH_TIMEOUT,
) -> dict[str, Any]:
    """Convenience helper calling GET /health."""
    return RetailAPIClient(base_url=base_url, health_timeout=timeout).get_health()


def get_schema(
    base_url: str | None = None,
    timeout: float = DEFAULT_SCHEMA_TIMEOUT,
) -> dict[str, Any]:
    """Convenience helper calling GET /schema."""
    return RetailAPIClient(base_url=base_url, schema_timeout=timeout).get_schema()


def run_query(
    question: str,
    *,
    include_trace: bool = True,
    base_url: str | None = None,
    timeout: float = DEFAULT_QUERY_TIMEOUT,
) -> dict[str, Any]:
    """Convenience helper calling POST /query."""
    return RetailAPIClient(base_url=base_url, query_timeout=timeout).run_query(
        question,
        include_trace=include_trace,
    )
