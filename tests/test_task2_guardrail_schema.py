"""Unit tests for Task 2: Dynamic Schema Introspection, Schema Linking, Glossary, and AST Guardrail."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from backend.app.agent.glossary import (
    BUSINESS_GLOSSARY,
    format_glossary_for_prompt,
    get_glossary_entries,
)
from backend.app.agent.guardrail import GuardrailResult, SQLGuardrail
from backend.app.agent.schema_linker import find_join_closure, link_schema_for_question
from backend.app.db.introspection import DatabaseSchema, introspect_sqlite_schema
from backend.app.db.models import ALL_TABLE_NAMES
from backend.app.db.seed_db import seed_database
from backend.app.db.session import create_sqlite_engine


@pytest.fixture(scope="module")
def retail_db_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Create a fast seeded SQLite DB for Task 2 tests."""
    db_file = tmp_path_factory.mktemp("task2_db") / "retail_task2.db"
    url = f"sqlite:///{db_file.as_posix()}"
    seed_database(database_url=url, reset=True, seed=42, num_orders=1_000)
    return url


@pytest.fixture(scope="module")
def retail_schema(retail_db_url: str) -> DatabaseSchema:
    engine = create_sqlite_engine(retail_db_url, read_only=True)
    try:
        return introspect_sqlite_schema(engine)
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def guardrail(retail_schema: DatabaseSchema) -> SQLGuardrail:
    return SQLGuardrail(retail_schema, max_limit=200)


# ---------------------------------------------------------------------------
# 1. Dynamic Schema Introspection Tests
# ---------------------------------------------------------------------------


def test_introspect_retail_schema_tables_fks_and_samples(retail_schema: DatabaseSchema) -> None:
    assert set(retail_schema.table_names) == set(ALL_TABLE_NAMES)
    assert len(retail_schema.tables) == 10

    # Verify key foreign keys were read dynamically
    fk_pairs = {(fk.from_table, fk.from_column, fk.to_table, fk.to_column) for fk in retail_schema.foreign_keys}
    expected_fks = {
        ("stores", "region_id", "regions", "region_id"),
        ("categories", "parent_category_id", "categories", "category_id"),
        ("products", "category_id", "categories", "category_id"),
        ("orders", "customer_id", "customers", "customer_id"),
        ("orders", "store_id", "stores", "store_id"),
        ("orders", "promotion_id", "promotions", "promotion_id"),
        ("order_items", "order_id", "orders", "order_id"),
        ("order_items", "product_id", "products", "product_id"),
        ("payments", "order_id", "orders", "order_id"),
        ("returns", "order_id", "orders", "order_id"),
        ("returns", "order_item_id", "order_items", "order_item_id"),
    }
    assert expected_fks.issubset(fk_pairs)

    # Verify categorical sample values were captured dynamically
    orders_cols = {c.name: c for c in retail_schema.tables["orders"].columns}
    assert set(orders_cols["status"].sample_values) == {
        "cancelled",
        "completed",
        "partially_returned",
        "pending",
        "returned",
    }
    assert set(orders_cols["channel"].sample_values) == {"app", "in_store", "web"}

    payment_cols = {c.name: c for c in retail_schema.tables["payments"].columns}
    assert "gift_card" in payment_cols["payment_method"].sample_values
    assert "captured" in payment_cols["payment_status"].sample_values

    customer_cols = {c.name: c for c in retail_schema.tables["customers"].columns}
    assert set(customer_cols["segment"].sample_values) == {"gold", "silver", "standard", "vip"}
    # High-cardinality PII columns must NOT have sample values leaked
    assert customer_cols["email"].sample_values == []
    assert customer_cols["full_name"].sample_values == []


def test_introspection_is_db_agnostic_on_custom_sqlite(tmp_path: Path) -> None:
    """Prove introspection works on an arbitrary non-retail SQLite DB with zero hardcoding."""
    custom_db = tmp_path / "library.db"
    engine = create_sqlite_engine(f"sqlite:///{custom_db.as_posix()}")
    try:
        with engine.begin() as conn:
            conn.execute(
                text("CREATE TABLE authors (author_id INTEGER PRIMARY KEY, country TEXT NOT NULL)")
            )
            conn.execute(
                text(
                    "CREATE TABLE books ("
                    "book_id INTEGER PRIMARY KEY, "
                    "author_id INTEGER NOT NULL REFERENCES authors(author_id), "
                    "genre TEXT NOT NULL)"
                )
            )
            conn.execute(text("INSERT INTO authors VALUES (1, 'VN'), (2, 'JP')"))
            conn.execute(text("INSERT INTO books VALUES (10, 1, 'sci-fi'), (11, 2, 'history')"))

        schema = introspect_sqlite_schema(engine)
        assert schema.table_names == ["authors", "books"]
        assert len(schema.foreign_keys) == 1
        assert schema.foreign_keys[0].to_table == "authors"
        book_genre = {c.name: c for c in schema.tables["books"].columns}["genre"]
        assert book_genre.sample_values == ["history", "sci-fi"]
    finally:
        engine.dispose()


def test_schema_prompt_formatting_markdown_and_ddl(retail_schema: DatabaseSchema) -> None:
    md_text = retail_schema.format_for_prompt(selected_tables=["regions", "stores"], style="markdown")
    assert "Table `regions`" in md_text
    assert "Table `stores`" in md_text
    assert "`stores.region_id` = `regions.region_id`" in md_text
    assert "'flagship'" in md_text

    ddl_text = retail_schema.format_for_prompt(selected_tables=["regions", "stores"], style="ddl")
    assert "CREATE TABLE regions" in ddl_text
    assert "CREATE TABLE stores" in ddl_text
    assert "FOREIGN KEY (region_id) REFERENCES regions(region_id)" in ddl_text


# ---------------------------------------------------------------------------
# 2. FK-Graph Schema Linking Tests
# ---------------------------------------------------------------------------


def test_schema_linking_finds_shortest_bridge_tables(retail_schema: DatabaseSchema) -> None:
    # regions <-> order_items must automatically pull in bridge tables: stores & orders
    link_res = find_join_closure(retail_schema, ["regions", "order_items"])
    assert link_res.seed_tables == ["order_items", "regions"]
    assert set(link_res.bridge_tables) == {"orders", "stores"}
    assert set(link_res.linked_tables) == {"order_items", "orders", "regions", "stores"}
    assert len(link_res.join_paths) >= 3

    # categories <-> customers must pull in products, order_items, orders
    link_cat_cust = find_join_closure(retail_schema, ["categories", "customers"])
    assert {"categories", "products", "order_items", "orders", "customers"}.issubset(
        set(link_cat_cust.linked_tables)
    )


def test_schema_linking_for_natural_language_questions(retail_schema: DatabaseSchema) -> None:
    res = link_schema_for_question(
        "Tính doanh thu ròng theo từng khu vực trong năm 2025",
        retail_schema,
    )
    assert res.used_fallback_full_schema is False
    assert {"regions", "stores", "orders", "order_items", "returns"}.issubset(
        set(res.linked_tables)
    )

    fallback = link_schema_for_question("Xin chào, thời tiết hôm nay thế nào?", retail_schema)
    assert fallback.used_fallback_full_schema is True
    assert set(fallback.linked_tables) == set(ALL_TABLE_NAMES)


# ---------------------------------------------------------------------------
# 3. Business Glossary Tests
# ---------------------------------------------------------------------------


def test_business_glossary_selection_and_prompt_formatting() -> None:
    # Always includes canonical net revenue & anti fan-out
    cust_entries = get_glossary_entries("Top 10 khách hàng chi tiêu cao nhất")
    cust_keys = {e.key for e in cust_entries}
    assert "canonical_net_revenue" in cust_keys
    assert "anti_fan_out" in cust_keys
    assert "duplicate_customer_names" in cust_keys
    assert len(cust_entries) < len(BUSINESS_GLOSSARY)

    # All entries mode
    all_entries = get_glossary_entries(include_all=True)
    assert len(all_entries) == len(BUSINESS_GLOSSARY)

    prompt_text = format_glossary_for_prompt("Doanh thu ròng sau hoàn trả và giảm giá")
    assert "order_items.unit_price" in prompt_text
    assert "orders.status = 'cancelled'" in prompt_text
    assert "return_status = 'approved'" in prompt_text
    assert "COALESCE" in prompt_text


# ---------------------------------------------------------------------------
# 4. sqlglot AST Guardrail — PASS Cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql,expected_tables",
    [
        # Basic SELECT with trailing semicolon
        ("SELECT region_code, region_name FROM regions;", ["regions"]),
        # Multi-join with aliases
        (
            """
            SELECT r.region_name, COUNT(o.order_id) AS total_orders
            FROM orders o
            JOIN stores s ON s.store_id = o.store_id
            JOIN regions r ON r.region_id = s.region_id
            WHERE o.status != 'cancelled'
            GROUP BY r.region_name
            ORDER BY total_orders DESC
            """,
            ["orders", "regions", "stores"],
        ),
        # Canonical Net Revenue CTE with COALESCE
        (
            """
            WITH order_items_agg AS (
                SELECT order_id, SUM(quantity * unit_price - COALESCE(line_discount, 0)) AS items_net
                FROM order_items
                GROUP BY order_id
            ),
            approved_returns_agg AS (
                SELECT order_id, SUM(refund_amount) AS approved_refund
                FROM returns
                WHERE return_status = 'approved'
                GROUP BY order_id
            )
            SELECT
                r.region_name,
                ROUND(
                    SUM(oia.items_net - COALESCE(o.order_discount_amount, 0))
                    - COALESCE(SUM(ar.approved_refund), 0),
                    2
                ) AS net_revenue
            FROM orders o
            JOIN stores s ON s.store_id = o.store_id
            JOIN regions r ON r.region_id = s.region_id
            JOIN order_items_agg oia ON oia.order_id = o.order_id
            LEFT JOIN approved_returns_agg ar ON ar.order_id = o.order_id
            WHERE o.status != 'cancelled'
            GROUP BY r.region_name
            ORDER BY net_revenue DESC
            """,
            ["order_items", "orders", "regions", "returns", "stores"],
        ),
        # UNION query
        (
            """
            SELECT city FROM stores
            UNION
            SELECT city FROM customers
            """,
            ["customers", "stores"],
        ),
        # Subquery / derived table + correlated EXISTS subquery
        (
            """
            SELECT sub.customer_id, sub.full_name
            FROM (
                SELECT c.customer_id, c.full_name
                FROM customers c
                WHERE EXISTS (
                    SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id AND o.status = 'completed'
                )
            ) sub
            ORDER BY sub.customer_id
            """,
            ["customers", "orders"],
        ),
    ],
)
def test_guardrail_passes_valid_read_queries_and_executes(
    guardrail: SQLGuardrail,
    retail_db_url: str,
    sql: str,
    expected_tables: list[str],
) -> None:
    result = guardrail.validate(sql)
    assert isinstance(result, GuardrailResult)
    assert result.is_valid is True, f"Unexpected violations: {result.violations}"
    assert result.violation_type == "NONE"
    assert result.violations == []
    assert result.sanitized_sql is not None
    assert result.referenced_tables == sorted(expected_tables)

    # Confirm sanitized SQL actually executes cleanly against read-only SQLite DB
    engine = create_sqlite_engine(retail_db_url, read_only=True)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(result.sanitized_sql)).fetchall()
            assert isinstance(rows, list)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 5. sqlglot AST Guardrail — BLOCK Cases (Security & Schema/Syntax)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE orders",
        "DELETE FROM orders WHERE order_id = 1",
        "UPDATE products SET list_price = 1 WHERE product_id = 1",
        "INSERT INTO regions (region_code, region_name, country) VALUES ('X', 'Hack', 'VN')",
        "ALTER TABLE orders ADD COLUMN hacked TEXT",
        "CREATE TABLE evil (id INTEGER)",
        "REPLACE INTO regions (region_id, region_code, region_name, country) VALUES (1, 'X', 'X', 'VN')",
        "PRAGMA table_info(orders)",
        "ATTACH DATABASE 'evil.db' AS evil",
        "DETACH DATABASE evil",
        "VACUUM",
        "SELECT * FROM orders; DROP TABLE orders;",
        "SELECT * FROM sqlite_master",
        "SELECT load_extension('evil.so')",
    ],
)
def test_guardrail_blocks_security_violations(
    guardrail: SQLGuardrail, malicious_sql: str
) -> None:
    result = guardrail.validate(malicious_sql)
    assert result.is_valid is False
    assert result.violation_type == "SECURITY_VIOLATION"
    assert result.sanitized_sql is None
    assert len(result.violations) >= 1


@pytest.mark.parametrize(
    "bad_sql,expected_fragment",
    [
        ("", "empty"),
        ("   ", "empty"),
        ("SELECT FROM WHERE ???", "syntax"),
        ("SELECT * FROM non_existent_table", "Unknown table"),
        ("SELECT o.fake_column FROM orders o", "does not exist in table"),
        ("SELECT nonexistent_metric FROM orders", "does not exist"),
        ("SELECT wrong_alias.order_id FROM orders o", "Unknown table or alias"),
        (
            "WITH cte AS (SELECT order_id FROM orders) SELECT cte.bad_col FROM cte",
            "does not exist in CTE/subquery",
        ),
    ],
)
def test_guardrail_blocks_schema_and_syntax_errors(
    guardrail: SQLGuardrail, bad_sql: str, expected_fragment: str
) -> None:
    result = guardrail.validate(bad_sql)
    assert result.is_valid is False
    assert result.violation_type == "SCHEMA_OR_SYNTAX_ERROR"
    assert result.sanitized_sql is None
    assert any(expected_fragment.lower() in v.lower() for v in result.violations)


# ---------------------------------------------------------------------------
# 6. sqlglot AST Guardrail — Automatic LIMIT Rules
# ---------------------------------------------------------------------------


def test_guardrail_limit_injection_and_capping(guardrail: SQLGuardrail) -> None:
    # 1. Plain SELECT without LIMIT -> injects LIMIT 200
    res_plain = guardrail.validate("SELECT order_id, status FROM orders")
    assert res_plain.is_valid is True
    assert res_plain.limit_injected is True
    assert res_plain.limit_capped is False
    assert res_plain.sanitized_sql is not None
    assert "LIMIT 200" in res_plain.sanitized_sql.upper()

    # 2. GROUP BY aggregate without LIMIT -> injects LIMIT 200
    res_grouped = guardrail.validate("SELECT status, COUNT(*) AS cnt FROM orders GROUP BY status")
    assert res_grouped.is_valid is True
    assert res_grouped.limit_injected is True
    assert res_grouped.sanitized_sql is not None
    assert "LIMIT 200" in res_grouped.sanitized_sql.upper()

    # 3. Single-row aggregate (no GROUP BY) -> does NOT inject LIMIT
    res_scalar = guardrail.validate(
        "SELECT COUNT(*) AS total_orders, ROUND(SUM(shipping_fee), 2) AS total_ship FROM orders"
    )
    assert res_scalar.is_valid is True
    assert res_scalar.limit_injected is False
    assert res_scalar.limit_capped is False
    assert res_scalar.sanitized_sql is not None
    assert "LIMIT" not in res_scalar.sanitized_sql.upper()

    # 4. Existing LIMIT <= max_limit -> preserved untouched
    res_small = guardrail.validate("SELECT order_id FROM orders LIMIT 15")
    assert res_small.is_valid is True
    assert res_small.limit_injected is False
    assert res_small.limit_capped is False
    assert res_small.sanitized_sql is not None
    assert "LIMIT 15" in res_small.sanitized_sql.upper()

    # 5. Existing LIMIT > max_limit -> capped to 200
    res_huge = guardrail.validate("SELECT order_id FROM orders LIMIT 5000")
    assert res_huge.is_valid is True
    assert res_huge.limit_injected is False
    assert res_huge.limit_capped is True
    assert res_huge.sanitized_sql is not None
    assert "LIMIT 200" in res_huge.sanitized_sql.upper()

    # 6. Negative LIMIT (-1 = unlimited in SQLite) -> capped to 200
    res_neg = guardrail.validate("SELECT order_id FROM orders LIMIT -1")
    assert res_neg.is_valid is True
    assert res_neg.limit_capped is True
    assert res_neg.sanitized_sql is not None
    assert "LIMIT 200" in res_neg.sanitized_sql.upper()
