# TASKS.md — Kế hoạch triển khai `retail-text2sql-agent`

> **Quy tắc vận hành:** Thực hiện tuần tự từng task theo đúng `SPEC.md`. Chỉ đánh dấu `[x]` sau khi đáp ứng toàn bộ tiêu chí nghiệm thu và được người dùng xác nhận.

---

## [x] Task 0: Kiến trúc & Scaffold

**Mục tiêu:** Khởi tạo bộ tài liệu nguồn sự thật duy nhất và khung thư mục monorepo chuẩn, chưa viết logic nghiệp vụ.

**Đầu việc:**
- Tạo `SPEC.md` chốt cứng bài toán, tech stack, schema 10 bảng 3NF + 6 bẫy nghiệp vụ, pipeline Text-to-SQL, chiến lược eval, cấu trúc thư mục và non-goals.
- Tạo `TASKS.md` (8 task tuần tự, chưa đánh dấu `[x]`).
- Tạo `PROGRESS.md` ghi nhận trạng thái khởi tạo và các quyết định kiến trúc.
- Tạo khung thư mục (`backend/app/{core,db,agent,api,schemas}`, `frontend`, `eval`, `tests`, `docs`, `data`) với các `__init__.py` rỗng.
- Tạo `pyproject.toml`, `.env.example`, `.gitignore`, `README.md` bản nháp.

**Tiêu chí nghiệm thu:**
- Toàn bộ cấu trúc thư mục và file cấu hình khớp 100% với `SPEC.md`.
- Không có bất kỳ file code business logic, mock endpoint, hay thư viện ngoài danh sách trong `SPEC.md`.
- Tạo `.venv`, cài `pip install -e ".[dev]"` trên Windows PowerShell thành công và import các package rỗng không lỗi.

---

## [x] Task 1: Database 10 bảng (SQLAlchemy models + `seed_db.py` + Unit Tests)

**Mục tiêu:** Xây dựng lược đồ SQLite 10 bảng chuẩn 3NF và bộ sinh dữ liệu bán lẻ thực tế, tái lập 100% với đầy đủ 6 bẫy nghiệp vụ.

**Đầu việc:**
- Cấu hình cơ bản `backend/app/core/config.py` (đọc `DATABASE_URL` và biến môi trường bằng `pydantic-settings`).
- Định nghĩa 10 bảng bằng SQLAlchemy 2.x trong `backend/app/db/models.py` (`regions`, `stores`, `customers`, `categories`, `products`, `promotions`, `orders`, `order_items`, `payments`, `returns`), bật `PRAGMA foreign_keys = ON` và các index quan trọng.
- Tạo `backend/app/db/session.py` (engine/session maker, hỗ trợ chế độ read-only cho agent).
- Viết `backend/app/db/seed_db.py` với `random.seed(42)` sinh ~10.000 đơn hàng trải dài 2 năm (`2024-01-01` → `2025-12-31`), cài đủ 6 bẫy nghiệp vụ trong `SPEC.md`.
- Viết unit test trong `tests/test_db_seed.py`.

**Tiêu chí nghiệm thu:**
- Chạy `seed_db.py` tạo `data/retail.db` thành công, lặp lại 2 lần cho kết quả hoàn toàn giống nhau (deterministic).
- `pytest tests/test_db_seed.py` pass 100%, xác minh:
  - Đủ 10 bảng, `PRAGMA foreign_key_check` không có lỗi toàn vẹn khóa ngoại.
  - Quy mô ~10.000 đơn hàng trải dài đủ 24 tháng (2024–2025).
  - Xác nhận tồn tại đủ 6 bẫy nghiệp vụ: `unit_price != list_price`, đơn `cancelled` + bản ghi `returns` (`approved`/`pending`/`rejected`), tỷ lệ `NULL` ở `promotion_id`/`order_discount_amount`/`line_discount`, đơn có ≥ 2 `payments`, nhiều khách hàng trùng `full_name` khác `customer_id`.

---

## [x] Task 2: Schema Introspection, Business Glossary & `sqlglot` AST Guardrail

**Mục tiêu:** Xây dựng tầng ngữ cảnh schema chính xác và lá chắn AST Guardrail ngăn chặn mọi truy vấn nguy hiểm hoặc sai schema trước khi chạm DB.

**Đầu việc:**
- Viết `backend/app/db/introspection.py`: đọc động toàn bộ bảng, cột, kiểu dữ liệu, PK/FK, và sample enum values từ SQLite.
- Viết `backend/app/agent/glossary.py`: định nghĩa Business Glossary chuẩn (Net Revenue, Gross Sales, AOV, Return Rate...) và hướng dẫn tránh 6 bẫy dữ liệu.
- Viết `backend/app/agent/schema_linker.py`: chọn lọc bảng & quan hệ FK liên quan theo câu hỏi (kèm fallback toàn schema).
- Viết `backend/app/agent/guardrail.py` dùng `sqlglot` (dialect `sqlite`):
  - Chỉ cho phép 1 câu lệnh `SELECT` duy nhất (hỗ trợ CTE `WITH`, `UNION`).
  - Chặn DDL/DML/Admin (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `REPLACE`, `PRAGMA`, `ATTACH`, `VACUUM`, truy cập `sqlite_master`).
  - Xác thực bảng & cột tồn tại trong schema (hỗ trợ alias bảng, alias CTE, subquery).
  - Tự động chèn hoặc giới hạn `LIMIT` theo cấu hình.
  - Phân biệt rõ `SECURITY_VIOLATION` (chặn cứng) và `SCHEMA_OR_SYNTAX_ERROR` (cho phép self-correction).
- Viết unit test trong `tests/test_guardrail.py` và `tests/test_introspection.py`.

**Tiêu chí nghiệm thu:**
- Introspection đọc chính xác đủ 10 bảng và toàn bộ FK từ `data/retail.db`.
- Guardrail pass 100% test suite: cho phép các truy vấn `SELECT`/CTE/multi-join hợp lệ, tự động thêm/ép `LIMIT`, chặn toàn bộ payload DDL/DML/multi-statement/PRAGMA/SQL injection, và bắt chính xác lỗi bảng/cột không tồn tại.

---

## [x] Task 3: Lõi Text-to-SQL Agent (Gemini + Structured Output + Self-Correction Loop + Trace)

**Mục tiêu:** Triển khai pipeline Text-to-SQL end-to-end với Gemini API (`google-genai`), Pydantic v2 Structured Output, tối đa 3 vòng tự sửa lỗi và Execution Trace đầy đủ.

**Đầu việc:**
- Định nghĩa Pydantic v2 schemas trong `backend/app/schemas/` (`SQLPlanOutput`, `ChartConfig`, `AnswerAndChartOutput`, `TraceStep`, `ExecutionTrace`, `QueryResponse`).
- Viết `backend/app/agent/prompts.py` (system/user prompts cho SQL generation, self-correction repair, và answer/chart synthesis).
- Viết `backend/app/agent/llm_client.py` wrapper cho `google-genai` hỗ trợ Structured Output (`response_schema`) và trích xuất chính xác `usage_metadata` (prompt/completion tokens) + latency.
- Viết `backend/app/agent/sql_agent.py` điều phối toàn bộ pipeline: Schema Linking → SQL Generation → AST Guardrail → Read-Only SQLite Execution → Self-Correction Loop (tối đa 3 vòng) → Natural Language Answer + Chart Config + Execution Trace.
- Viết unit test (mock LLM để test deterministic các kịch bản: chạy mượt, self-correction thành công ở vòng 2, vượt quá 3 vòng lỗi, bị guardrail chặn cứng không retry, câu hỏi out-of-scope) trong `tests/test_agent.py`.

**Tiêu chí nghiệm thu:**
- `pytest tests/test_agent.py` pass 100% cho mọi nhánh điều khiển (happy path, retry recovery, retry exhaustion, hard guardrail block, out-of-scope).
- Kiểm chứng smoke test thực tế với `GEMINI_API_KEY` (nếu có trong `.env`) trả về kết quả đúng, có `ChartConfig` hợp lệ khớp cột và `ExecutionTrace` đủ latency + token usage + retry metadata.

---

## [x] Task 4: Evaluation Pipeline (50+ câu hỏi 4 mức + Benchmark + Báo cáo lỗi)

**Mục tiêu:** Xây dựng hệ thống đánh giá định lượng chất lượng Text-to-SQL Agent trên bộ câu hỏi thực tế nhiều mức độ.

**Đầu việc:**
- Tạo bộ dataset `eval/questions.json` gồm **≥ 50 câu hỏi** chia 4 mức (`Easy`, `Medium`, `Hard Multi-Join`, `Adversarial/Out-of-scope`), mỗi câu in-scope có `gold_sql` đã kiểm chứng chạy ra kết quả chuẩn trên `data/retail.db`, mỗi câu adversarial/out-of-scope có `expected_status`.
- Viết `eval/metrics.py` tính Execution Accuracy (so sánh result set có dung sai số thực & order-agnostic khi phù hợp), Safe Handling Accuracy, Valid SQL Rate (first-pass & post-retry), Self-Correction Recovery Rate, Latency (`avg`/`p50`/`p95`) và Token Cost.
- Viết `eval/run_eval.py` chạy benchmark tự động (hỗ trợ chạy toàn bộ hoặc lọc theo `--tier`/`--limit`), xuất báo cáo JSON + Markdown kèm phân loại lỗi vào `eval/reports/`.
- Viết unit test cho `eval/metrics.py` và kiểm chứng toàn bộ `gold_sql` chạy không lỗi trong `tests/test_eval.py`.

**Tiêu chí nghiệm thu:**
- Dataset đạt tối thiểu 50 câu hỏi phân bổ đủ 4 mức; 100% `gold_sql` hợp lệ và thực thi thành công trên `data/retail.db`.
- `pytest tests/test_eval.py` pass 100%.
- Script `eval/run_eval.py` chạy trơn tru và sinh ra báo cáo đánh giá JSON + Markdown đầy đủ các chỉ số.

---

## [x] Task 5: FastAPI Backend (`/query`, `/schema`, `/health`) + Integration Tests

**Mục tiêu:** Phơi bày Text-to-SQL Agent qua REST API chuẩn production với validation, error handling và integration tests.

**Đầu việc:**
- Viết `backend/app/api/dependencies.py` (khởi tạo singleton/cached schema metadata & agent service).
- Viết `backend/app/api/routes.py` và `backend/app/api/main.py` với 3 endpoints:
  - `GET /health`
  - `GET /schema`
  - `POST /query`
- Cấu hình exception handlers chuẩn JSON và CORS phù hợp cho Frontend.
- Viết integration tests dùng `httpx` / `TestClient` trong `tests/test_api.py`.

**Tiêu chí nghiệm thu:**
- `uvicorn backend.app.api.main:app` khởi chạy sạch sẽ, tài liệu OpenAPI (`/docs`) khớp hoàn toàn Pydantic schemas.
- `pytest tests/test_api.py` pass 100% kiểm tra cả 3 endpoints, validation payload lỗi (422), ca bị guardrail chặn, và ca thành công trả đủ `trace` + `chart_config`.

---

## [x] Task 6: Streamlit BI Frontend (Bảng, Biểu đồ Plotly, Panel Debug Trace)

**Mục tiêu:** Xây dựng giao diện BI trực quan bằng Streamlit + Plotly giao tiếp hoàn toàn qua HTTP tới FastAPI Backend.

**Đầu việc:**
- Viết `frontend/api_client.py` (dùng `httpx` gọi `BACKEND_URL` tới `/health`, `/schema`, `/query`).
- Viết `frontend/charts.py` (render biểu đồ Plotly động theo `chart_config`: `bar`, `line`, `pie`, `scatter`, `kpi`, fallback an toàn khi `none` hoặc không khớp dữ liệu).
- Viết `frontend/app.py`:
  - Sidebar: trạng thái kết nối Backend, khám phá Schema 10 bảng & Business Glossary, danh sách câu hỏi mẫu theo 4 mức (bao gồm 1 ca adversarial để demo guardrail).
  - Main view: ô nhập câu hỏi, câu trả lời tự nhiên, bảng kết quả (`st.dataframe`), biểu đồ Plotly, SQL viewer.
  - Debug Trace Panel (collapsible/tabs): hiển thị trạng thái pipeline, từng bước thực thi, lịch sử vòng self-correction, latency, token usage và chi phí ước tính.
- Viết unit test cho `frontend/charts.py` và kiểm tra quy tắc kiến trúc (không import `sqlalchemy`/`sqlite3`/`backend.app.db` trong `frontend/`).

**Tiêu chí nghiệm thu:**
- `frontend/` không có bất kỳ truy cập DB trực tiếp nào.
- Chạy đồng thời FastAPI + Streamlit, đặt câu hỏi trên UI hiển thị đầy đủ câu trả lời, bảng, biểu đồ Plotly và Debug Trace Panel rõ ràng, không vỡ layout kể cả khi query bị guardrail chặn hoặc out-of-scope.

---

## [ ] Task 7: Docker + `docker-compose.yml` + `README.md` + `docs/WALKTHROUGH.md`

**Mục tiêu:** Đóng gói hệ thống sẵn sàng chạy bằng một lệnh Docker Compose và hoàn thiện tài liệu kỹ thuật + giải phẫu thực tế.

**Đầu việc:**
- Tạo `Dockerfile` và `docker-compose.yml` chạy 2 services (`backend` trên port `8000`, `frontend` trên port `8501`), tự động seed DB nếu chưa tồn tại và mount volume cho `data/`.
- Hoàn thiện `README.md` (kiến trúc, hướng dẫn chạy local trên Windows PowerShell, chạy bằng Docker, chạy eval & test, tóm tắt kết quả benchmark).
- Viết `docs/WALKTHROUGH.md` giải phẫu chi tiết **3 ca chạy thực tế** (kèm SQL, Execution Trace, latency, token usage):
  1. Ca chạy mượt (happy path — multi-join có bẫy nghiệp vụ xử lý chuẩn ở lần đầu).
  2. Ca tự sửa lỗi (self-correction — lỗi ở lần 1 và phục hồi thành công ở vòng retry).
  3. Ca bị AST Guardrail chặn cứng (adversarial/DDL/DML — dừng ngay, không chạm DB, không retry).

**Tiêu chí nghiệm thu:**
- `docker compose build` và `docker compose up` khởi động thành công cả `backend` và `frontend`, kết nối `/health` xanh.
- Toàn bộ bộ test `pytest` xanh 100%.
- `README.md` và `docs/WALKTHROUGH.md` đầy đủ, chính xác, khớp 100% với code thực tế.
