"""Retail Business Glossary & SQL Trap Rules separated from dynamic schema introspection."""

from __future__ import annotations

from pydantic import BaseModel, Field


class GlossaryEntry(BaseModel):
    """A single domain metric definition or SQL trap rule."""

    key: str
    title: str
    definition: str
    sql_guidance: str
    keywords: tuple[str, ...] = Field(default_factory=tuple)
    always_include: bool = False


BUSINESS_GLOSSARY: tuple[GlossaryEntry, ...] = (
    GlossaryEntry(
        key="canonical_net_revenue",
        title="Canonical Net Revenue (Doanh thu ròng)",
        definition=(
            "Doanh thu ròng bắt buộc: (1) loại bỏ toàn bộ đơn có orders.status = 'cancelled', "
            "(2) tính tiền hàng bằng order_items.unit_price (KHÔNG dùng products.list_price), "
            "(3) xử lý NULL bằng COALESCE(..., 0) cho order_items.line_discount và orders.order_discount_amount, "
            "(4) chỉ trừ returns.refund_amount của các bản ghi có returns.return_status = 'approved' "
            "(KHÔNG trừ 'pending' hoặc 'rejected')."
        ),
        sql_guidance=(
            "WITH order_items_agg AS (\n"
            "    SELECT order_id, SUM(quantity * unit_price - COALESCE(line_discount, 0)) AS items_net\n"
            "    FROM order_items GROUP BY order_id\n"
            "),\n"
            "approved_returns_agg AS (\n"
            "    SELECT order_id, SUM(refund_amount) AS approved_refund\n"
            "    FROM returns WHERE return_status = 'approved' GROUP BY order_id\n"
            ")\n"
            "SELECT ROUND(\n"
            "    SUM(oia.items_net - COALESCE(o.order_discount_amount, 0))\n"
            "    - COALESCE(SUM(ar.approved_refund), 0), 2\n"
            ") AS net_revenue\n"
            "FROM orders o\n"
            "JOIN order_items_agg oia ON oia.order_id = o.order_id\n"
            "LEFT JOIN approved_returns_agg ar ON ar.order_id = o.order_id\n"
            "WHERE o.status != 'cancelled'"
        ),
        keywords=(
            "doanh thu",
            "doanh số",
            "revenue",
            "net revenue",
            "sales",
            "net sales",
            "tổng bán",
            "aov",
        ),
        always_include=True,
    ),
    GlossaryEntry(
        key="anti_fan_out",
        title="Anti Fan-Out / Chống Double Counting (order_items, payments, returns)",
        definition=(
            "Một đơn hàng (orders) có thể có nhiều dòng order_items, nhiều giao dịch payments "
            "(split payment hoặc failed + captured), và nhiều dòng returns. Nối phẳng trực tiếp "
            "orders với 2 bảng con trở lên sẽ nhân bản số tiền (join fan-out) và lặp orders.order_discount_amount."
        ),
        sql_guidance=(
            "Luôn tổng hợp (GROUP BY order_id) từng bảng con (order_items, payments, returns) "
            "trong CTE hoặc subquery riêng trước khi JOIN với bảng orders."
        ),
        keywords=(
            "payment",
            "thanh toán",
            "return",
            "hoàn trả",
            "refund",
            "discount",
            "giảm giá",
            "revenue",
            "doanh thu",
        ),
        always_include=True,
    ),
    GlossaryEntry(
        key="null_promotions_and_discounts",
        title="Xử lý NULL ở promotion_id, order_discount_amount và line_discount",
        definition=(
            "~65% đơn hàng không áp mã khuyến mãi (promotion_id IS NULL và order_discount_amount IS NULL) "
            "và ~68% dòng hàng có line_discount IS NULL."
        ),
        sql_guidance=(
            "Luôn dùng LEFT JOIN promotions ON o.promotion_id = p.promotion_id (chỉ dùng INNER JOIN "
            "khi câu hỏi yêu cầu riêng đơn có khuyến mãi). Luôn bọc COALESCE(order_discount_amount, 0) "
            "và COALESCE(line_discount, 0) trong mọi phép cộng/trừ."
        ),
        keywords=(
            "promotion",
            "promo",
            "khuyến mãi",
            "mã giảm giá",
            "voucher",
            "discount",
            "giảm giá",
            "chiết khấu",
        ),
        always_include=False,
    ),
    GlossaryEntry(
        key="historical_unit_price",
        title="Giá bán lịch sử (order_items.unit_price) vs Giá niêm yết (products.list_price)",
        definition=(
            "~42% dòng order_items có giá bán thực tế unit_price khác với products.list_price hiện hành "
            "do biến động giá theo thời điểm và markdown."
        ),
        sql_guidance=(
            "Mọi tính toán doanh thu/giá trị bán phải dùng order_items.unit_price. "
            "Chỉ dùng products.list_price khi so sánh giá niêm yết hiện tại hoặc mức chênh lệch giá."
        ),
        keywords=(
            "price",
            "giá",
            "unit_price",
            "list_price",
            "markdown",
            "sản phẩm",
            "product",
            "doanh thu",
            "revenue",
        ),
        always_include=False,
    ),
    GlossaryEntry(
        key="duplicate_customer_names",
        title="Khách hàng trùng họ tên (Duplicate Customer Names)",
        definition=(
            "Có nhiều khách hàng khác nhau (khác customer_id và email) nhưng trùng hệt customers.full_name."
        ),
        sql_guidance=(
            "Khi tổng hợp hoặc xếp hạng theo khách hàng, BẮT BUỘC GROUP BY c.customer_id, c.full_name "
            "(tuyệt đối không GROUP BY chỉ theo c.full_name)."
        ),
        keywords=(
            "customer",
            "khách hàng",
            "khách",
            "người mua",
            "top khách",
            "vip",
            "segment",
            "hạng",
            "full_name",
        ),
        always_include=False,
    ),
    GlossaryEntry(
        key="gross_sales_and_aov",
        title="Gross Sales (GMV) và Average Order Value (AOV)",
        definition=(
            "Gross Sales (GMV) = SUM(oi.quantity * oi.unit_price) trên các đơn không hủy (orders.status != 'cancelled'). "
            "AOV = Net Revenue / COUNT(DISTINCT o.order_id) trên các đơn không hủy."
        ),
        sql_guidance=(
            "Tránh chia cho 0 bằng NULLIF(COUNT(DISTINCT o.order_id), 0) và luôn lọc o.status != 'cancelled'."
        ),
        keywords=("gross", "gmv", "aov", "trung bình", "average order", "giá trị đơn"),
        always_include=False,
    ),
    GlossaryEntry(
        key="return_rate",
        title="Tỷ lệ hoàn trả (Return Rate)",
        definition=(
            "Chỉ tính các yêu cầu hoàn trả đã duyệt (returns.return_status = 'approved'). "
            "Tỷ lệ hoàn theo đơn = COUNT(DISTINCT approved_return_orders) * 100.0 / NULLIF(COUNT(DISTINCT non_cancelled_orders), 0). "
            "Tỷ lệ hoàn theo giá trị = SUM(approved_refund) * 100.0 / NULLIF(SUM(non_cancelled_net_sales_before_returns), 0)."
        ),
        sql_guidance=(
            "Nhân 100.0 (float) trước khi chia để tránh phép chia số nguyên (integer division) trong SQLite."
        ),
        keywords=("return", "trả hàng", "hoàn trả", "hoàn tiền", "refund", "tỷ lệ hoàn", "return rate"),
        always_include=False,
    ),
    GlossaryEntry(
        key="gross_profit_and_margin",
        title="Lợi nhuận gộp (Gross Profit) & Biên lợi nhuận (Gross Margin)",
        definition=(
            "Giá vốn (COGS) dòng hàng = oi.quantity * p.unit_cost trên đơn không hủy; "
            "nếu xét lợi nhuận gộp ròng sau hoàn trả, trừ phần doanh thu hoàn đã duyệt và phần giá vốn hàng trả lại."
        ),
        sql_guidance=(
            "JOIN products p ON p.product_id = oi.product_id, lọc o.status != 'cancelled', "
            "và nhân 100.0 trước khi chia tính phần trăm biên lợi nhuận."
        ),
        keywords=("profit", "margin", "lợi nhuận", "biên lợi nhuận", "giá vốn", "cogs", "unit_cost"),
        always_include=False,
    ),
    GlossaryEntry(
        key="split_payments",
        title="Thanh toán tách nhiều lần (Split Payments & Payment Status)",
        definition=(
            "~18% đơn hàng có từ 2 bản ghi payments trở lên (ví dụ gift_card + credit_card hoặc 1 lần failed rồi mới captured)."
        ),
        sql_guidance=(
            "Khi tính tổng tiền thu thực tế theo phương thức thanh toán, lọc payments.payment_status = 'captured' "
            "và không nối thẳng với order_items trong cùng phép SUM."
        ),
        keywords=(
            "payment",
            "thanh toán",
            "phương thức",
            "gift_card",
            "credit_card",
            "e_wallet",
            "cash",
            "failed",
            "captured",
            "split",
        ),
        always_include=False,
    ),
)


def get_glossary_entries(
    question: str | None = None,
    *,
    include_all: bool = False,
) -> list[GlossaryEntry]:
    """Select relevant glossary entries for a question (or all entries if requested)."""
    if include_all or not question or not question.strip():
        return list(BUSINESS_GLOSSARY)

    normalized = question.lower()
    selected: list[GlossaryEntry] = []
    for entry in BUSINESS_GLOSSARY:
        if entry.always_include or any(kw in normalized for kw in entry.keywords):
            selected.append(entry)
    return selected


def format_glossary_for_prompt(
    question: str | None = None,
    *,
    include_all: bool = False,
) -> str:
    """Format selected business glossary entries cleanly for LLM prompt injection."""
    entries = get_glossary_entries(question=question, include_all=include_all)
    lines: list[str] = ["### Retail Business Glossary & Mandatory SQL Rules"]
    for idx, entry in enumerate(entries, start=1):
        lines.append(f"\n{idx}. **{entry.title}**")
        lines.append(f"   - Rule: {entry.definition}")
        lines.append(f"   - SQL Guidance:\n```sql\n{entry.sql_guidance}\n```")
    return "\n".join(lines)
