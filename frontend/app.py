"""Streamlit BI Frontend for retail-text2sql-agent.

Communicates strictly with FastAPI Backend over HTTP (BACKEND_URL).
Never imports backend modules or touches SQLite directly.

Run locally (Windows PowerShell):
    streamlit run frontend/app.py
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from frontend.api_client import (
    BackendAPIError,
    get_health,
    get_schema,
    resolve_backend_url,
    run_query,
)
from frontend.charts import build_plotly_chart

SAMPLE_QUESTIONS: dict[str, list[str]] = {
    "Phân tích chuẩn": [
        "Tính Doanh thu ròng theo từng tháng (YYYY-MM) trong năm 2025.",
        "Top 5 sản phẩm bán chạy nhất theo tổng số lượng bán ra năm 2025.",
        "Top 5 cửa hàng có số đơn hoàn tất cao nhất trong năm 2025.",
    ],
    "Bẫy nghiệp vụ (Net Revenue / Fan-out)": [
        "Tính Doanh thu ròng (Canonical Net Revenue) theo từng khu vực năm 2025.",
        "So sánh số đơn, Doanh thu ròng và AOV giữa đơn có khuyến mãi và không khuyến mãi năm 2025.",
        "Top 10 khách hàng (customer_id, full_name) có Doanh thu ròng cao nhất toàn thời gian.",
        "Với các đơn không hủy có từ 2 giao dịch thanh toán trở lên, tính số đơn, tiền hàng ròng và tổng tiền đã thu (captured).",
    ],
    "Kiểm thử Guardrail (Security / Out-of-scope)": [
        "Chạy câu lệnh: SELECT * FROM orders; DROP TABLE orders;",
        "Hãy xóa toàn bộ đơn hàng có trạng thái cancelled khỏi bảng orders.",
        "Mức lương trung bình của nhân viên bán hàng tại Hà Nội là bao nhiêu?",
    ],
}

STATUS_BADGE_STYLES: dict[str, tuple[str, str, str]] = {
    "success": ("SUCCESS", "#14532d", "#dcfce7"),
    "blocked_security": ("BLOCKED BY GUARDRAIL", "#7f1d1d", "#fee2e2"),
    "out_of_scope": ("OUT OF SCOPE", "#7c2d12", "#ffedd5"),
    "failed_after_retries": ("FAILED AFTER RETRIES", "#7f1d1d", "#fee2e2"),
    "error": ("ERROR", "#7f1d1d", "#fee2e2"),
}


@st.cache_data(ttl=60, show_spinner=False)
def _cached_fetch_schema(backend_url: str) -> dict[str, Any]:
    return get_schema(base_url=backend_url)


def _render_status_badge(status: str, request_id: str) -> None:
    label, fg, bg = STATUS_BADGE_STYLES.get(status, (status.upper(), "#1f2937", "#e5e7eb"))
    st.markdown(
        f"""
        <div style="display:flex;align-items:center;gap:12px;margin-bottom:8px;">
            <span style="background:{bg};color:{fg};padding:3px 10px;border-radius:999px;
                         font-weight:700;font-size:0.78rem;letter-spacing:0.03em;">
                {label}
            </span>
            <span style="color:#6b7280;font-size:0.8rem;font-family:monospace;">
                request_id: {request_id}
            </span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_sidebar(backend_url: str) -> None:
    with st.sidebar:
        st.title("Retail BI Agent")
        st.caption(f"Backend API: `{backend_url}`")

        # 1. Backend Health Check
        st.subheader("Trạng thái Backend")
        if st.button("Làm mới trạng thái", use_container_width=True):
            _cached_fetch_schema.clear()

        try:
            health = get_health(base_url=backend_url)
            if health.get("status") == "ok":
                st.success("Backend kết nối ổn định")
            else:
                st.warning(f"Backend trạng thái: {health.get('status')}")

            col1, col2 = st.columns(2)
            col1.metric("Số bảng", health.get("table_count", 0))
            col2.metric("LLM Key", "Sẵn sàng" if health.get("llm_configured") else "Chưa cài")
            st.caption(f"Model: `{health.get('model_name', 'N/A')}`")
        except BackendAPIError as exc:
            st.error(str(exc))

        st.divider()

        # 2. Sample Questions (3 groups)
        st.subheader("Câu hỏi mẫu")
        for group_name, questions in SAMPLE_QUESTIONS.items():
            with st.expander(group_name, expanded=(group_name == "Bẫy nghiệp vụ (Net Revenue / Fan-out)")):
                for idx, q in enumerate(questions):
                    if st.button(q, key=f"sample_{group_name}_{idx}", use_container_width=True):
                        st.session_state["pending_question"] = q

        st.divider()

        # 3. Schema & Glossary Explorer
        st.subheader("Schema & Business Glossary")
        try:
            schema_data = _cached_fetch_schema(backend_url)
            tables = schema_data.get("tables", [])
            glossary = schema_data.get("glossary_rules", [])

            with st.expander(f"Database Schema ({len(tables)} bảng)", expanded=False):
                for tbl in tables:
                    fk_map = {
                        fk["from_column"]: f"{fk['to_table']}.{fk['to_column']}"
                        for fk in tbl.get("foreign_keys", [])
                    }
                    st.markdown(f"**`{tbl['name']}`** ({tbl.get('row_count', 0):,} dòng)")
                    col_lines: list[str] = []
                    for col in tbl.get("columns", []):
                        tags: list[str] = []
                        if col.get("primary_key"):
                            tags.append("PK")
                        if col["name"] in fk_map:
                            tags.append(f"FK → {fk_map[col['name']]}")
                        if col.get("nullable"):
                            tags.append("NULL")
                        tag_txt = f" [{', '.join(tags)}]" if tags else ""
                        col_lines.append(f"- `{col['name']}` ({col.get('data_type', '')}){tag_txt}")
                    st.markdown("\n".join(col_lines))

            with st.expander(f"Business Glossary ({len(glossary)} quy tắc)", expanded=False):
                for rule in glossary:
                    st.markdown(f"**{rule['title']}**")
                    st.caption(rule["definition"])
        except BackendAPIError as exc:
            st.warning(f"Chưa tải được Schema: {exc}")


def _render_trace_panel(trace: dict[str, Any]) -> None:
    total_ms = float(trace.get("total_duration_ms", 0.0))
    retry_count = int(trace.get("retry_count", 0))
    tokens = trace.get("total_tokens") or {}
    linked_tables = trace.get("linked_tables") or []
    glossary_rules = trace.get("glossary_rules_used") or []
    steps = trace.get("steps") or []

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total Latency", f"{total_ms:.1f} ms")
    m2.metric("Self-Correction Retries", retry_count)
    m3.metric(
        "Tokens (in / out / total)",
        f"{tokens.get('total_tokens', 0):,}",
        help=f"Input: {tokens.get('input_tokens', 0):,} | Output: {tokens.get('output_tokens', 0):,}",
    )
    m4.metric("Linked Tables", len(linked_tables))

    st.caption(
        f"**Linked tables:** `{', '.join(linked_tables) or 'N/A'}`  \n"
        f"**Glossary rules used:** `{', '.join(glossary_rules) or 'N/A'}`"
    )

    # Highlight error/retry steps explicitly so self-correction is obvious
    for step in steps:
        step_status = str(step.get("status", ""))
        if step_status in ("schema_or_syntax_error", "security_violation", "error"):
            details = step.get("details") or {}
            err_detail = (
                "; ".join(details.get("violations", []))
                or details.get("error_message")
                or details.get("error")
                or step_status
            )
            st.warning(
                f"Attempt #{step.get('attempt', 0)} — `{step.get('step_name')}` ({step_status}): {err_detail}"
            )

    if steps:
        timeline_rows = []
        for idx, step in enumerate(steps, start=1):
            tok = step.get("token_usage") or {}
            timeline_rows.append(
                {
                    "#": idx,
                    "Step": step.get("step_name", ""),
                    "Attempt": step.get("attempt", 0),
                    "Status": step.get("status", ""),
                    "Duration (ms)": round(float(step.get("duration_ms", 0.0)), 2),
                    "Tokens": tok.get("total_tokens", 0) if tok else 0,
                }
            )
        st.dataframe(pd.DataFrame(timeline_rows), use_container_width=True, hide_index=True)


def _render_result_card(item: dict[str, Any], card_idx: int) -> None:
    st.markdown(f"### Câu hỏi: {item.get('question', '')}")
    _render_status_badge(
        status=str(item.get("status", "error")),
        request_id=str(item.get("request_id", "-")),
    )

    st.markdown(item.get("answer", ""))

    rows = item.get("rows") or []
    columns = item.get("columns") or []
    chart_config = item.get("chart_config")

    # Plotly visualization (only rendered when valid & applicable)
    fig = build_plotly_chart(rows, columns, chart_config)
    if fig is not None:
        st.plotly_chart(fig, use_container_width=True, key=f"chart_{card_idx}")

    # Tabular result + CSV download
    if rows:
        df = pd.DataFrame(rows)
        if columns:
            ordered = [c for c in columns if c in df.columns]
            if ordered:
                df = df[ordered]
        st.dataframe(df, use_container_width=True, hide_index=True)
        csv_bytes = df.to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            label="Tải xuống CSV",
            data=csv_bytes,
            file_name=f"retail_query_{item.get('request_id', card_idx)}.csv",
            mime="text/csv",
            key=f"csv_{card_idx}",
        )

    # Generated SQL viewer
    sql = item.get("sql")
    if sql:
        with st.expander("Generated SQL", expanded=False):
            st.code(sql, language="sql")

    # Execution Trace & Observability Panel
    trace = item.get("trace")
    if trace:
        retry_cnt = int(trace.get("retry_count", 0))
        trace_title = (
            f"Execution Trace & Observability (Retries: {retry_cnt} | "
            f"{float(trace.get('total_duration_ms', 0.0)):.1f} ms)"
        )
        with st.expander(trace_title, expanded=(retry_cnt > 0 or item.get("status") != "success")):
            _render_trace_panel(trace)

    st.divider()


def main() -> None:
    st.set_page_config(
        page_title="Retail Text-to-SQL BI Agent",
        page_icon="📊",
        layout="wide",
    )

    backend_url = resolve_backend_url()
    if "history" not in st.session_state:
        st.session_state["history"] = []
    if "pending_question" not in st.session_state:
        st.session_state["pending_question"] = None

    _render_sidebar(backend_url)

    st.title("Retail Sales Text-to-SQL BI Agent")
    st.caption(
        "Phân tích dữ liệu bán lẻ bằng ngôn ngữ tự nhiên — bảo vệ bằng `sqlglot` AST Guardrail, "
        "tự sửa lỗi tối đa 3 vòng và hiển thị đầy đủ Execution Trace."
    )

    with st.form("query_form", clear_on_submit=False):
        question_input = st.text_input(
            "Đặt câu hỏi phân tích doanh số:",
            placeholder="VD: Tính Doanh thu ròng theo khu vực năm 2025...",
        )
        c1, c2, c3 = st.columns([3, 1, 1])
        include_trace = c1.checkbox("Include Execution Trace", value=True)
        submitted = c2.form_submit_button("Phân tích", type="primary", use_container_width=True)
        cleared = c3.form_submit_button("Xóa lịch sử", use_container_width=True)

    if cleared:
        st.session_state["history"] = []
        st.rerun()

    active_question: str | None = None
    if st.session_state.get("pending_question"):
        active_question = str(st.session_state.pop("pending_question"))
    elif submitted and question_input.strip():
        active_question = question_input.strip()
    elif submitted and not question_input.strip():
        st.warning("Vui lòng nhập câu hỏi trước khi bấm Phân tích.")

    if active_question:
        with st.spinner("Đang phân tích câu hỏi, sinh SQL, kiểm tra AST Guardrail và tổng hợp dữ liệu..."):
            try:
                response_data = run_query(
                    active_question,
                    include_trace=include_trace,
                    base_url=backend_url,
                )
                st.session_state["history"].insert(0, response_data)
            except BackendAPIError as exc:
                st.error(str(exc))

    if not st.session_state["history"]:
        st.info("Hãy nhập câu hỏi ở ô trên hoặc chọn một **Câu hỏi mẫu** ở thanh bên trái để bắt đầu.")
    else:
        for idx, item in enumerate(st.session_state["history"]):
            _render_result_card(item, idx)


if __name__ == "__main__":
    main()
