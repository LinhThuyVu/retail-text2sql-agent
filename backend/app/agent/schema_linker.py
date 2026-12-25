"""FK-graph based Schema Linking to select relevant tables and bridge joins."""

from __future__ import annotations

import re
from collections import deque

from pydantic import BaseModel, Field

from backend.app.db.introspection import DatabaseSchema, ForeignKeyInfo

# Bilingual (Vietnamese + English) business keyword hints mapped to candidate table names.
# Only tables actually present in the introspected DatabaseSchema are ever selected.
DOMAIN_KEYWORD_HINTS: dict[str, tuple[str, ...]] = {
    "regions": ("region", "regions", "khu vực", "miền", "vùng", "north", "south", "central", "mekong"),
    "stores": ("store", "stores", "cửa hàng", "chi nhánh", "shop", "flagship", "mall", "street"),
    "customers": ("customer", "customers", "khách hàng", "khách", "người mua", "segment", "vip", "gold", "silver", "hạng thành viên"),
    "categories": ("category", "categories", "danh mục", "ngành hàng", "department", "phân loại"),
    "products": ("product", "products", "sản phẩm", "mặt hàng", "sku", "brand", "thương hiệu", "giá niêm yết", "list_price", "unit_cost", "margin", "lợi nhuận"),
    "promotions": ("promotion", "promotions", "promo", "khuyến mãi", "mã giảm giá", "voucher", "campaign", "chiến dịch"),
    "orders": ("order", "orders", "đơn hàng", "đơn", "kênh", "channel", "in_store", "web", "app", "cancelled", "hủy", "aov", "shipping"),
    "order_items": ("order_item", "order_items", "doanh thu", "revenue", "sales", "gmv", "bán chạy", "số lượng", "quantity", "unit_price", "line_discount", "bestseller", "top sản phẩm"),
    "payments": ("payment", "payments", "thanh toán", "trả tiền", "payment_method", "gift_card", "credit_card", "e_wallet", "cash", "split payment", "chuyển khoản"),
    "returns": ("return", "returns", "trả hàng", "hoàn trả", "hoàn tiền", "refund", "doanh thu ròng", "net revenue", "damaged", "defective"),
}


class SchemaLinkResult(BaseModel):
    """Output of FK-graph Schema Linking."""

    seed_tables: list[str] = Field(default_factory=list)
    bridge_tables: list[str] = Field(default_factory=list)
    linked_tables: list[str] = Field(default_factory=list)
    join_paths: list[ForeignKeyInfo] = Field(default_factory=list)
    used_fallback_full_schema: bool = False


def build_fk_adjacency(schema: DatabaseSchema) -> dict[str, list[tuple[str, ForeignKeyInfo]]]:
    """Build an undirected adjacency graph of tables connected by foreign keys."""
    adjacency: dict[str, list[tuple[str, ForeignKeyInfo]]] = {
        table_name: [] for table_name in schema.tables
    }
    for fk in schema.foreign_keys:
        if fk.from_table == fk.to_table:
            # Self-reference (e.g. categories.parent_category_id) does not bridge distinct tables
            continue
        if fk.from_table in adjacency and fk.to_table in adjacency:
            adjacency[fk.from_table].append((fk.to_table, fk))
            adjacency[fk.to_table].append((fk.from_table, fk))
    # Sort neighbor lists deterministically for reproducible BFS paths
    for neighbors in adjacency.values():
        neighbors.sort(key=lambda item: (item[0], item[1].from_table, item[1].from_column))
    return adjacency


def _shortest_path_to_group(
    adjacency: dict[str, list[tuple[str, ForeignKeyInfo]]],
    sources: set[str],
    target: str,
) -> tuple[list[str], list[ForeignKeyInfo]] | None:
    """Find shortest path (nodes, fk edges) from any node in `sources` to `target` via BFS."""
    if target in sources:
        return [target], []

    queue: deque[str] = deque(sorted(sources))
    parent_node: dict[str, str | None] = {src: None for src in sources}
    parent_edge: dict[str, ForeignKeyInfo | None] = {src: None for src in sources}

    while queue:
        curr = queue.popleft()
        for neighbor, fk_edge in adjacency.get(curr, []):
            if neighbor in parent_node:
                continue
            parent_node[neighbor] = curr
            parent_edge[neighbor] = fk_edge
            if neighbor == target:
                nodes: list[str] = []
                edges: list[ForeignKeyInfo] = []
                walk: str | None = target
                while walk is not None:
                    nodes.append(walk)
                    edge = parent_edge[walk]
                    if edge is not None:
                        edges.append(edge)
                    walk = parent_node[walk]
                nodes.reverse()
                edges.reverse()
                return nodes, edges
            queue.append(neighbor)

    return None


def find_join_closure(
    schema: DatabaseSchema,
    candidate_tables: list[str] | set[str],
) -> SchemaLinkResult:
    """Expand candidate tables with minimum bridge tables along the FK graph for valid JOINs."""
    # Resolve candidate names case-insensitively against introspected schema
    canonical_map = {name.lower(): name for name in schema.tables}
    seed_ordered: list[str] = []
    seen_seeds: set[str] = set()
    for raw_name in candidate_tables:
        canonical = canonical_map.get(raw_name.lower())
        if canonical and canonical not in seen_seeds:
            seed_ordered.append(canonical)
            seen_seeds.add(canonical)

    if not seed_ordered:
        return SchemaLinkResult()

    adjacency = build_fk_adjacency(schema)
    connected: set[str] = {seed_ordered[0]}
    collected_edges: list[ForeignKeyInfo] = []
    seen_edge_keys: set[tuple[str, str, str, str]] = set()

    for target in seed_ordered[1:]:
        result = _shortest_path_to_group(adjacency, connected, target)
        if result is None:
            # Disconnected component in schema: still include target table
            connected.add(target)
            continue
        path_nodes, path_edges = result
        connected.update(path_nodes)
        for edge in path_edges:
            key = (edge.from_table, edge.from_column, edge.to_table, edge.to_column)
            if key not in seen_edge_keys:
                seen_edge_keys.add(key)
                collected_edges.append(edge)

    # Also include any direct FK edges among the linked tables (including self-FKs)
    for fk in schema.foreign_keys:
        if fk.from_table in connected and fk.to_table in connected:
            key = (fk.from_table, fk.from_column, fk.to_table, fk.to_column)
            if key not in seen_edge_keys:
                seen_edge_keys.add(key)
                collected_edges.append(fk)

    bridge_tables = sorted(connected - seen_seeds)
    linked_tables = sorted(connected)

    return SchemaLinkResult(
        seed_tables=sorted(seen_seeds),
        bridge_tables=bridge_tables,
        linked_tables=linked_tables,
        join_paths=collected_edges,
        used_fallback_full_schema=False,
    )


def _contains_keyword(normalized_text: str, keyword: str) -> bool:
    """Match keyword using word boundaries for ASCII identifiers and substring for phrases."""
    kw = keyword.lower().strip()
    if not kw:
        return False
    if kw.isascii() and " " not in kw and "_" not in kw:
        return re.search(rf"\b{re.escape(kw)}\b", normalized_text) is not None
    return kw in normalized_text


def link_schema_for_question(
    question: str,
    schema: DatabaseSchema,
    *,
    fallback_to_full: bool = True,
) -> SchemaLinkResult:
    """Identify candidate tables for a natural language question and connect them via FK graph."""
    normalized = question.lower().strip()
    matched_tables: set[str] = set()

    # 1. Dynamic matching against actual introspected table names, column names, and sample values
    for table_name, table_info in schema.tables.items():
        if _contains_keyword(normalized, table_name):
            matched_tables.add(table_name)
            continue
        for col in table_info.columns:
            if len(col.name) >= 4 and _contains_keyword(normalized, col.name):
                matched_tables.add(table_name)
                break
            for sample in col.sample_values:
                if len(sample) >= 3 and _contains_keyword(normalized, sample):
                    matched_tables.add(table_name)
                    break
            if table_name in matched_tables:
                break

    # 2. Domain keyword hints (only for tables present in this schema)
    for table_name, keywords in DOMAIN_KEYWORD_HINTS.items():
        if table_name not in schema.tables:
            continue
        if any(_contains_keyword(normalized, kw) for kw in keywords):
            matched_tables.add(table_name)

    # Net revenue / revenue questions always need orders + order_items + returns when present
    if any(
        _contains_keyword(normalized, term)
        for term in ("doanh thu", "revenue", "net revenue", "doanh số", "sales")
    ):
        for rev_tbl in ("orders", "order_items", "returns"):
            if rev_tbl in schema.tables:
                matched_tables.add(rev_tbl)

    if not matched_tables:
        if fallback_to_full:
            all_tables = schema.table_names
            return SchemaLinkResult(
                seed_tables=[],
                bridge_tables=[],
                linked_tables=all_tables,
                join_paths=list(schema.foreign_keys),
                used_fallback_full_schema=True,
            )
        return SchemaLinkResult()

    return find_join_closure(schema, matched_tables)
