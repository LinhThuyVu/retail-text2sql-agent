"""Unit tests for Task 1: config, 10-table 3NF schema, foreign keys, business traps, and determinism."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DatabaseError, IntegrityError, OperationalError

from backend.app.core.config import Settings, extract_sqlite_path
from backend.app.db.models import ALL_TABLE_NAMES
from backend.app.db.seed_db import collect_db_summary, seed_database
from backend.app.db.session import create_sqlite_engine


@pytest.fixture(scope="module")
def seeded_db_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Seed a full 10,000-order temporary SQLite DB once for the test module."""
    db_file = tmp_path_factory.mktemp("retail_db") / "test_retail.db"
    url = f"sqlite:///{db_file.as_posix()}"
    summary = seed_database(database_url=url, reset=True, seed=42, num_orders=10_000)
    assert summary["seeded"] is True
    return url


def test_settings_defaults_and_sqlite_path_parsing() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.DATABASE_URL.startswith("sqlite:///")
    assert cfg.SQL_DEFAULT_LIMIT == 200
    assert cfg.SQL_MAX_RETRIES == 3
    assert cfg.LOG_LEVEL == "INFO"

    assert extract_sqlite_path("sqlite:///data/retail.db") == Path("data/retail.db")
    assert extract_sqlite_path("sqlite:///./data/retail.db") == Path("data/retail.db")
    assert extract_sqlite_path("sqlite:///:memory:") is None


def test_schema_has_exact_ten_tables_and_fk_enforcement(seeded_db_url: str) -> None:
    engine = create_sqlite_engine(seeded_db_url)
    try:
        table_names = set(inspect(engine).get_table_names())
        assert table_names == set(ALL_TABLE_NAMES)
        assert len(table_names) == 10

        with engine.connect() as conn:
            # PRAGMA foreign_keys must be enabled on every connection
            assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            # PRAGMA foreign_key_check must return zero violations
            fk_violations = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
            assert fk_violations == []

        # Attempt to insert an order with non-existent customer_id must raise IntegrityError
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO orders (
                            order_number, customer_id, store_id, promotion_id,
                            order_date, status, order_discount_amount, shipping_fee, channel
                        ) VALUES (
                            'ORD-INVALID-FK', 999999, 1, NULL,
                            '2025-01-01 10:00:00', 'completed', NULL, 0.00, 'in_store'
                        )
                        """
                    )
                )
    finally:
        engine.dispose()


def test_read_only_engine_blocks_writes(seeded_db_url: str) -> None:
    ro_engine = create_sqlite_engine(seeded_db_url, read_only=True)
    try:
        with ro_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            assert conn.execute(text("PRAGMA query_only")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM orders")).scalar_one() == 10_000

        with pytest.raises((OperationalError, DatabaseError)):
            with ro_engine.begin() as conn:
                conn.execute(text("DELETE FROM regions WHERE region_id = 9999"))
    finally:
        ro_engine.dispose()


def test_scale_date_range_and_seasonality(seeded_db_url: str) -> None:
    engine = create_sqlite_engine(seeded_db_url, read_only=True)
    try:
        summary = collect_db_summary(engine)
        counts = summary["table_counts"]
        assert counts["regions"] == 4
        assert counts["stores"] == 20
        assert counts["customers"] == 2_000
        assert counts["categories"] == 18
        assert counts["products"] == 180
        assert counts["promotions"] == 16
        assert counts["orders"] == 10_000
        assert 20_000 <= counts["order_items"] <= 40_000
        assert counts["payments"] > counts["orders"]
        assert counts["returns"] >= 800

        # Full 24 months spanning 2024-01 to 2025-12
        assert summary["date_range"]["distinct_months"] == 24
        assert summary["date_range"]["min_date"].startswith("2024-01-")
        assert summary["date_range"]["max_date"].startswith("2025-12-")

        # Seasonality & YoY checks (non-uniform distribution)
        with engine.connect() as conn:
            nov_dec = conn.execute(
                text(
                    "SELECT COUNT(*) FROM orders WHERE strftime('%m', order_date) IN ('11', '12')"
                )
            ).scalar_one()
            mar_apr = conn.execute(
                text(
                    "SELECT COUNT(*) FROM orders WHERE strftime('%m', order_date) IN ('03', '04')"
                )
            ).scalar_one()
            orders_2024 = conn.execute(
                text("SELECT COUNT(*) FROM orders WHERE strftime('%Y', order_date) = '2024'")
            ).scalar_one()
            orders_2025 = conn.execute(
                text("SELECT COUNT(*) FROM orders WHERE strftime('%Y', order_date) = '2025'")
            ).scalar_one()

            assert nov_dec > mar_apr * 1.4
            assert orders_2025 > orders_2024
    finally:
        engine.dispose()


def test_all_six_business_traps_exist(seeded_db_url: str) -> None:
    engine = create_sqlite_engine(seeded_db_url, read_only=True)
    try:
        summary = collect_db_summary(engine)
        traps = summary["traps"]
        fin = summary["financials"]

        # Trap 1: order_items.unit_price differs from products.list_price (>= 30%)
        assert traps["price_diff_items"] > 0
        assert traps["price_diff_pct"] >= 30.0

        # Trap 2: Cancelled orders + returns (approved / pending / rejected) & Net Revenue integrity
        assert traps["cancelled_orders"] > 0
        for status_name in ("approved", "pending", "rejected"):
            assert traps["returns_by_status"][status_name]["count"] > 0
        assert fin["net_revenue"] > 0
        assert fin["net_revenue"] < fin["gross_sales_non_cancelled"]

        # Trap 3: Deliberate NULLs in promotion_id / order_discount_amount (~55-65%) and line_discount (~60-75%)
        assert 55.0 <= traps["null_promo_orders_pct"] <= 66.0
        assert 60.0 <= traps["null_line_discount_pct"] <= 75.0

        # Trap 4: Split payments (>= 2 payments on >= 15% of orders)
        assert traps["split_payment_orders"] > 0
        assert traps["split_payment_orders_pct"] >= 15.0

        # Trap 5: Duplicate customer full_names (>= 50 distinct duplicate groups)
        assert traps["duplicate_name_groups"] >= 50

        # Logical integrity of returns vs order_items & all 5 order statuses present
        with engine.connect() as conn:
            bad_returns = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM returns r
                    JOIN order_items oi ON oi.order_item_id = r.order_item_id
                    WHERE r.order_id != oi.order_id OR r.returned_quantity > oi.quantity
                    """
                )
            ).scalar_one()
            assert bad_returns == 0

            distinct_order_statuses = {
                row[0]
                for row in conn.execute(text("SELECT DISTINCT status FROM orders")).fetchall()
            }
            assert distinct_order_statuses == {
                "completed",
                "pending",
                "cancelled",
                "partially_returned",
                "returned",
            }
    finally:
        engine.dispose()


def test_seeding_is_strictly_deterministic(tmp_path: Path) -> None:
    db_a = tmp_path / "det_a.db"
    db_b = tmp_path / "det_b.db"

    summary_a = seed_database(
        database_url=f"sqlite:///{db_a.as_posix()}",
        reset=True,
        seed=42,
        num_orders=1_000,
    )
    summary_b = seed_database(
        database_url=f"sqlite:///{db_b.as_posix()}",
        reset=True,
        seed=42,
        num_orders=1_000,
    )

    assert summary_a["table_counts"] == summary_b["table_counts"]
    assert summary_a["traps"] == summary_b["traps"]
    assert summary_a["financials"] == summary_b["financials"]
    assert summary_a["date_range"] == summary_b["date_range"]
