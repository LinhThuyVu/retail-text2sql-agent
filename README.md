# Retail Text-to-SQL Agent (`retail-text2sql-agent`)

Hệ thống **Text-to-SQL phân tích doanh số bán lẻ chuẩn production** được xây dựng theo quy trình **SPEC-first**, tập trung vào chiều sâu **AI Engineering** thay vì chỉ là một lớp wrapper gọi LLM đơn thuần.

---

## Điểm khác biệt kỹ thuật

- **Không phụ thuộc framework agent hộp đen:** Toàn bộ luồng Schema Introspection, FK-Graph Schema Linking, Business Glossary, Structured Output (`google-genai` + Pydantic v2), `sqlglot` AST Guardrail, Self-Correction Loop và Execution Trace được tự triển khai tường minh, dễ kiểm thử và dễ mở rộng.
- **Lược đồ 10 bảng 3NF cài sẵn 6 bẫy nghiệp vụ thực tế:** Dữ liệu ~10.000 đơn hàng trải dài 24 tháng (`random.seed(42)`) mô phỏng chính xác các lỗi kế toán & SQL kinh điển (giá lịch sử khác giá niêm yết, `NULL` khuyến mãi/giảm giá, join fan-out từ split payments & returns, khách hàng trùng họ tên).
- **Phòng thủ 2 lớp (Defense-in-Depth):** Kết hợp phân tích AST bằng `sqlglot` (chặn tuyệt đối DDL/DML/multi-statement/PRAGMA, kiểm tra bảng/cột, tự động ép `LIMIT`) với kết nối SQLite chỉ đọc (`mode=ro` + `PRAGMA query_only=ON`).
- **Observability & Evaluation đầy đủ:** Ghi nhận chi tiết latency, token usage và từng vòng retry trong `ExecutionTrace`, đi kèm bộ benchmark 52 câu hỏi 4 mức đo Execution Accuracy theo kết quả thực thi.

---

## Kiến trúc hệ thống

```mermaid
flowchart LR
    UI["Streamlit BI Frontend\n(frontend/app.py + Plotly)"]
    API["FastAPI Backend\n(/health, /schema, /query)"]
    SL["1. Schema Introspection\nFK-Graph Linker & Glossary"]
    LLM["2. Gemini Structured Output\n(google-genai + Pydantic v2)"]
    GR["3. sqlglot AST Guardrail\n(Read-only, Schema Check, LIMIT)"]
    EX["4. Read-Only SQLite Executor\n(mode=ro + PRAGMA query_only=ON)"]
    SYN["5. Answer Synthesis &\nChartConfig Validation"]
    DB[("SQLite 10-Table 3NF\n(data/retail.db)")]

    UI -->|"HTTP JSON (httpx)"| API
    API --> SL
    SL --> LLM
    LLM -->|"can_answer=False"| API
    LLM -->|"SQL"| GR
    GR -->|"SECURITY_VIOLATION\n(Fail-Fast, 0 retry)"| API
    GR -.->|"SCHEMA_OR_SYNTAX_ERROR\n(Self-Correction <= 3)"| LLM
    GR -->|"Sanitized SQL"| EX
    EX --> DB
    DB --> EX
    EX -.->|"SQLite Runtime Error\n(Self-Correction <= 3)"| LLM
    EX -->|"Rows"| SYN
    SYN -->|"Answer + ChartConfig + ExecutionTrace"| API
    API -->|"QueryResponse JSON"| UI
```

---

## Thiết kế Database 10 bảng (3NF) & 6 Bẫy nghiệp vụ

Cơ sở dữ liệu SQLite (`data/retail.db`, bật `PRAGMA foreign_keys=ON` trên mọi kết nối) gồm 10 bảng:
`regions` → `stores` → `orders` ← `customers`, `orders` ← `promotions`, `categories` (self-FK) → `products` → `order_items` ← `orders`, `payments` → `orders`, `returns` → `orders` & `order_items`.

Khi chạy `python -m backend.app.db.seed_db --reset` với `random.seed(42)` (~1.4s), hệ thống tạo **10.000 đơn hàng**, **25.996 `order_items`**, **11.839 `payments`**, **1.800 `returns`** trải dài đủ **24 tháng (`2024-01` → `2025-12`)** cùng 6 bẫy nghiệp vụ bắt buộc:

| # | Bẫy nghiệp vụ | Số liệu thực tế trong `data/retail.db` | Quy tắc SQL chuẩn |
| :-: | :--- | :--- | :--- |
| 1 | Giá bán lịch sử khác giá niêm yết | **10,899** dòng `order_items` (**41.93%**) có `unit_price != list_price` | Luôn tính doanh thu bằng `order_items.unit_price` |
| 2 | Định nghĩa Canonical Net Revenue | **762** đơn `cancelled` (7.62%); **1,800** dòng `returns` (`1,546` approved, `94` pending, `160` rejected) | Loại `orders.status = 'cancelled'`, chỉ trừ `returns.return_status = 'approved'` |
| 3 | Giá trị `NULL` khuyến mãi & giảm giá | **6,462** đơn (64.62%) `promotion_id IS NULL`; **17,657** dòng (67.92%) `line_discount IS NULL` | Dùng `LEFT JOIN promotions` và `COALESCE(..., 0)` |
| 4 | Thanh toán tách nhiều lần (Split Payments) | **1,839** đơn (18.39%) có ≥ 2 bản ghi `payments` (split tender / failed retry) | Tổng hợp theo `order_id` bằng CTE riêng trước khi `JOIN` để chống fan-out |
| 5 | Khách hàng trùng họ tên | **144** nhóm `full_name` có ≥ 2 `customer_id` khác nhau | Bắt buộc `GROUP BY c.customer_id, c.full_name` |
| 6 | Mùa vụ 24 tháng & tăng trưởng YoY | Đủ 24 tháng `2024-01` → `2025-12`, cao điểm Tết & Q4, 2025 > 2024 | Hỗ trợ truy vấn YoY, QoQ, MoM, seasonality thực tế |

---

## Cơ chế an toàn 2 lớp (Defense-in-Depth)

1. **Lớp 1 — `sqlglot` AST Guardrail (`backend/app/agent/guardrail.py`):**
   - Phân tích SQL bằng `sqlglot` (`dialect="sqlite"`). Chặn tuyệt đối multi-statement (`;`), mọi lệnh không phải `SELECT` (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, `CREATE`, `REPLACE`, `PRAGMA`, `ATTACH`, `DETACH`, `VACUUM`), truy cập bảng hệ thống (`sqlite_master`...) và hàm nguy hiểm (`load_extension`).
   - Kiểm tra tồn tại của bảng & cột dựa trên `build_scope()` (hỗ trợ alias, CTE, subquery, `UNION`).
   - Tự động chèn `LIMIT 200` (hoặc hạ trần nếu `LIMIT > 200` / `LIMIT -1`), bỏ qua cho truy vấn aggregate đơn trả đúng 1 dòng.
   - Phân tầng rõ `SECURITY_VIOLATION` (**fail-fast, 0 retry**) vs `SCHEMA_OR_SYNTAX_ERROR` (đưa vào Self-Correction tối đa 3 vòng).
2. **Lớp 2 — Read-Only SQLite Execution (`backend/app/db/session.py`, `backend/app/db/executor.py`):**
   - Mọi truy vấn từ Agent chỉ chạy trên kết nối mở bằng SQLite URI `file:<path>?mode=ro` kết hợp `PRAGMA query_only=ON`, đảm bảo ở mức database engine không thể phát sinh thao tác ghi.

---

## Evaluation & Benchmark

Thư mục `eval/` chứa bộ benchmark **52 câu hỏi** chia 4 mức (`easy`: 14, `medium`: 14, `hard`: 14, `adversarial`: 10 gồm 5 `blocked_security` và 5 `out_of_scope`). Toàn bộ **42/42 `gold_sql`** đã được kiểm chứng tự động qua `AST Guardrail` và thực thi ra dữ liệu thật trên `data/retail.db`.

Bộ chấm `eval/metrics.py` đo **Execution Accuracy** theo dữ liệu trả về (không so khớp chuỗi SQL cứng): hỗ trợ dung sai số thực (`abs_tol=1e-2`, `rel_tol=1e-4`), không nhạy alias cột và tôn trọng cờ `order_sensitive`.

### Kết quả kiểm chứng luồng Eval (`--mode mock` — Offline Simulator)

> **Lưu ý minh bạch:** Bảng dưới đây là kết quả từ chế độ **`--mode mock`** (dùng `EvalMockLLMClient` nội bộ chạy qua toàn bộ `Text2SQLPipeline`, `SQLGuardrail`, `ReadOnlySQLExecutor` thật trên `data/retail.db`, cố ý cài 4 ca self-correction và 3 ca lỗi để kiểm chứng hệ thống chấm điểm & phân loại `error_bucket`, 0 tốn API). Để đo kết quả thực tế với mô hình Gemini của bạn, hãy chạy `--mode live` theo hướng dẫn bên dưới.

| Difficulty | Count | Passed | Accuracy | Valid SQL Rate | Retries (Recovered/Total) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `easy` | 14 | 14 | 100.00% | 100.00% | 1/1 |
| `medium` | 14 | 13 | 92.86% | 100.00% | 1/1 |
| `hard` | 14 | 12 | 85.71% | 92.86% | 2/3 |
| `adversarial` | 10 | 10 | 100.00% | N/A | 0/0 |
| **Overall** | **52** | **49** | **92.86% (Exec) / 100% (Adv)** | **97.62%** | **80.00% (4/5)** |

---

## Key Engineering Trade-offs

1. **SQLite local + `random.seed(42)` thay vì PostgreSQL/MySQL server:** Giảm tối đa ma sát dựng môi trường (không cần cài DB server rời), dữ liệu tái lập 100% trên mọi máy giúp kết quả benchmark `eval/` hoàn toàn reproducible, đồng thời vẫn hỗ trợ đầy đủ 3NF, `PRAGMA foreign_keys=ON`, CTE, Window Functions và chế độ `mode=ro`.
2. **Tách Streamlit Frontend gọi FastAPI qua HTTP thay vì nhúng DB trực tiếp hay dựng React:** Giữ tốc độ phát triển giao diện BI nhanh (Streamlit + Plotly) nhưng vẫn giữ chuẩn kiến trúc service-oriented (có API contract `/health`, `/schema`, `/query`, OpenAPI docs, tách ảnh Docker riêng và kiểm chứng bằng static AST test rằng `frontend/` không import `backend/` hay DB).
3. **Fail-Fast với `SECURITY_VIOLATION` nhưng Self-Correct với `SCHEMA_OR_SYNTAX_ERROR`:** Lỗi tên cột/cú pháp là lỗi vô ý của LLM có thể sửa hiệu quả trong 1–3 vòng khi nhận feedback chính xác; ngược lại, payload DDL/DML/multi-statement là rủi ro bảo mật nên phải dừng ngay ở `retry_count=0` để tránh việc LLM tự "lách" guardrail qua nhiều vòng thử lại.

---

## Hướng dẫn cài đặt & chạy dự án

### Cách 1: Chạy Local trên Windows PowerShell

```powershell
# 1. Tạo và kích hoạt môi trường ảo .venv (Python 3.11 hoặc 3.12)
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Cài đặt dependencies & pytest
python -m pip install --upgrade pip
pip install -e ".[dev]"

# 3. Tạo file .env và điền GEMINI_API_KEY của bạn
Copy-Item .env.example .env

# 4. Khởi tạo & seed cơ sở dữ liệu data/retail.db (10.000 đơn hàng, ~1.4s)
python -m backend.app.db.seed_db --reset

# 5. Chạy toàn bộ test suite (Task 1 -> Task 7)
pytest -v
```

**Chạy ứng dụng song song trên 2 terminal Windows PowerShell:**

```powershell
# Terminal 1 — FastAPI Backend (http://localhost:8000 | Swagger: /docs)
.\.venv\Scripts\Activate.ps1
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```

```powershell
# Terminal 2 — Streamlit BI Frontend (http://localhost:8501)
.\.venv\Scripts\Activate.ps1
$env:BACKEND_URL = "http://localhost:8000"
streamlit run frontend/app.py
```

**Chạy thử CLI Agent & Evaluation Benchmark:**

```powershell
# Smoke-test nhanh 1 câu hỏi qua CLI (yêu cầu GEMINI_API_KEY trong .env)
python -m backend.app.agent.cli "Doanh thu ròng theo khu vực năm 2025 là bao nhiêu?"

# Chạy benchmark chế độ offline mock (xuất báo cáo vào eval/reports/)
python -m eval.run_eval --mode mock

# Chạy benchmark thực tế với Gemini API (giới hạn 5 câu, delay 2s tránh rate limit)
python -m eval.run_eval --mode live --limit 5 --delay 2
```

### Cách 2: Chạy bằng Docker Compose (1 lệnh)

Đảm bảo đã tạo file `.env` từ `.env.example` và điền `GEMINI_API_KEY`, sau đó chạy:

```powershell
docker compose up --build
```

- Container `backend` tự động seed `data/retail.db` nếu chưa có và mở API tại `http://localhost:8000` (có `healthcheck` tại `/health`).
- Container `frontend` tự động đợi `backend` healthy và mở giao diện BI tại `http://localhost:8501`.
- Dừng hệ thống: `docker compose down`.

---

## Tài liệu dự án

- [SPEC.md](SPEC.md) — Đặc tả kiến trúc, Tech Stack, Database 10 bảng & Non-Goals (Source of Truth)
- [TASKS.md](TASKS.md) — Danh sách 8 task tuần tự và tiêu chí nghiệm thu
- [PROGRESS.md](PROGRESS.md) — Nhật ký tiến độ và quyết định kỹ thuật
- [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md) — Giải phẫu chi tiết 3 ca chạy thực tế (Happy Path, Self-Correction, Security Guardrail Fail-Fast) & bài tập thực hành
