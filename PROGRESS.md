# PROGRESS.md — Nhật ký tiến độ `retail-text2sql-agent`

## 1. Trạng thái tổng quan

- **Task hiện tại:** `Task 7 — Docker + docker-compose.yml + README.md + docs/WALKTHROUGH.md` *(đang chờ review & xác nhận trước khi đánh dấu `[x]` và chốt hoàn thành dự án)*
- **Số task đã hoàn thành:** `7 / 8`
- **Cập nhật lần cuối:** `2026-12-24`

| Task | Tên Task | Trạng thái | Ghi chú |
| :--- | :--- | :--- | :--- |
| Task 0 | Kiến trúc & Scaffold | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 1 | Database 10 bảng + `seed_db.py` + Tests | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 2 | Introspection + Glossary + `sqlglot` AST Guardrail | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 3 | Lõi Text-to-SQL Agent + Self-Correction + Trace | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 4 | Evaluation Pipeline (50+ câu hỏi 4 mức) | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 5 | FastAPI Backend (`/query`, `/schema`, `/health`) | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 6 | Streamlit BI Frontend + Plotly + Debug Trace | `Completed` | Đã duyệt & đánh dấu `[x]` trong `TASKS.md` |
| Task 7 | Docker + `docker-compose.yml` + `README.md` + `WALKTHROUGH.md` | `In Review` | Đã hoàn tất Docker packaging, `docs/WALKTHROUGH.md`, `README.md` chuẩn Portfolio và 86/86 tests pass; chờ user duyệt để chốt dự án |

---

## 2. Các quyết định kiến trúc đã chốt (Locked Architecture Decisions)

1. **Quy trình SPEC-first:** `SPEC.md` là nguồn sự thật duy nhất (Source of Truth). Không tự ý thêm thư viện hoặc mở rộng ngoài phạm vi `SPEC.md`.
2. **Database 10 bảng chuẩn 3NF trên SQLite:** `regions`, `stores`, `customers`, `categories`, `products`, `promotions`, `orders`, `order_items`, `payments`, `returns` với `PRAGMA foreign_keys = ON`, seed ~10.000 đơn hàng trải dài 2 năm (2024–2025) bằng `random.seed(42)` cùng 6 bẫy nghiệp vụ bắt buộc.
3. **Không dùng framework agent nặng:** Tự triển khai tường minh pipeline trên `google-genai` + `pydantic` v2 + `sqlglot` để tối đa độ kiểm soát, minh bạch trace và dễ đánh giá.
4. **AST Guardrail phân tầng lỗi:** Phân biệt rõ `SECURITY_VIOLATION` (chặn cứng ngay lập tức, không retry) và `SCHEMA_OR_SYNTAX_ERROR` (đưa vào vòng Self-Correction tối đa 3 vòng). Luôn tự động ép `LIMIT` và chạy SQLite ở chế độ read-only.
5. **Tách biệt cứng Backend – Frontend:** Streamlit (`frontend/`) chỉ gọi FastAPI (`backend/app/api/`) qua `httpx`, cấm tuyệt đối truy cập trực tiếp SQLite hay import ORM/agent.
6. **Non-Goals cố định:** Không React/Next.js, không Login/Auth/RBAC, không PostgreSQL/MySQL, không Kubernetes/CI-CD phức tạp.

---

## 3. Nhật ký thực hiện

### 2026-12-24 — Task 7 (Docker Packaging + `docs/WALKTHROUGH.md` + `README.md` Portfolio)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 6 trong `TASKS.md`.
  - Tạo `.dockerignore`, `Dockerfile.backend` (tự seed `data/retail.db` nếu chưa tồn tại rồi khởi chạy `uvicorn`), `Dockerfile.frontend` (tách ảnh độc lập chỉ copy `frontend/`, chạy Streamlit port `8501`) và `docker-compose.yml` (kết nối 2 services với `healthcheck` tại `/health`, volume `./data:/app/data`, `BACKEND_URL=http://backend:8000` và `condition: service_healthy`).
  - Viết `docs/WALKTHROUGH.md` giải phẫu chi tiết luồng dữ liệu & 3 ca chạy thực tế (Happy Path + bẫy nghiệp vụ, Self-Correction Loop, Security Guardrail Fail-Fast vs Out-of-Scope) bám sát tên file/hàm thực tế kèm 3 bài tập tự code lại.
  - Hoàn thiện `README.md` chuẩn Portfolio AI Engineer (sơ đồ Mermaid, tóm tắt 10 bảng + 6 bẫy nghiệp vụ, Defense-in-Depth 2 lớp, Evaluation & Benchmark minh bạch mock vs live, Key Engineering Trade-offs, hướng dẫn Local Windows PowerShell & Docker Compose).
  - Tạo `tests/test_task7_packaging.py` (6 smoke tests kiểm tra Dockerfiles, compose, README, WALKTHROUGH) và chạy toàn bộ `pytest -v` đạt **86/86 passed**.
- **Bước tiếp theo:** Chờ người dùng review và xác nhận trước khi đánh dấu `[x]` cho Task 7 và chốt hoàn thành dự án.

### 2026-12-24 — Task 6 (Streamlit BI Frontend + Plotly Charts + Debug Trace Panel)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 5 trong `TASKS.md`.
  - Tạo `frontend/api_client.py` dùng `httpx` gọi `BACKEND_URL` (`/health`, `/schema`, `/query`), chuẩn hóa lỗi mạng/timeout/HTTP `422`/`503`/`500` thành `BackendAPIError` kèm `request_id`.
  - Tạo `frontend/charts.py` dựng biểu đồ Plotly (`bar`, `line`, `pie`, đa chuỗi) và fallback trả `None` an toàn khi `table`/`none`, dữ liệu rỗng hoặc cột không khớp.
  - Tạo `frontend/app.py` với Sidebar (Backend Health, Schema & Glossary Explorer có cache, 3 nhóm câu hỏi mẫu) và Main View (lịch sử phiên, badge trạng thái màu, câu trả lời, biểu đồ Plotly, `st.dataframe` + nút Download CSV, expander `Generated SQL` và panel `Execution Trace & Observability` làm nổi bật các bước lỗi/retry).
  - Tạo `tests/test_task6_frontend.py` (14 unit tests dùng `httpx.MockTransport` + test Plotly + AST static test xác nhận `frontend/` không import `backend.*`, `sqlalchemy`, `sqlite3`); chạy toàn bộ `pytest` đạt **80/80 passed**.
- **Bước tiếp theo:** Chờ người dùng review và xác nhận hoàn thành Task 6 trước khi đánh dấu `[x]` và chuyển sang Task 7.

### 2026-12-24 — Task 5 (FastAPI Backend: `/health`, `/schema`, `/query` + Integration Tests)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 4 trong `TASKS.md`.
  - Tạo `backend/app/core/logging.py` thiết lập structured logging đọc `LOG_LEVEL` và gắn `request_id` qua `ContextVar`.
  - Tạo `backend/app/schemas/api.py` định nghĩa `QueryRequest`, `QueryResponse`, `HealthResponse`, `GlossaryRuleSummary`, `SchemaResponse`, `ErrorResponse`.
  - Tạo `backend/app/api/deps.py`, `backend/app/api/routes.py` và `backend/app/main.py` với FastAPI `lifespan`, `CORSMiddleware`, middleware `X-Request-ID`, exception handlers chuẩn (`422` validation, `503` thiếu `GEMINI_API_KEY`, `500` không lộ stacktrace) và 3 endpoints `GET /health`, `GET /schema`, `POST /query`.
  - Tạo `tests/test_task5_api.py` (10 integration tests dùng `TestClient` + `dependency_overrides`), chạy toàn bộ `pytest` đạt **66/66 passed**.
- **Bước tiếp theo:** Chờ người dùng review và xác nhận hoàn thành Task 5 trước khi đánh dấu `[x]` và chuyển sang Task 6.

### 2026-12-24 — Task 4 (Evaluation Pipeline: 52 câu hỏi 4 mức + Metrics + Benchmark Runner)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 3 trong `TASKS.md`.
  - Tạo `eval/dataset.json` với **52 câu hỏi** chia 4 mức (`easy`: 14, `medium`: 14, `hard`: 14, `adversarial`: 10 gồm 5 `blocked_security` + 5 `out_of_scope`); kiểm chứng 100% (42/42) `gold_sql` pass AST Guardrail và thực thi có dữ liệu trên `data/retail.db`.
  - Tạo `eval/metrics.py` so sánh Execution Accuracy theo giá trị kết quả (dung sai số thực `abs_tol=1e-2`, `rel_tol=1e-4`, không phụ thuộc alias cột, hỗ trợ `order_sensitive`), tính đầy đủ `execution_accuracy`, `adversarial_accuracy`, `valid_sql_rate`, `self_correction_recovery_rate`, `latency_ms` (`mean`/`p50`/`p95`), `token_usage` và phân loại `error_bucket`.
  - Tạo `eval/run_eval.py` hỗ trợ `--mode mock` (offline 0 tốn API) và `--mode live` (kèm `--limit`, `--difficulty`, `--delay`), tự động xuất `eval_results_<mode>.json` và `eval_report_<mode>.md` vào `eval/reports/`.
  - Tạo `tests/test_task4_eval.py`, chạy toàn bộ `pytest` đạt **56/56 passed** và chạy thử `python -m eval.run_eval --mode mock` xuất báo cáo thành công.
- **Bước tiếp theo:** Chờ người dùng review và xác nhận hoàn thành Task 4 trước khi đánh dấu `[x]` và chuyển sang Task 5.

### 2026-12-24 — Task 3 (Lõi Text-to-SQL Agent + Self-Correction Loop + Execution Trace)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 2 trong `TASKS.md`.
  - Tạo `backend/app/schemas/agent.py` định nghĩa đủ 7 Pydantic v2 models (`SQLGenerationOutput`, `ChartConfig`, `AnswerSynthesisOutput`, `TokenUsage`, `TraceStep`, `ExecutionTrace`, `AgentResponse`).
  - Tạo `backend/app/db/executor.py` (`ReadOnlySQLExecutor`) thực thi SQL tuyệt đối qua kết nối read-only (`mode=ro` + `PRAGMA query_only=ON`) với chuyển đổi JSON-safe.
  - Tạo `backend/app/agent/prompts.py` và `backend/app/agent/llm_client.py` (`BaseLLMClient` Protocol + `GeminiLLMClient` dùng `google-genai` Structured Output và trích xuất `usage_metadata`).
  - Tạo `backend/app/agent/pipeline.py` (`Text2SQLPipeline`) với đầy đủ các bước trace, fail-fast cho `SECURITY_VIOLATION` (`retry_count=0`), short-circuit cho `out_of_scope`, vòng Self-Correction tối đa `SQL_MAX_RETRIES`, và chuẩn hóa `ChartConfig` khớp cột thật.
  - Tạo `backend/app/agent/cli.py` cho phép chạy smoke-test trực tiếp qua terminal (`python -m backend.app.agent.cli "..."`).
  - Tạo `tests/test_task3_agent_pipeline.py` kiểm thử đủ 6 kịch bản bắt buộc + edge cases; chạy toàn bộ `pytest` đạt **50/50 passed**.
- **Bước tiếp theo:** Chờ người dùng review và xác nhận hoàn thành Task 3 trước khi đánh dấu `[x]` và chuyển sang Task 4.

### 2026-12-24 — Task 2 (Schema Introspection + Business Glossary + `sqlglot` AST Guardrail)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 1 trong `TASKS.md`.
  - Tạo `backend/app/db/introspection.py` đọc động toàn bộ bảng, cột, kiểu dữ liệu, PK/FK, số dòng và giá trị mẫu phân loại trực tiếp từ SQLite (`sqlite_master`, `PRAGMA table_info`, `PRAGMA foreign_key_list`), hỗ trợ format Markdown & DDL.
  - Tạo `backend/app/agent/schema_linker.py` xây dựng đồ thị khóa ngoại (FK graph) và dùng BFS tìm đường nối ngắn nhất kéo bảng bắc cầu (VD: `regions` ↔ `order_items` tự kéo `stores` & `orders`), kèm fallback toàn schema.
  - Tạo `backend/app/agent/glossary.py` tách bạch với schema động, chứa công thức Canonical Net Revenue, quy tắc chống Fan-out/Double Counting, xử lý `NULL` khuyến mãi/giảm giá, giá bán lịch sử `unit_price` vs `list_price`, và quy tắc `GROUP BY customer_id` cho khách hàng trùng tên; hỗ trợ lọc theo câu hỏi để tiết kiệm token.
  - Tạo `backend/app/agent/guardrail.py` dùng `sqlglot` (`dialect="sqlite"`) trả về model Pydantic `GuardrailResult` phân tầng `SECURITY_VIOLATION` / `SCHEMA_OR_SYNTAX_ERROR`, kiểm tra bảng/cột theo AST scope (hỗ trợ alias, CTE, subquery, `UNION`) và tự động chèn/giới hạn `LIMIT`.
  - Tạo `tests/test_task2_guardrail_schema.py` và chạy toàn bộ `pytest` đạt **40/40 passed** (6 test Task 1 + 34 test Task 2).
- **Bước tiếp theo:** Chờ người dùng review và xác nhận hoàn thành Task 2 trước khi đánh dấu `[x]` và chuyển sang Task 3.

### 2026-12-24 — Task 1 (Database 10 bảng + `seed_db.py` + Unit Tests)
- **Đã thực hiện:**
  - Cập nhật đánh dấu `[x]` cho Task 0 trong `TASKS.md`.
  - Tạo `backend/app/core/config.py` dùng `pydantic-settings` đọc biến môi trường từ `.env`.
  - Tạo `backend/app/db/session.py` khởi tạo SQLite engine với event listener bật `PRAGMA foreign_keys=ON` trên mọi kết nối và hỗ trợ chế độ read-only (`mode=ro` + `PRAGMA query_only=ON`).
  - Tạo `backend/app/db/models.py` định nghĩa đủ 10 bảng chuẩn 3NF khớp `SPEC.md` kèm PK, FK, Index và Check Constraints.
  - Tạo `backend/app/db/seed_db.py` chạy qua `python -m backend.app.db.seed_db --reset`, cố định `random.seed(42)`, bulk insert 10.000 đơn hàng trải dài 24 tháng (2024–2025) trong `1.38s` với đầy đủ 6 bẫy nghiệp vụ.
  - Tạo `tests/test_db_seed.py` và chạy `pytest` đạt **6/6 passed** (`PRAGMA foreign_key_check` sạch, FK enforcement, read-only lock, 6 bẫy nghiệp vụ, seasonality và tái lập 100%).
- **Bước tiếp theo:** Chờ người dùng review và xác nhận hoàn thành Task 1 trước khi đánh dấu `[x]` và chuyển sang Task 2.

### 2026-12-24 — Task 0 (Khởi tạo tài liệu kiến trúc & Scaffold)
- **Đã thực hiện:**
  - Kiểm tra thư mục workspace ban đầu (trống hoàn toàn).
  - Soạn thảo `SPEC.md`, `TASKS.md` (chưa đánh dấu `[x]` bất kỳ task nào), và `PROGRESS.md`.
  - Khởi tạo khung thư mục monorepo (`backend/app/{core,db,agent,api,schemas}`, `frontend`, `eval`, `tests`, `docs`, `data`) với các `__init__.py` rỗng.
  - Tạo các file cấu hình nền: `pyproject.toml`, `.env.example`, `.gitignore`, `README.md` bản nháp.
- **Chưa làm (cố ý giữ nguyên ranh giới Task 0):** Chưa viết `seed_db.py`, chưa viết logic LLM/Agent, chưa viết FastAPI endpoint, chưa viết UI Streamlit.
- **Bước tiếp theo:** Chờ người dùng review `SPEC.md` + `TASKS.md` và xác nhận hoàn thành Task 0 trước khi chuyển sang Task 1.
