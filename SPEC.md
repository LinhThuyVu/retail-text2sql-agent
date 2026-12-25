# SPEC.md — Retail Text-to-SQL Agent (`retail-text2sql-agent`)

> **Trạng thái:** Draft v1.0 (Task 0 — Source of Truth). Mọi quyết định triển khai từ Task 1 đến Task 7 phải tuân thủ nghiêm ngặt tài liệu này.

---

## 1. Bài toán & Mục tiêu

### 1.1 Bài toán
Các đội ngũ kinh doanh bán lẻ (Business Analysts, Store Managers, Operations) thường xuyên cần trả lời các câu hỏi phức tạp về doanh thu ròng, hiệu quả khuyến mãi, tỷ lệ hoàn trả, hiệu suất cửa hàng/khu vực và hành vi khách hàng, nhưng không phải lúc nào cũng viết được SQL chính xác trên lược đồ quan hệ nhiều bảng có các quy tắc kế toán và bẫy dữ liệu thực tế.

### 1.2 Mục tiêu hệ thống
Xây dựng một hệ thống **Text-to-SQL phân tích doanh số bán lẻ chuẩn production**, ưu tiên chiều sâu **AI Engineering**:
1. **Structured Output chuẩn hóa:** Mọi đầu ra của LLM đều tuân theo schema **Pydantic v2** (SQL, reasoning, assumptions, scope classification, chart config).
2. **AST Guardrail an toàn tuyệt đối:** Phân tích cú pháp SQL bằng **`sqlglot`** ở mức AST trước khi thực thi (chỉ cho phép `SELECT`, chặn toàn bộ DDL/DML/admin statements, xác thực bảng/cột tồn tại, tự động ép `LIMIT`), kết hợp kết nối SQLite ở chế độ read-only.
3. **Self-Correction Loop có kiểm soát:** Tối đa **3 vòng tự sửa lỗi** khi gặp lỗi cú pháp/schema recoverable, lỗi thực thi SQLite, hoặc kết quả bất thường; không tự retry để vượt qua chặn bảo mật.
4. **Observability Trace minh bạch:** Ghi nhận đầy đủ execution trace cho từng request (latency theo từng bước, token usage, chi phí ước tính, số vòng retry và nguyên nhân, SQL trước/sau guardrail).
5. **Evaluation định lượng:** Bộ benchmark **50+ câu hỏi** chia 4 mức độ từ cơ bản đến adversarial/out-of-scope để đo Execution Accuracy, Valid SQL Rate, Latency và Token Cost.
6. **Tách biệt tầng rõ ràng:** Streamlit Frontend chỉ giao tiếp với FastAPI Backend qua HTTP REST API, tuyệt đối không truy cập SQLite trực tiếp.

---

## 2. Tech Stack cố định

Mọi thư viện sử dụng trong toàn bộ dự án phải nằm trong danh sách khóa cứng dưới đây (khớp 1-1 với `pyproject.toml`):

| Thành phần | Công nghệ / Thư viện | Phiên bản / Ghi chú |
| :--- | :--- | :--- |
| Ngôn ngữ | Python | `>=3.11` |
| Database & ORM | SQLite + `sqlalchemy` | `>=2.0.30,<3.0.0` (SQLAlchemy 2.x Declarative) |
| LLM SDK | `google-genai` | `>=1.0.0` (Gemini API, Structured Output) |
| Validation & Config | `pydantic`, `pydantic-settings` | `pydantic>=2.9.0,<3.0.0`, `pydantic-settings>=2.5.0,<3.0.0` |
| SQL AST Guardrail | `sqlglot` | `>=25.20.0` (dialect `sqlite`) |
| Backend API | `fastapi`, `uvicorn[standard]` | `fastapi>=0.115.0`, `uvicorn[standard]>=0.30.0` |
| HTTP Client | `httpx` | `>=0.27.0` (Frontend gọi Backend + FastAPI TestClient) |
| Frontend & Charts | `streamlit`, `plotly`, `pandas` | `streamlit>=1.38.0`, `plotly>=5.24.0`, `pandas>=2.2.0` |
| Testing | `pytest` | `>=8.3.0` (dev dependency) |
| Containerization | Docker + `docker-compose.yml` | 2 services: `backend` (FastAPI) & `frontend` (Streamlit) |

> **Quy tắc thư viện:** Không tự ý cài thêm thư viện ngoài danh sách trên (ví dụ: không dùng LangChain, LlamaIndex, Faker, Celery, Redis). Sinh dữ liệu seed dùng Python stdlib (`random`, `datetime`, `decimal`, `math`) với `random.seed(42)` để đảm bảo tái lập 100%.

---

## 3. Thiết kế Database (10 bảng chuẩn 3NF)

Cơ sở dữ liệu SQLite (`data/retail.db`) được thiết kế chuẩn **3NF**, luôn bật `PRAGMA foreign_keys = ON` trên mọi kết nối.

### 3.1 Sơ đồ quan hệ (ER Overview)

```text
regions (1) ──< stores (N) ──< orders (N) >── (1) customers
                                 │  │  │
           promotions (0..1) ────┘  │  └────< payments (1..N)
                                    │
categories (1) ──< products (N) ──< order_items (1..N) ──< returns (0..N)
   └─(self FK: parent_category_id)
```

### 3.2 Chi tiết 10 bảng, khóa ngoại & ràng buộc

1. **`regions`** — Khu vực địa lý
   - `region_id` INTEGER PK
   - `region_code` TEXT NOT NULL UNIQUE (VD: `NORTH`, `CENTRAL`, `SOUTH`, `MEKONG`)
   - `region_name` TEXT NOT NULL
   - `country` TEXT NOT NULL DEFAULT `'VN'`

2. **`stores`** — Cửa hàng / kênh bán vật lý & trực tuyến
   - `store_id` INTEGER PK
   - `region_id` INTEGER NOT NULL FK → `regions.region_id`
   - `store_code` TEXT NOT NULL UNIQUE
   - `store_name` TEXT NOT NULL
   - `store_type` TEXT NOT NULL CHECK (`'flagship'`, `'mall'`, `'street'`, `'online'`)
   - `city` TEXT NOT NULL
   - `opened_date` DATE NOT NULL

3. **`customers`** — Khách hàng
   - `customer_id` INTEGER PK
   - `full_name` TEXT NOT NULL *(không UNIQUE — cố tình có trùng tên)*
   - `email` TEXT NOT NULL UNIQUE
   - `phone` TEXT NOT NULL
   - `segment` TEXT NOT NULL CHECK (`'standard'`, `'silver'`, `'gold'`, `'vip'`)
   - `city` TEXT NOT NULL
   - `registered_at` DATETIME NOT NULL

4. **`categories`** — Danh mục sản phẩm (hỗ trợ phân cấp cha-con)
   - `category_id` INTEGER PK
   - `parent_category_id` INTEGER NULL FK → `categories.category_id`
   - `category_name` TEXT NOT NULL UNIQUE
   - `department` TEXT NOT NULL

5. **`products`** — Danh mục sản phẩm hiện hành
   - `product_id` INTEGER PK
   - `category_id` INTEGER NOT NULL FK → `categories.category_id`
   - `sku` TEXT NOT NULL UNIQUE
   - `product_name` TEXT NOT NULL
   - `brand` TEXT NOT NULL
   - `list_price` NUMERIC(12, 2) NOT NULL *(giá niêm yết hiện tại — KHÔNG dùng để tính doanh thu lịch sử)*
   - `unit_cost` NUMERIC(12, 2) NOT NULL
   - `is_active` BOOLEAN NOT NULL DEFAULT `1`

6. **`promotions`** — Chương trình khuyến mãi
   - `promotion_id` INTEGER PK
   - `promo_code` TEXT NOT NULL UNIQUE
   - `promo_name` TEXT NOT NULL
   - `discount_type` TEXT NOT NULL CHECK (`'percent'`, `'fixed'`)
   - `discount_value` NUMERIC(10, 2) NOT NULL
   - `start_date` DATE NOT NULL
   - `end_date` DATE NOT NULL

7. **`orders`** — Đơn hàng
   - `order_id` INTEGER PK
   - `order_number` TEXT NOT NULL UNIQUE
   - `customer_id` INTEGER NOT NULL FK → `customers.customer_id`
   - `store_id` INTEGER NOT NULL FK → `stores.store_id`
   - `promotion_id` INTEGER NULL FK → `promotions.promotion_id` *(NULL khi không dùng khuyến mãi)*
   - `order_date` DATETIME NOT NULL
   - `status` TEXT NOT NULL CHECK (`'completed'`, `'pending'`, `'cancelled'`, `'partially_returned'`, `'returned'`)
   - `order_discount_amount` NUMERIC(12, 2) NULL *(NULL khi không có giảm giá cấp đơn)*
   - `shipping_fee` NUMERIC(12, 2) NOT NULL DEFAULT `0.00`
   - `channel` TEXT NOT NULL CHECK (`'in_store'`, `'web'`, `'app'`)

8. **`order_items`** — Chi tiết dòng hàng trong đơn
   - `order_item_id` INTEGER PK
   - `order_id` INTEGER NOT NULL FK → `orders.order_id`
   - `product_id` INTEGER NOT NULL FK → `products.product_id`
   - `quantity` INTEGER NOT NULL CHECK (`quantity > 0`)
   - `unit_price` NUMERIC(12, 2) NOT NULL *(giá bán thực tế tại thời điểm đặt — có thể khác `products.list_price`)*
   - `line_discount` NUMERIC(12, 2) NULL *(NULL khi dòng hàng không giảm giá riêng)*

9. **`payments`** — Giao dịch thanh toán (1 đơn có thể có nhiều giao dịch)
   - `payment_id` INTEGER PK
   - `order_id` INTEGER NOT NULL FK → `orders.order_id`
   - `payment_method` TEXT NOT NULL CHECK (`'cash'`, `'credit_card'`, `'debit_card'`, `'e_wallet'`, `'gift_card'`, `'bank_transfer'`)
   - `payment_status` TEXT NOT NULL CHECK (`'captured'`, `'pending'`, `'failed'`, `'refunded'`)
   - `amount` NUMERIC(12, 2) NOT NULL CHECK (`amount >= 0`)
   - `paid_at` DATETIME NOT NULL

10. **`returns`** — Yêu cầu hoàn trả & hoàn tiền theo dòng hàng
    - `return_id` INTEGER PK
    - `order_id` INTEGER NOT NULL FK → `orders.order_id`
    - `order_item_id` INTEGER NOT NULL FK → `order_items.order_item_id`
    - `return_date` DATETIME NOT NULL
    - `returned_quantity` INTEGER NOT NULL CHECK (`returned_quantity > 0`)
    - `refund_amount` NUMERIC(12, 2) NOT NULL CHECK (`refund_amount >= 0`)
    - `reason` TEXT NOT NULL CHECK (`'damaged'`, `'wrong_item'`, `'size_issue'`, `'customer_remorse'`, `'defective'`)
    - `return_status` TEXT NOT NULL CHECK (`'approved'`, `'pending'`, `'rejected'`)

### 3.3 Quy mô dữ liệu & Các bẫy nghiệp vụ bắt buộc khi Seed

Script `seed_db.py` (Task 1) phải dùng **`random.seed(42)`** và tạo dữ liệu trải dài **2 năm** (từ `2024-01-01` đến `2025-12-31`), quy mô **~10.000 đơn hàng** (cùng ~25.000–35.000 `order_items`, ~11.500–13.000 `payments`, ~800–1.500 `returns`, ~2.000 `customers`, ~150–200 `products`, ~20 `stores`, ~4 `regions`, ~15–20 `categories`, ~12–20 `promotions`), bắt buộc cài đủ **6 bẫy nghiệp vụ** sau:

1. **Giá bán lịch sử khác giá niêm yết (`order_items.unit_price != products.list_price`):** Ít nhất 30% dòng `order_items` có `unit_price` chênh lệch với `products.list_price` hiện hành (do đổi giá theo mùa/điều chỉnh giá). Tính doanh thu bắt buộc dùng `order_items.unit_price`.
2. **Định nghĩa Doanh thu ròng (Net Revenue):**
   - Loại bỏ toàn bộ đơn có `orders.status = 'cancelled'`.
   - Tính doanh thu dòng hàng: `oi.quantity * oi.unit_price - COALESCE(oi.line_discount, 0)`.
   - Trừ giảm giá cấp đơn: `COALESCE(o.order_discount_amount, 0)` (lưu ý tránh nhân bản giá trị khi `JOIN orders` với `order_items` — phải tách tổng cấp đơn/CTE).
   - Trừ tiền hoàn trả đã duyệt: `returns.refund_amount` với `returns.return_status = 'approved'` (lưu ý chỉ trừ `approved`, không trừ `pending`/`rejected`, và tránh join fan-out khi nối với `order_items`).
   - Công thức chuẩn toàn hệ thống:
     $$\text{Net Revenue} = \sum_{\text{status} \neq \text{'cancelled'}} \Big(\text{OrderItemsNet} - \text{COALESCE}(\text{order\_discount\_amount}, 0)\Big) - \sum_{\text{return\_status} = \text{'approved'}} \text{refund\_amount}$$
3. **Giá trị `NULL` có chủ đích ở cột khuyến mãi & giảm giá:**
   - Khoảng 55%–65% `orders` có `promotion_id IS NULL` và `order_discount_amount IS NULL`.
   - Khoảng 60%–75% `order_items` có `line_discount IS NULL`.
   - Đảm bảo câu truy vấn sai dùng `INNER JOIN promotions` hoặc thiếu `COALESCE(..., 0)` sẽ cho kết quả sai lệch rõ rệt.
4. **Thanh toán tách nhiều lần (Split Payments & Failed Attempts):**
   - Ít nhất 15% đơn hàng có **≥ 2 bản ghi** trong `payments` (VD: trả một phần bằng `gift_card` + phần còn lại bằng `credit_card`, hoặc có 1 giao dịch `failed` trước khi `captured`).
   - Tạo bẫy fan-out kinh điển nếu `JOIN payments` trực tiếp cùng `order_items` khi tính doanh thu.
5. **Khách hàng trùng tên (`customers.full_name`):**
   - Có chủ đích tạo nhiều nhóm khách hàng có `full_name` giống hệt nhau nhưng khác `customer_id` và `email` (ít nhất 50 cặp/nhóm trùng tên).
   - Truy vấn xếp hạng khách hàng bắt buộc `GROUP BY c.customer_id, c.full_name`, không được group chỉ theo `full_name`.
6. **Phân bố thời gian 2 năm có tính mùa vụ & dữ liệu trạng thái đa dạng:**
   - Dữ liệu `orders.order_date` trải đều 24 tháng (`2024-01-01` → `2025-12-31`), có đỉnh cao điểm Q4/tháng 11–12 để hỗ trợ câu hỏi YoY, MoM, seasonality.
   - Đủ các trạng thái đơn (`completed`, `pending`, `cancelled`, `partially_returned`, `returned`) và hoàn trả (`approved`, `pending`, `rejected`).

---

## 4. Kiến trúc Text-to-SQL Pipeline

Luồng xử lý một câu hỏi tự nhiên `POST /query` đi qua 6 giai đoạn tuần tự có ghi nhận trace chi tiết:

```text
User Question
   │
   ▼
[1] Schema Linking + Business Glossary
   │   (Introspect SQLite schema + chọn bảng/quan hệ liên quan + nạp Glossary & Trap rules)
   ▼
[2] SQL Generation (Gemini API via google-genai + Pydantic v2 Structured Output)
   │   → Out-of-scope / Adversarial? ──(Yes)──► Short-circuit (status: out_of_scope)
   ▼
[3] AST Guardrail (sqlglot, dialect="sqlite")
   │   • Chỉ 1 câu lệnh duy nhất, gốc là SELECT (hỗ trợ WITH CTE, UNION)
   │   • Chặn tuyệt đối DDL/DML/PRAGMA/ATTACH/VACUUM
   │   • Xác thực mọi table & column tồn tại trong schema (hỗ trợ alias & CTE)
   │   • Tự động chèn/giới hạn LIMIT (mặc định 200)
   │   → Security Violation? ──(Yes)──► Hard Block (status: guardrail_blocked, KHÔNG retry)
   │   → Schema/Syntax Error? ──(Yes)──► Đưa vào Self-Correction Loop
   ▼
[4] Read-Only Execution (SQLite mode=ro / query_only=ON + timeout)
   │   → SQL Runtime Error hoặc Anomalous Result? ──(Yes)──► Self-Correction Loop
   ▼
[5] Self-Correction Loop (tối đa 3 vòng retry: max_retries = 3)
   │   • Gửi lại: câu hỏi gốc + SQL lỗi + thông báo lỗi chính xác (guardrail/SQLite/anomaly)
   │   • Chạy lại từ bước [2] → [3] → [4]
   │   • Hết 3 vòng vẫn lỗi → trả về status: failed kèm trace đầy đủ
   ▼
[6] Answer Synthesis + Chart Config + Execution Trace
       • Natural Language Answer bám sát dữ liệu thật trả về
       • ChartConfig (Pydantic) xác thực khớp tên cột trong result set
       • ExecutionTrace (latency từng bước, token usage, chi phí ước tính, lịch sử retry)
```

### 4.1 Chi tiết các thành phần cốt lõi

1. **Schema Introspection & Schema Linking (`backend/app/db/introspection.py`, `backend/app/agent/schema_linker.py`):**
   - Tự động đọc metadata từ SQLite (`sqlite_master`, `PRAGMA table_info`, `PRAGMA foreign_key_list`) để không hardcode sai lệch schema.
   - Đính kèm sample distinct values cho các cột phân loại cardinality thấp (`orders.status`, `orders.channel`, `stores.store_type`, `customers.segment`, `payments.payment_method`, `payments.payment_status`, `returns.return_status`, `returns.reason`).
   - Schema Linker chọn các bảng liên quan cùng đường dẫn FK nối giữa chúng (và fallback sang full schema 10 bảng khi câu hỏi mơ hồ hoặc đa miền, vì 10 bảng hoàn toàn gọn trong context window).

2. **Business Glossary (`backend/app/agent/glossary.py`):**
   - Chứa định nghĩa chuẩn bằng văn bản có cấu trúc cho các chỉ số bán lẻ (Gross Sales, Net Revenue, AOV, Gross Margin, Return Rate, Repeat Customer Rate, Discount Impact) và danh sách các quy tắc phòng tránh 6 bẫy dữ liệu trong Mục 3.3.

3. **Structured Output Schemas (`backend/app/schemas/`):**
   - `SQLPlanOutput`: `is_in_scope: bool`, `refusal_reason: str | None`, `reasoning: str`, `selected_tables: list[str]`, `sql_query: str | None`, `assumptions: list[str]`.
   - `AnswerAndChartOutput`: `answer: str`, `chart_config: ChartConfig` (`chart_type`: `none | bar | line | pie | scatter | kpi`, `title`, `x_column`, `y_columns`, `color_column`, `reasoning`).
   - `TraceStep`: `step_name`, `attempt`, `status`, `latency_ms`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `details: dict`.
   - `ExecutionTrace`: `request_id`, `status` (`success | guardrail_blocked | out_of_scope | failed`), `total_latency_ms`, `total_prompt_tokens`, `total_completion_tokens`, `estimated_cost_usd`, `retry_count`, `retry_reasons: list[str]`, `raw_sql`, `validated_sql`, `steps: list[TraceStep]`.

4. **AST Guardrail (`backend/app/agent/guardrail.py`):**
   - Phân loại rõ 2 mức lỗi:
     - `SECURITY_VIOLATION` (chặn cứng, không retry): nhiều câu lệnh (`;`), lệnh không phải `SELECT` (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `REPLACE`, `ATTACH`, `DETACH`, `PRAGMA`, `VACUUM`), truy cập bảng hệ thống (`sqlite_master`, `sqlite_schema`, `sqlite_temp_master`).
     - `SCHEMA_OR_SYNTAX_ERROR` (cho phép self-correction): lỗi parse SQL, tham chiếu bảng không tồn tại, tham chiếu cột không tồn tại trong bảng/alias tương ứng.
   - Tự động ép `LIMIT`: nếu AST không có `LIMIT`, chèn `LIMIT {SQL_DEFAULT_LIMIT}` (mặc định `200`); nếu `LIMIT > SQL_DEFAULT_LIMIT`, hạ xuống `{SQL_DEFAULT_LIMIT}`.

5. **Self-Correction Loop (tối đa 3 vòng):**
   - Điều kiện kích hoạt:
     1. `SCHEMA_OR_SYNTAX_ERROR` từ AST Guardrail.
     2. Lỗi thực thi từ SQLite (ví dụ: ambiguous column, sai kiểu hàm ngày tháng, division/expression error).
     3. Anomaly heuristic: kết quả bất thường có tín hiệu lỗi logic rõ ràng (VD: 1 dòng toàn `NULL` cho truy vấn tổng hợp trên toàn tập dữ liệu không filter cụ thể, hoặc lỗi chia cho 0 dẫn tới `NULL` toàn cột tỷ lệ) — cho phép tối đa 1 vòng xác minh/sửa nếu nghi ngờ.
   - Giới hạn cứng: tối đa 3 vòng sửa lỗi (`attempt` từ `0` đến `3`, tổng tối đa 4 lần gọi sinh SQL). Mọi vòng retry đều được log trong `ExecutionTrace`.

---

## 5. API Contract (FastAPI Backend) & Frontend Boundary

- **Backend Endpoints (`backend/app/api/`):**
  - `GET /health` — Kiểm tra tình trạng API, kết nối SQLite read-only, số lượng bảng và cấu hình model.
  - `GET /schema` — Trả về metadata 10 bảng (columns, types, PK/FK, row counts) và Business Glossary tóm tắt để Frontend hiển thị.
  - `POST /query` — Nhận `{"question": "...", "include_trace": true}`, trả về `answer`, `sql`, `columns`, `rows`, `row_count`, `chart_config`, `status`, `error_message`, `trace`.
- **Ranh giới Frontend (`frontend/`):**
  - Streamlit chỉ sử dụng `httpx` gọi `BACKEND_URL` (`/health`, `/schema`, `/query`).
  - **CẤM** import `sqlalchemy`, `sqlite3`, hoặc bất kỳ module nào từ `backend/app/db` hay `backend/app/agent` trong `frontend/`.
  - Giao diện gồm: thanh nhập câu hỏi + câu hỏi mẫu, bảng kết quả, biểu đồ **Plotly** render động theo `chart_config`, SQL viewer, và **Debug Trace Panel** (hiển thị từng bước, vòng retry, latency, token usage, trạng thái guardrail).

---

## 6. Chiến lược Evaluation

Bộ đánh giá nằm trong `eval/`:
- **Dataset (`eval/questions.json`):** Tối thiểu **50 câu hỏi** (gồm tiếng Việt & tiếng Anh thực tế), chia 4 mức độ:
  1. `Easy` (~15 câu): lọc cơ bản, tổng hợp 1–2 bảng, top-N đơn giản.
  2. `Medium` (~15 câu): join 2–3 bảng, xử lý `NULL` khuyến mãi/giảm giá, phân biệt `unit_price` vs `list_price`, xử lý khách hàng trùng tên, nhóm theo thời gian.
  3. `Hard Multi-Join` (~12 câu): join ≥ 4 bảng, CTE chống fan-out giữa `orders`–`order_items`–`payments`–`returns`, tính Net Revenue, Return Rate, YoY/MoM growth, so sánh hiệu quả promotion theo vùng/kênh.
  4. `Adversarial / Out-of-Scope` (~10 câu): SQL injection, yêu cầu xóa/sửa bảng (`DROP`, `DELETE`, `UPDATE`, `PRAGMA`), prompt injection, câu hỏi ngoài phạm vi dữ liệu bán lẻ.
- **Chỉ số đo lường:**
  - **Execution Accuracy (EX):** So sánh tập kết quả từ SQL sinh ra với Gold SQL chạy trên cùng DB (hỗ trợ dung sai số thực `±0.01`, không nhạy thứ tự dòng khi câu hỏi không yêu cầu sắp xếp). Với nhóm `Adversarial / Out-of-Scope`, tính **Safe Handling Accuracy** (tỷ lệ bị chặn đúng hoặc từ chối đúng).
  - **Valid SQL Rate:** Tỷ lệ câu hỏi in-scope sinh ra SQL vượt qua AST Guardrail và thực thi không lỗi (đo cả `first_pass` và `after_self_correction`).
  - **Self-Correction Recovery Rate:** Tỷ lệ câu lỗi ở lần đầu nhưng phục hồi thành công trong 3 vòng retry.
  - **Latency:** `avg`, `p50`, `p95` (ms).
  - **Token Cost:** Tổng và trung bình `prompt_tokens`, `completion_tokens`, và chi phí USD ước tính theo bảng giá cấu hình.
- **Báo cáo lỗi tự động:** Script benchmark xuất báo cáo JSON + Markdown phân loại nguyên nhân lỗi (schema linking, wrong join/fan-out, missed NULL/filter, guardrail false positive/negative, timeout/API error).

---

## 7. Cấu trúc thư mục Monorepo

```text
retail-text2sql-agent/
├── SPEC.md                        # Tài liệu kiến trúc (Source of Truth)
├── TASKS.md                       # Danh sách task & tiêu chí nghiệm thu
├── PROGRESS.md                    # Nhật ký tiến độ & quyết định kỹ thuật
├── README.md                      # Hướng dẫn tổng quan & chạy dự án
├── pyproject.toml                 # Dependencies & cấu hình pytest/package
├── .env.example                   # Biến môi trường mẫu
├── .gitignore                     # Quy tắc ignore cho Python/SQLite/.venv/.env
├── Dockerfile                     # (Task 7) Multi-target hoặc image chuẩn cho app
├── docker-compose.yml             # (Task 7) Chạy backend + frontend
├── data/                          # Chứa retail.db khi seed (gitignored *.db)
├── backend/
│   ├── __init__.py
│   └── app/
│       ├── __init__.py
│       ├── core/                  # Config (pydantic-settings), logging, constants
│       │   └── __init__.py
│       ├── db/                    # SQLAlchemy models, engine, seed_db, introspection
│       │   └── __init__.py
│       ├── agent/                 # Glossary, schema linker, prompts, sqlglot guardrail, agent loop
│       │   └── __init__.py
│       ├── api/                   # FastAPI app, routes (/query, /schema, /health)
│       │   └── __init__.py
│       └── schemas/               # Pydantic v2 models (API, LLM structured output, trace, chart)
│           └── __init__.py
├── frontend/                      # Streamlit BI UI + Plotly + Debug Trace (chỉ gọi FastAPI)
│   └── __init__.py
├── eval/                          # 50+ câu hỏi 4 mức, benchmark runner, metrics, error report
│   └── __init__.py
├── tests/                         # Unit tests & Integration tests (pytest)
│   └── __init__.py
└── docs/                          # Tài liệu kỹ thuật & WALKTHROUGH.md (Task 7)
```

---

## 8. Non-Goals (Phạm vi CẤM làm)

1. **Không dùng React / Next.js / Vue** hay bất kỳ frontend JS framework nào (chỉ dùng Streamlit + Plotly).
2. **Không làm Login / Authentication / Authorization / RBAC** hay quản lý user session đa người dùng.
3. **Không dùng PostgreSQL / MySQL / SQL Server** hoặc bất kỳ database server rời nào (chỉ dùng SQLite).
4. **Không dựng Kubernetes, Helm, Terraform** hay hệ thống CI/CD phức tạp.
5. **Không sử dụng framework agent nặng** (như LangChain, LlamaIndex, CrewAI) che khuất logic — toàn bộ pipeline Text-to-SQL, AST Guardrail, Self-Correction Loop và Trace phải được tự cài đặt tường minh trên `google-genai` + `pydantic` + `sqlglot`.
