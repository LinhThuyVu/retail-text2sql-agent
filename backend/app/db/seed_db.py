"""Deterministic SQLite database seeding script for retail-text2sql-agent.

Run directly:
    python -m backend.app.db.seed_db --reset
"""

from __future__ import annotations

import argparse
import calendar
import random
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import Engine, insert, text

from backend.app.core.config import extract_sqlite_path, get_settings
from backend.app.db.models import (
    ALL_TABLE_NAMES,
    Base,
    Category,
    Customer,
    Order,
    OrderItem,
    Payment,
    Product,
    Promotion,
    Region,
    Return,
    Store,
)
from backend.app.db.session import create_sqlite_engine

CENT = Decimal("0.01")


def _q2(value: Decimal | float | int) -> Decimal:
    """Quantize numeric value to 2 decimal places using ROUND_HALF_UP."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Reference data pools (pure Python stdlib, 100% deterministic)
# ---------------------------------------------------------------------------

REGIONS_DATA: list[dict[str, Any]] = [
    {"region_id": 1, "region_code": "NORTH", "region_name": "Miền Bắc", "country": "VN"},
    {"region_id": 2, "region_code": "CENTRAL", "region_name": "Miền Trung", "country": "VN"},
    {"region_id": 3, "region_code": "SOUTH", "region_name": "Miền Nam", "country": "VN"},
    {
        "region_id": 4,
        "region_code": "MEKONG",
        "region_name": "Đồng bằng Sông Cửu Long",
        "country": "VN",
    },
]

STORES_DATA: list[dict[str, Any]] = [
    # NORTH (6 stores)
    (1, "HN-FLG-01", "RetailHub Hoàn Kiếm Flagship", "flagship", "Hà Nội", date(2019, 3, 15)),
    (1, "HN-MAL-02", "RetailHub Vincom Bà Triệu", "mall", "Hà Nội", date(2020, 6, 1)),
    (1, "HN-STR-03", "RetailHub Cầu Giấy", "street", "Hà Nội", date(2021, 9, 10)),
    (1, "HP-MAL-04", "RetailHub Aeon Hải Phòng", "mall", "Hải Phòng", date(2021, 12, 5)),
    (1, "QN-STR-05", "RetailHub Hạ Long", "street", "Quảng Ninh", date(2022, 8, 20)),
    (1, "HN-ONL-06", "RetailHub Online Miền Bắc", "online", "Hà Nội", date(2020, 1, 1)),
    # CENTRAL (4 stores)
    (2, "DN-FLG-07", "RetailHub Đà Nẵng Flagship", "flagship", "Đà Nẵng", date(2020, 4, 12)),
    (2, "HU-STR-08", "RetailHub Huế Center", "street", "Huế", date(2021, 5, 18)),
    (2, "NT-MAL-09", "RetailHub Nha Trang Plaza", "mall", "Nha Trang", date(2022, 3, 22)),
    (2, "DN-ONL-10", "RetailHub Online Miền Trung", "online", "Đà Nẵng", date(2021, 1, 15)),
    # SOUTH (7 stores)
    (3, "HCM-FLG-11", "RetailHub Quận 1 Flagship", "flagship", "TP. Hồ Chí Minh", date(2019, 1, 20)),
    (3, "HCM-MAL-12", "RetailHub Landmark 81", "mall", "TP. Hồ Chí Minh", date(2019, 11, 11)),
    (3, "HCM-MAL-13", "RetailHub Crescent Mall", "mall", "TP. Hồ Chí Minh", date(2020, 9, 5)),
    (3, "HCM-STR-14", "RetailHub Thủ Đức", "street", "TP. Hồ Chí Minh", date(2022, 2, 14)),
    (3, "BD-MAL-15", "RetailHub Aeon Bình Dương", "mall", "Bình Dương", date(2021, 7, 1)),
    (3, "DN2-STR-16", "RetailHub Biên Hòa", "street", "Đồng Nai", date(2022, 10, 8)),
    (3, "HCM-ONL-17", "RetailHub Online Miền Nam", "online", "TP. Hồ Chí Minh", date(2019, 6, 1)),
    # MEKONG (3 stores)
    (4, "CT-MAL-18", "RetailHub Ninh Kiều Plaza", "mall", "Cần Thơ", date(2021, 4, 30)),
    (4, "KG-STR-19", "RetailHub Rạch Giá", "street", "Kiên Giang", date(2023, 1, 12)),
    (4, "CT-ONL-20", "RetailHub Online Mekong", "online", "Cần Thơ", date(2022, 6, 1)),
]

CATEGORIES_DATA: list[tuple[int, int | None, str, str]] = [
    # Parent categories (1..5)
    (1, None, "Electronics", "Technology"),
    (2, None, "Fashion", "Apparel"),
    (3, None, "Home & Living", "Home"),
    (4, None, "Beauty & Care", "Personal Care"),
    (5, None, "Sports & Outdoors", "Lifestyle"),
    # Child categories (6..18)
    (6, 1, "Smartphones", "Technology"),
    (7, 1, "Laptops", "Technology"),
    (8, 1, "Audio & Headphones", "Technology"),
    (9, 1, "Smart Wearables", "Technology"),
    (10, 2, "Men Apparel", "Apparel"),
    (11, 2, "Women Apparel", "Apparel"),
    (12, 2, "Footwear", "Apparel"),
    (13, 3, "Kitchen Appliances", "Home"),
    (14, 3, "Bedding & Decor", "Home"),
    (15, 3, "Smart Lighting", "Home"),
    (16, 4, "Skincare", "Personal Care"),
    (17, 4, "Personal Care Devices", "Personal Care"),
    (18, 5, "Fitness Gear", "Lifestyle"),
]

# Category price range (VND), brands, and item nouns
CATEGORY_PRODUCT_SPECS: dict[int, tuple[int, int, list[str], list[str]]] = {
    6: (4_500_000, 24_000_000, ["ApexPhone", "NovaTech", "VinaMobile", "ZenCore"], ["Pro 5G", "Lite 128GB", "Ultra 256GB", "Max Plus"]),
    7: (11_000_000, 32_000_000, ["ZenBookLab", "NovaTech", "AeroComp", "Krypton"], ["Ultrabook 14", "Workstation 16", "Air 13", "Creator Pro"]),
    8: (650_000, 6_500_000, ["SoundPeak", "AcousticVN", "PulseAudio", "ZenCore"], ["ANC Earbuds", "Studio Over-Ear", "Bluetooth Speaker", "Sport Neckband"]),
    9: (1_200_000, 8_500_000, ["FitPulse", "ApexPhone", "ZenCore", "VinaMobile"], ["Smartwatch S", "Fitness Band", "GPS Runner", "Classic Watch"]),
    10: (280_000, 1_850_000, ["UrbanTailor", "SaigonWear", "NordicLine", "KakiHouse"], ["Oxford Shirt", "Slim Chino", "Polo Classic", "Denim Jacket", "Linen Blazer"]),
    11: (320_000, 2_200_000, ["AuraStyle", "SaigonWear", "SilkBloom", "NordicLine"], ["Midi Dress", "Cashmere Cardigan", "Tailored Trousers", "Silk Blouse", "Trench Coat"]),
    12: (550_000, 3_400_000, ["StridePro", "UrbanTailor", "AeroRun", "NordicLine"], ["Running Shoes", "Leather Loafer", "Canvas Sneaker", "Trail Boot"]),
    13: (490_000, 5_900_000, ["ChefMate", "HomePulse", "KookWell", "BreezTech"], ["Air Fryer 6L", "Espresso Maker", "Induction Cooker", "High-Speed Blender", "Rice Cooker Smart"]),
    14: (250_000, 2_800_000, ["CozyNest", "SilkBloom", "HomePulse"], ["Cotton Duvet Set", "Memory Foam Pillow", "Blackout Curtain", "Woven Rug"]),
    15: (180_000, 1_900_000, ["LumaHome", "BreezTech", "HomePulse"], ["LED Desk Lamp", "Smart Ceiling Light", "Ambient Strip", "Floor Lamp"]),
    16: (190_000, 1_650_000, ["DermaPure", "BotaniVN", "GlowLab", "SilkBloom"], ["Vitamin C Serum", "Hydrating Cream", "UV Sunscreen SPF50", "Gentle Cleanser", "Night Repair Oil"]),
    17: (420_000, 3_200_000, ["GlowLab", "HomePulse", "DermaPure"], ["Sonic Toothbrush", "Ionic Hair Dryer", "Facial Cleansing Brush", "Electric Shaver"]),
    18: (240_000, 4_500_000, ["StridePro", "FitPulse", "AeroRun", "PeakActive"], ["Yoga Mat Pro", "Adjustable Dumbbell", "Resistance Band Set", "Jump Rope Smart", "Hydration Flask"]),
}

PROMOTIONS_DATA: list[dict[str, Any]] = [
    {"promotion_id": 1, "promo_code": "TET2024", "promo_name": "Khuyến mãi Tết Nguyên Đán 2024", "discount_type": "percent", "discount_value": Decimal("12.00"), "start_date": date(2024, 1, 15), "end_date": date(2024, 2, 20)},
    {"promotion_id": 2, "promo_code": "SPRING24", "promo_name": "Chào Xuân 2024", "discount_type": "fixed", "discount_value": Decimal("150000.00"), "start_date": date(2024, 3, 1), "end_date": date(2024, 4, 30)},
    {"promotion_id": 3, "promo_code": "SUMMER24", "promo_name": "Siêu Sale Mùa Hè 2024", "discount_type": "percent", "discount_value": Decimal("10.00"), "start_date": date(2024, 6, 1), "end_date": date(2024, 7, 31)},
    {"promotion_id": 4, "promo_code": "B2S2024", "promo_name": "Back to School 2024", "discount_type": "percent", "discount_value": Decimal("8.00"), "start_date": date(2024, 8, 1), "end_date": date(2024, 9, 15)},
    {"promotion_id": 5, "promo_code": "DOUBLE11_24", "promo_name": "Siêu Hội 11.11 2024", "discount_type": "percent", "discount_value": Decimal("15.00"), "start_date": date(2024, 11, 1), "end_date": date(2024, 11, 15)},
    {"promotion_id": 6, "promo_code": "BLACKFRI24", "promo_name": "Black Friday 2024", "discount_type": "percent", "discount_value": Decimal("18.00"), "start_date": date(2024, 11, 20), "end_date": date(2024, 12, 2)},
    {"promotion_id": 7, "promo_code": "XMAS2024", "promo_name": "Giáng Sinh & Năm Mới 2024", "discount_type": "fixed", "discount_value": Decimal("250000.00"), "start_date": date(2024, 12, 10), "end_date": date(2024, 12, 31)},
    {"promotion_id": 8, "promo_code": "TET2025", "promo_name": "Khuyến mãi Tết Nguyên Đán 2025", "discount_type": "percent", "discount_value": Decimal("12.00"), "start_date": date(2025, 1, 10), "end_date": date(2025, 2, 15)},
    {"promotion_id": 9, "promo_code": "SPRING25", "promo_name": "Ưu Đãi Tháng 3-4 2025", "discount_type": "fixed", "discount_value": Decimal("180000.00"), "start_date": date(2025, 3, 1), "end_date": date(2025, 4, 30)},
    {"promotion_id": 10, "promo_code": "MIDYEAR25", "promo_name": "Mid-Year Mega Sale 2025", "discount_type": "percent", "discount_value": Decimal("11.00"), "start_date": date(2025, 6, 1), "end_date": date(2025, 7, 31)},
    {"promotion_id": 11, "promo_code": "B2S2025", "promo_name": "Back to School 2025", "discount_type": "percent", "discount_value": Decimal("9.00"), "start_date": date(2025, 8, 1), "end_date": date(2025, 9, 20)},
    {"promotion_id": 12, "promo_code": "DOUBLE11_25", "promo_name": "Siêu Hội 11.11 2025", "discount_type": "percent", "discount_value": Decimal("16.00"), "start_date": date(2025, 11, 1), "end_date": date(2025, 11, 15)},
    {"promotion_id": 13, "promo_code": "BLACKFRI25", "promo_name": "Black Friday 2025", "discount_type": "percent", "discount_value": Decimal("20.00"), "start_date": date(2025, 11, 20), "end_date": date(2025, 12, 3)},
    {"promotion_id": 14, "promo_code": "XMAS2025", "promo_name": "Lễ Hội Cuối Năm 2025", "discount_type": "fixed", "discount_value": Decimal("300000.00"), "start_date": date(2025, 12, 8), "end_date": date(2025, 12, 31)},
    {"promotion_id": 15, "promo_code": "VIPMEMBER", "promo_name": "Ưu Đãi Thành Viên VIP", "discount_type": "percent", "discount_value": Decimal("7.00"), "start_date": date(2024, 1, 1), "end_date": date(2025, 12, 31)},
    {"promotion_id": 16, "promo_code": "APPFIRST100", "promo_name": "Giảm 100K Đặt Qua App", "discount_type": "fixed", "discount_value": Decimal("100000.00"), "start_date": date(2024, 1, 1), "end_date": date(2025, 12, 31)},
]

SURNAMES = [
    "Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Huỳnh", "Phan", "Vũ", "Võ", "Đặng",
    "Bùi", "Đỗ", "Hồ", "Ngô", "Dương", "Lý", "Đinh", "Trịnh", "Mai", "Tô",
]
MIDDLE_NAMES = [
    "Văn", "Thị", "Hoàng", "Minh", "Quốc", "Thanh", "Ngọc", "Anh", "Đức", "Hải",
    "Gia", "Khánh", "Phương", "Thùy", "Tuấn", "Xuân", "Bảo", "Nhật",
]
GIVEN_NAMES = [
    "An", "Bình", "Châu", "Dũng", "Giang", "Hà", "Hải", "Hằng", "Hiếu", "Hòa",
    "Hùng", "Hương", "Huy", "Khanh", "Khoa", "Lâm", "Lan", "Linh", "Long", "Mai",
    "Minh", "Nam", "Nga", "Ngân", "Ngọc", "Nhi", "Nhung", "Phong", "Phúc", "Phương",
    "Quân", "Quang", "Quỳnh", "Sơn", "Tâm", "Tân", "Thảo", "Thắng", "Thành", "Trang",
    "Trung", "Tú", "Tuấn", "Tùng", "Uyên", "Vân", "Việt", "Vinh", "Vy", "Yến",
]

CITIES = [
    "Hà Nội", "TP. Hồ Chí Minh", "Đà Nẵng", "Hải Phòng", "Cần Thơ",
    "Bình Dương", "Đồng Nai", "Nha Trang", "Huế", "Quảng Ninh", "Kiên Giang",
]

DUPLICATE_CUSTOMER_NAMES = [
    "Nguyễn Văn Minh", "Trần Thị Hương", "Lê Hoàng Nam", "Phạm Minh Tuấn",
    "Hoàng Thị Lan", "Nguyễn Thị Linh", "Trần Quốc Bảo", "Vũ Đức Anh",
    "Đặng Thùy Trang", "Bùi Quang Huy", "Ngô Thanh Tùng", "Đỗ Ngọc Ánh",
    "Phan Gia Khang", "Dương Hải Yến", "Lý Phương Thảo", "Nguyễn Anh Dũng",
    "Trần Văn Hùng", "Lê Thị Mai", "Phạm Ngọc Hân", "Hoàng Quốc Việt",
    "Nguyễn Thị Ngọc", "Trần Minh Khoa", "Lê Thanh Bình", "Võ Hoàng Long",
    "Huỳnh Thị Phương", "Đặng Văn Sơn", "Bùi Thị Nhung", "Ngô Minh Quân",
    "Hồ Khánh Linh", "Đỗ Văn Phong", "Nguyễn Thùy Dung", "Trần Anh Tú",
    "Lê Quốc Trung", "Phạm Thị Nga", "Hoàng Văn Tân", "Vũ Thị Hà",
    "Nguyễn Minh Hiếu", "Trần Thị Vy", "Lê Đức Thắng", "Phạm Hải Đăng",
    "Nguyễn Hoàng Phúc", "Trần Ngọc Châu", "Lê Thị Quỳnh", "Võ Minh Tâm",
    "Huỳnh Văn Vinh", "Đặng Ngọc Ngân", "Bùi Thanh Hằng", "Ngô Văn Lâm",
    "Hồ Thị Uyên", "Đỗ Hoàng Giang", "Nguyễn Văn Thành", "Trần Thùy Dương",
    "Lê Anh Khoa", "Phạm Thị Hạnh", "Hoàng Minh Khôi", "Vũ Ngọc Diệp",
    "Nguyễn Quang Hải", "Trần Thị Thảo", "Lê Văn Kiên", "Phạm Đức Huy",
    "Nguyễn Thị Vân", "Trần Hữu Nghĩa", "Lê Minh Châu", "Võ Thị Oanh",
    "Huỳnh Quốc Khánh", "Đặng Hoàng Anh", "Bùi Minh Đức", "Ngô Thị Loan",
    "Hồ Văn Đạt", "Đỗ Thanh Trúc", "Nguyễn Bảo Ngọc", "Trần Gia Huy",
    "Lê Hồng Nhung", "Phạm Xuân Trường", "Hoàng Thị Kim",
]

RETURN_REASONS = ["damaged", "wrong_item", "size_issue", "customer_remorse", "defective"]
RETURN_REASON_WEIGHTS = [0.22, 0.16, 0.24, 0.20, 0.18]


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------


def _build_stores() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, (region_id, code, name, stype, city, opened) in enumerate(STORES_DATA, start=1):
        rows.append(
            {
                "store_id": idx,
                "region_id": region_id,
                "store_code": code,
                "store_name": name,
                "store_type": stype,
                "city": city,
                "opened_date": opened,
            }
        )
    return rows


def _build_categories() -> list[dict[str, Any]]:
    return [
        {
            "category_id": cid,
            "parent_category_id": pid,
            "category_name": cname,
            "department": dept,
        }
        for cid, pid, cname, dept in CATEGORIES_DATA
    ]


def _build_products(rng: random.Random, num_products: int = 180) -> list[dict[str, Any]]:
    leaf_category_ids = [cid for cid, pid, _, _ in CATEGORIES_DATA if pid is not None]
    rows: list[dict[str, Any]] = []
    for idx in range(1, num_products + 1):
        cat_id = leaf_category_ids[(idx - 1) % len(leaf_category_ids)]
        min_p, max_p, brands, nouns = CATEGORY_PRODUCT_SPECS[cat_id]
        brand = rng.choice(brands)
        noun = rng.choice(nouns)
        edition = rng.choice(["V1", "V2", "2024", "2025", "SE", "Plus", "Lite"])
        # Round list price cleanly to nearest 10,000 VND
        raw_price = rng.randint(min_p // 10_000, max_p // 10_000) * 10_000
        list_price = _q2(raw_price)
        cost_ratio = Decimal(str(round(rng.uniform(0.55, 0.74), 2)))
        unit_cost = _q2(list_price * cost_ratio)
        is_active = rng.random() > 0.08
        rows.append(
            {
                "product_id": idx,
                "category_id": cat_id,
                "sku": f"SKU-{idx:04d}",
                "product_name": f"{brand} {noun} {edition} #{idx:03d}",
                "brand": brand,
                "list_price": list_price,
                "unit_cost": unit_cost,
                "is_active": is_active,
            }
        )
    return rows


def _build_customers(rng: random.Random, num_customers: int = 2000) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    segments = ["standard", "silver", "gold", "vip"]
    segment_weights = [0.55, 0.25, 0.14, 0.06]
    reg_start = datetime(2021, 1, 1, 8, 0, 0)
    reg_span_days = (datetime(2025, 11, 30) - reg_start).days

    # Trap #5: First ~260 customers share 75 exact duplicate full_names (3-4 distinct customers per name)
    planned_names: list[str] = []
    for dup_name in DUPLICATE_CUSTOMER_NAMES:
        copies = rng.randint(3, 4)
        planned_names.extend([dup_name] * copies)

    while len(planned_names) < num_customers:
        full_name = f"{rng.choice(SURNAMES)} {rng.choice(MIDDLE_NAMES)} {rng.choice(GIVEN_NAMES)}"
        planned_names.append(full_name)

    # Shuffle lightly while keeping some duplicate-name customers in VIP/Gold tiers
    rng.shuffle(planned_names)

    for idx in range(1, num_customers + 1):
        full_name = planned_names[idx - 1]
        segment = rng.choices(segments, weights=segment_weights, k=1)[0]
        city = rng.choice(CITIES)
        reg_dt = reg_start + timedelta(
            days=rng.randint(0, reg_span_days),
            hours=rng.randint(0, 14),
            minutes=rng.randint(0, 59),
            seconds=rng.randint(0, 59),
        )
        prefix = rng.choice(["090", "091", "093", "094", "096", "097", "098", "035", "038", "070"])
        phone = f"{prefix}{rng.randint(1000000, 9999999)}"
        rows.append(
            {
                "customer_id": idx,
                "full_name": full_name,
                "email": f"customer.{idx:05d}@retailhub.vn",
                "phone": phone,
                "segment": segment,
                "city": city,
                "registered_at": reg_dt,
            }
        )
    return rows


def _generate_seasonal_order_datetimes(rng: random.Random, num_orders: int) -> list[datetime]:
    """Generate realistic 24-month order timestamps (2024-01-01 .. 2025-12-31) with seasonality & YoY growth."""
    # Monthly seasonal weights (Jan..Dec): Tet peak (Jan/Feb), Summer (Jun/Jul), Q4 Peak (Nov/Dec)
    monthly_seasonality = [
        1.25,  # Jan (Pre-Tet)
        1.10,  # Feb (Tet)
        0.82,  # Mar
        0.86,  # Apr
        0.92,  # May
        1.04,  # Jun (Mid-year)
        1.02,  # Jul
        0.96,  # Aug (Back to school)
        0.98,  # Sep
        1.06,  # Oct
        1.48,  # Nov (11.11 + Black Friday)
        1.65,  # Dec (Holiday peak)
    ]

    month_slots: list[tuple[int, int]] = []
    slot_weights: list[float] = []
    for year, yoy_factor in ((2024, 1.00), (2025, 1.14)):
        for month_idx, weight in enumerate(monthly_seasonality, start=1):
            month_slots.append((year, month_idx))
            slot_weights.append(weight * yoy_factor)

    chosen_slots = rng.choices(month_slots, weights=slot_weights, k=num_orders)
    timestamps: list[datetime] = []
    for year, month in chosen_slots:
        max_day = calendar.monthrange(year, month)[1]
        day = rng.randint(1, max_day)
        # Retail hours skewed towards 09:00 - 21:59
        hour = rng.choices(
            list(range(8, 23)),
            weights=[2, 4, 6, 8, 9, 8, 7, 7, 8, 9, 10, 11, 10, 8, 4],
            k=1,
        )[0]
        minute = rng.randint(0, 59)
        second = rng.randint(0, 59)
        timestamps.append(datetime(year, month, day, hour, minute, second))

    timestamps.sort()
    return timestamps


def _pick_applicable_promotion(
    rng: random.Random,
    order_day: date,
    channel: str,
    customer_segment: str,
) -> dict[str, Any] | None:
    """Pick an eligible active promotion (~40% of orders) or None (~60% Trap #3)."""
    if rng.random() >= 0.40:
        return None

    eligible = [
        p
        for p in PROMOTIONS_DATA
        if p["start_date"] <= order_day <= p["end_date"]
        and (p["promo_code"] != "VIPMEMBER" or customer_segment in ("gold", "vip"))
        and (p["promo_code"] != "APPFIRST100" or channel == "app")
    ]
    if not eligible:
        return None
    return rng.choice(eligible)


def _build_transactions(
    rng: random.Random,
    num_orders: int,
    stores: list[dict[str, Any]],
    customers: list[dict[str, Any]],
    products: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Generate orders, order_items, payments, and returns with all 6 business traps."""
    order_timestamps = _generate_seasonal_order_datetimes(rng, num_orders)

    # Weight customers so VIP/Gold and select repeat customers order more often
    segment_order_weight = {"standard": 1.0, "silver": 1.8, "gold": 2.8, "vip": 4.2}
    customer_weights = [segment_order_weight[c["segment"]] for c in customers]
    customer_by_id = {c["customer_id"]: c for c in customers}

    # Weight stores: flagship & online handle higher traffic
    store_type_weight = {"flagship": 2.2, "online": 2.4, "mall": 1.5, "street": 1.0}
    store_weights = [store_type_weight[s["store_type"]] for s in stores]

    product_ids = [p["product_id"] for p in products]
    product_by_id = {p["product_id"]: p for p in products}

    orders_rows: list[dict[str, Any]] = []
    order_items_rows: list[dict[str, Any]] = []
    payments_rows: list[dict[str, Any]] = []
    returns_rows: list[dict[str, Any]] = []

    next_item_id = 1
    next_payment_id = 1
    next_return_id = 1

    # Pre-sample customers & stores in bulk for speed
    sampled_customers = rng.choices(customers, weights=customer_weights, k=num_orders)
    sampled_stores = rng.choices(stores, weights=store_weights, k=num_orders)

    in_store_methods = ["cash", "credit_card", "debit_card", "e_wallet", "bank_transfer"]
    in_store_weights = [0.24, 0.34, 0.16, 0.20, 0.06]
    online_methods = ["credit_card", "debit_card", "e_wallet", "bank_transfer", "cash"]
    online_weights = [0.32, 0.14, 0.34, 0.14, 0.06]

    for order_idx in range(1, num_orders + 1):
        order_dt = order_timestamps[order_idx - 1]
        order_day = order_dt.date()
        cust = sampled_customers[order_idx - 1]
        store = sampled_stores[order_idx - 1]

        # Channel consistent with store_type
        if store["store_type"] == "online":
            channel = rng.choices(["web", "app"], weights=[0.52, 0.48], k=1)[0]
        else:
            channel = rng.choices(["in_store", "web", "app"], weights=[0.84, 0.09, 0.07], k=1)[0]

        # Order status distribution (Trap #2 & Trap #6)
        r_status = rng.random()
        if order_dt >= datetime(2025, 12, 20) and r_status < 0.22:
            status = "pending"
        elif r_status < 0.082:
            status = "cancelled"
        elif r_status < 0.147:
            status = "partially_returned"
        elif r_status < 0.182:
            status = "returned"
        elif r_status < 0.212:
            status = "pending"
        else:
            status = "completed"

        # Generate 1..5 distinct products for this order
        item_count = rng.choices([1, 2, 3, 4, 5], weights=[0.20, 0.32, 0.26, 0.14, 0.08], k=1)[0]
        if status == "partially_returned" and item_count == 1:
            # Ensure partial returns have either >= 2 qty or >= 2 items
            item_count = 2
        chosen_pids = rng.sample(product_ids, k=item_count)

        current_order_items: list[dict[str, Any]] = []
        items_net_subtotal = Decimal("0.00")

        for pid in chosen_pids:
            prod = product_by_id[pid]
            list_price: Decimal = prod["list_price"]
            qty = rng.choices([1, 2, 3, 4], weights=[0.58, 0.26, 0.11, 0.05], k=1)[0]

            # Trap #1: ~42% of order_items have historical unit_price != products.list_price
            if rng.random() < 0.42:
                if order_dt.year == 2024:
                    # Earlier historical prices or promo price adjustments
                    factor = Decimal(str(round(rng.uniform(0.84, 0.96), 2)))
                else:
                    # 2025 flash markdown or slight seasonal adjustment
                    factor = Decimal(
                        str(round(rng.choice([rng.uniform(0.85, 0.95), rng.uniform(1.03, 1.09)]), 2))
                    )
                unit_price = _q2(list_price * factor)
                if unit_price == list_price:
                    unit_price = _q2(list_price * Decimal("0.92"))
            else:
                unit_price = list_price

            line_gross = _q2(unit_price * qty)

            # Trap #3: ~68% of order_items have line_discount = NULL
            if rng.random() < 0.32:
                disc_pct = Decimal(str(round(rng.uniform(0.03, 0.12), 2)))
                line_discount: Decimal | None = _q2(line_gross * disc_pct)
            else:
                line_discount = None

            line_net = line_gross - (line_discount or Decimal("0.00"))
            items_net_subtotal += line_net

            item_row = {
                "order_item_id": next_item_id,
                "order_id": order_idx,
                "product_id": pid,
                "quantity": qty,
                "unit_price": unit_price,
                "line_discount": line_discount,
                "_line_net": line_net,
            }
            next_item_id += 1
            current_order_items.append(item_row)

        # Trap #3: ~60% orders have promotion_id = NULL and order_discount_amount = NULL
        promo = _pick_applicable_promotion(rng, order_day, channel, cust["segment"])
        if promo is not None:
            promotion_id: int | None = promo["promotion_id"]
            if promo["discount_type"] == "percent":
                raw_disc = _q2(items_net_subtotal * (promo["discount_value"] / Decimal("100")))
            else:
                raw_disc = promo["discount_value"]
            # Cap order discount at 40% of items_net_subtotal so net is strictly positive
            max_allowed = _q2(items_net_subtotal * Decimal("0.40"))
            order_discount_amount: Decimal | None = min(raw_disc, max_allowed)
        else:
            promotion_id = None
            order_discount_amount = None

        if channel == "in_store" or items_net_subtotal >= Decimal("2000000.00"):
            shipping_fee = Decimal("0.00")
        else:
            shipping_fee = rng.choice([Decimal("25000.00"), Decimal("30000.00"), Decimal("40000.00")])

        order_net_before_returns = items_net_subtotal - (order_discount_amount or Decimal("0.00"))
        payable_total = _q2(order_net_before_returns + shipping_fee)

        orders_rows.append(
            {
                "order_id": order_idx,
                "order_number": f"ORD-{order_dt.year}-{order_idx:06d}",
                "customer_id": cust["customer_id"],
                "store_id": store["store_id"],
                "promotion_id": promotion_id,
                "order_date": order_dt,
                "status": status,
                "order_discount_amount": order_discount_amount,
                "shipping_fee": shipping_fee,
                "channel": channel,
            }
        )

        # Strip helper field when storing order_items
        for item in current_order_items:
            order_items_rows.append(
                {
                    "order_item_id": item["order_item_id"],
                    "order_id": item["order_id"],
                    "product_id": item["product_id"],
                    "quantity": item["quantity"],
                    "unit_price": item["unit_price"],
                    "line_discount": item["line_discount"],
                }
            )

        # -------------------------------------------------------------------
        # Payments generation (Trap #4: >= 15% orders with >= 2 payments)
        # -------------------------------------------------------------------
        methods_pool = in_store_methods if channel == "in_store" else online_methods
        weights_pool = in_store_weights if channel == "in_store" else online_weights
        primary_method = rng.choices(methods_pool, weights=weights_pool, k=1)[0]

        if status == "cancelled":
            p_status = rng.choice(["failed", "refunded"])
            payments_rows.append(
                {
                    "payment_id": next_payment_id,
                    "order_id": order_idx,
                    "payment_method": primary_method,
                    "payment_status": p_status,
                    "amount": payable_total,
                    "paid_at": order_dt + timedelta(minutes=rng.randint(1, 20)),
                }
            )
            next_payment_id += 1
        elif status == "pending":
            payments_rows.append(
                {
                    "payment_id": next_payment_id,
                    "order_id": order_idx,
                    "payment_method": primary_method,
                    "payment_status": "pending",
                    "amount": payable_total,
                    "paid_at": order_dt + timedelta(minutes=rng.randint(1, 30)),
                }
            )
            next_payment_id += 1
        else:
            # Completed, partially_returned, or returned orders
            r_split = rng.random()
            if r_split < 0.13:
                # Split tender: gift_card + primary_method (2 captured payments)
                gift_ratio = Decimal(str(round(rng.uniform(0.15, 0.40), 2)))
                gift_amt = _q2(payable_total * gift_ratio)
                rem_amt = _q2(payable_total - gift_amt)
                second_method = primary_method if primary_method != "gift_card" else "credit_card"
                payments_rows.append(
                    {
                        "payment_id": next_payment_id,
                        "order_id": order_idx,
                        "payment_method": "gift_card",
                        "payment_status": "captured",
                        "amount": gift_amt,
                        "paid_at": order_dt + timedelta(minutes=1),
                    }
                )
                next_payment_id += 1
                payments_rows.append(
                    {
                        "payment_id": next_payment_id,
                        "order_id": order_idx,
                        "payment_method": second_method,
                        "payment_status": "captured",
                        "amount": rem_amt,
                        "paid_at": order_dt + timedelta(minutes=2),
                    }
                )
                next_payment_id += 1
            elif r_split < 0.21:
                # Failed attempt followed by successful captured payment
                payments_rows.append(
                    {
                        "payment_id": next_payment_id,
                        "order_id": order_idx,
                        "payment_method": primary_method,
                        "payment_status": "failed",
                        "amount": payable_total,
                        "paid_at": order_dt + timedelta(minutes=1),
                    }
                )
                next_payment_id += 1
                retry_method = rng.choices(methods_pool, weights=weights_pool, k=1)[0]
                payments_rows.append(
                    {
                        "payment_id": next_payment_id,
                        "order_id": order_idx,
                        "payment_method": retry_method,
                        "payment_status": "captured",
                        "amount": payable_total,
                        "paid_at": order_dt + timedelta(minutes=rng.randint(4, 18)),
                    }
                )
                next_payment_id += 1
            else:
                # Single captured payment
                payments_rows.append(
                    {
                        "payment_id": next_payment_id,
                        "order_id": order_idx,
                        "payment_method": primary_method,
                        "payment_status": "captured",
                        "amount": payable_total,
                        "paid_at": order_dt + timedelta(minutes=rng.randint(1, 10)),
                    }
                )
                next_payment_id += 1

        # -------------------------------------------------------------------
        # Returns generation (Trap #2 & Trap #6: approved / pending / rejected)
        # -------------------------------------------------------------------
        net_ratio = (
            order_net_before_returns / items_net_subtotal
            if items_net_subtotal > 0
            else Decimal("1.00")
        )

        if status == "returned":
            # Full return of all items in the order (approved)
            ret_dt = order_dt + timedelta(days=rng.randint(2, 20), hours=rng.randint(1, 8))
            reason = rng.choices(RETURN_REASONS, weights=RETURN_REASON_WEIGHTS, k=1)[0]
            remaining_refundable = order_net_before_returns
            for idx_item, item in enumerate(current_order_items):
                if idx_item == len(current_order_items) - 1:
                    refund_amt = max(Decimal("0.00"), _q2(remaining_refundable))
                else:
                    refund_amt = _q2(item["_line_net"] * net_ratio)
                    remaining_refundable -= refund_amt
                returns_rows.append(
                    {
                        "return_id": next_return_id,
                        "order_id": order_idx,
                        "order_item_id": item["order_item_id"],
                        "return_date": ret_dt,
                        "returned_quantity": item["quantity"],
                        "refund_amount": refund_amt,
                        "reason": reason,
                        "return_status": "approved",
                    }
                )
                next_return_id += 1
        elif status == "partially_returned":
            # Return 1 item (either full or partial quantity), approved
            target_item = rng.choice(current_order_items)
            ret_qty = (
                rng.randint(1, target_item["quantity"] - 1)
                if len(current_order_items) == 1 and target_item["quantity"] > 1
                else rng.randint(1, target_item["quantity"])
            )
            qty_fraction = Decimal(ret_qty) / Decimal(target_item["quantity"])
            refund_amt = _q2(target_item["_line_net"] * net_ratio * qty_fraction)
            ret_dt = order_dt + timedelta(days=rng.randint(3, 25), hours=rng.randint(1, 8))
            returns_rows.append(
                {
                    "return_id": next_return_id,
                    "order_id": order_idx,
                    "order_item_id": target_item["order_item_id"],
                    "return_date": ret_dt,
                    "returned_quantity": ret_qty,
                    "refund_amount": refund_amt,
                    "reason": rng.choices(RETURN_REASONS, weights=RETURN_REASON_WEIGHTS, k=1)[0],
                    "return_status": "approved",
                }
            )
            next_return_id += 1
        elif status == "completed" and rng.random() < 0.032:
            # Non-approved return requests (pending or rejected) — MUST NOT reduce Net Revenue
            target_item = rng.choice(current_order_items)
            ret_qty = rng.randint(1, target_item["quantity"])
            qty_fraction = Decimal(ret_qty) / Decimal(target_item["quantity"])
            requested_refund = _q2(target_item["_line_net"] * net_ratio * qty_fraction)
            ret_status = rng.choices(["rejected", "pending"], weights=[0.62, 0.38], k=1)[0]
            ret_dt = order_dt + timedelta(days=rng.randint(4, 28), hours=rng.randint(1, 8))
            returns_rows.append(
                {
                    "return_id": next_return_id,
                    "order_id": order_idx,
                    "order_item_id": target_item["order_item_id"],
                    "return_date": ret_dt,
                    "returned_quantity": ret_qty,
                    "refund_amount": requested_refund,
                    "reason": rng.choices(RETURN_REASONS, weights=RETURN_REASON_WEIGHTS, k=1)[0],
                    "return_status": ret_status,
                }
            )
            next_return_id += 1

    # Touch customer_by_id sanity (unused variable guard)
    assert len(customer_by_id) == len(customers)
    return orders_rows, order_items_rows, payments_rows, returns_rows


# ---------------------------------------------------------------------------
# Database Seeding & Verification Summary
# ---------------------------------------------------------------------------


def _bulk_insert_chunks(conn: Any, model: type[Base], rows: list[dict[str, Any]], chunk_size: int = 2500) -> None:
    """Insert rows in chunks using SQLAlchemy Core bulk insert for speed."""
    if not rows:
        return
    table = model.__table__
    for start in range(0, len(rows), chunk_size):
        conn.execute(insert(table), rows[start : start + chunk_size])


def seed_database(
    database_url: str | None = None,
    *,
    reset: bool = False,
    seed: int = 42,
    num_orders: int = 10_000,
) -> dict[str, Any]:
    """Create schema and deterministically seed the 10-table retail SQLite database.

    Returns a dictionary containing row counts and business-trap verification metrics.
    """
    url = database_url or get_settings().DATABASE_URL
    db_path = extract_sqlite_path(url)

    if reset and db_path is not None and db_path.exists():
        db_path.unlink()

    engine = create_sqlite_engine(url, read_only=False)
    try:
        if reset:
            Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)

        with engine.connect() as conn:
            existing_orders = conn.execute(text("SELECT COUNT(*) FROM orders")).scalar_one()

        if existing_orders > 0 and not reset:
            summary = collect_db_summary(engine)
            summary["seeded"] = False
            return summary

        # Seed both global random and isolated RNG for 100% reproducibility
        random.seed(seed)
        rng = random.Random(seed)

        stores = _build_stores()
        categories = _build_categories()
        products = _build_products(rng, num_products=180)
        customers = _build_customers(rng, num_customers=2000)
        orders, order_items, payments, returns = _build_transactions(
            rng=rng,
            num_orders=num_orders,
            stores=stores,
            customers=customers,
            products=products,
        )

        # Bulk insert in FK-safe parent-before-child order inside a single transaction
        with engine.begin() as conn:
            _bulk_insert_chunks(conn, Region, REGIONS_DATA)
            _bulk_insert_chunks(conn, Store, stores)
            _bulk_insert_chunks(conn, Customer, customers)
            # Parent categories first, then child categories (self-FK)
            parent_cats = [c for c in categories if c["parent_category_id"] is None]
            child_cats = [c for c in categories if c["parent_category_id"] is not None]
            _bulk_insert_chunks(conn, Category, parent_cats)
            _bulk_insert_chunks(conn, Category, child_cats)
            _bulk_insert_chunks(conn, Product, products)
            _bulk_insert_chunks(conn, Promotion, PROMOTIONS_DATA)
            _bulk_insert_chunks(conn, Order, orders)
            _bulk_insert_chunks(conn, OrderItem, order_items)
            _bulk_insert_chunks(conn, Payment, payments)
            _bulk_insert_chunks(conn, Return, returns)

        summary = collect_db_summary(engine)
        summary["seeded"] = True
        return summary
    finally:
        engine.dispose()


def collect_db_summary(engine: Engine) -> dict[str, Any]:
    """Query the seeded SQLite database for row counts and business-trap metrics."""
    with engine.connect() as conn:
        table_counts = {
            table_name: conn.execute(text(f"SELECT COUNT(*) FROM {table_name}")).scalar_one()
            for table_name in ALL_TABLE_NAMES
        }

        fk_violations = conn.execute(text("PRAGMA foreign_key_check")).fetchall()

        date_stats = conn.execute(
            text(
                """
                SELECT
                    MIN(order_date) AS min_date,
                    MAX(order_date) AS max_date,
                    COUNT(DISTINCT strftime('%Y-%m', order_date)) AS distinct_months
                FROM orders
                """
            )
        ).mappings().one()

        price_diff_count = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM order_items oi
                JOIN products p ON p.product_id = oi.product_id
                WHERE oi.unit_price != p.list_price
                """
            )
        ).scalar_one()

        cancelled_orders = conn.execute(
            text("SELECT COUNT(*) FROM orders WHERE status = 'cancelled'")
        ).scalar_one()

        null_promo_orders = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM orders
                WHERE promotion_id IS NULL AND order_discount_amount IS NULL
                """
            )
        ).scalar_one()

        null_line_discount_items = conn.execute(
            text("SELECT COUNT(*) FROM order_items WHERE line_discount IS NULL")
        ).scalar_one()

        split_payment_orders = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM (
                    SELECT order_id
                    FROM payments
                    GROUP BY order_id
                    HAVING COUNT(*) >= 2
                )
                """
            )
        ).scalar_one()

        duplicate_name_groups = conn.execute(
            text(
                """
                SELECT COUNT(*)
                FROM (
                    SELECT full_name
                    FROM customers
                    GROUP BY full_name
                    HAVING COUNT(DISTINCT customer_id) >= 2
                )
                """
            )
        ).scalar_one()

        return_status_rows = conn.execute(
            text(
                """
                SELECT return_status, COUNT(*) AS cnt, ROUND(COALESCE(SUM(refund_amount), 0), 2) AS total_refund
                FROM returns
                GROUP BY return_status
                """
            )
        ).mappings().all()
        returns_by_status = {
            row["return_status"]: {"count": row["cnt"], "total_refund": float(row["total_refund"])}
            for row in return_status_rows
        }

        returned_orders_count = conn.execute(
            text("SELECT COUNT(DISTINCT order_id) FROM returns")
        ).scalar_one()

        # Canonical Net Revenue formula from SPEC.md (CTE avoids join fan-out)
        revenue_row = conn.execute(
            text(
                """
                WITH order_items_agg AS (
                    SELECT
                        order_id,
                        SUM(quantity * unit_price) AS gross_sales,
                        SUM(quantity * unit_price - COALESCE(line_discount, 0)) AS items_net
                    FROM order_items
                    GROUP BY order_id
                ),
                approved_returns_agg AS (
                    SELECT
                        order_id,
                        SUM(refund_amount) AS approved_refund
                    FROM returns
                    WHERE return_status = 'approved'
                    GROUP BY order_id
                )
                SELECT
                    ROUND(SUM(oia.gross_sales), 2) AS gross_sales_non_cancelled,
                    ROUND(
                        SUM(oia.items_net - COALESCE(o.order_discount_amount, 0))
                        - COALESCE(SUM(ar.approved_refund), 0),
                        2
                    ) AS net_revenue
                FROM orders o
                JOIN order_items_agg oia ON oia.order_id = o.order_id
                LEFT JOIN approved_returns_agg ar ON ar.order_id = o.order_id
                WHERE o.status != 'cancelled'
                """
            )
        ).mappings().one()

    total_orders = table_counts["orders"] or 1
    total_items = table_counts["order_items"] or 1

    return {
        "table_counts": table_counts,
        "foreign_key_violations": len(fk_violations),
        "date_range": {
            "min_date": str(date_stats["min_date"]),
            "max_date": str(date_stats["max_date"]),
            "distinct_months": int(date_stats["distinct_months"]),
        },
        "traps": {
            "price_diff_items": int(price_diff_count),
            "price_diff_pct": round(price_diff_count * 100.0 / total_items, 2),
            "cancelled_orders": int(cancelled_orders),
            "cancelled_orders_pct": round(cancelled_orders * 100.0 / total_orders, 2),
            "null_promo_orders": int(null_promo_orders),
            "null_promo_orders_pct": round(null_promo_orders * 100.0 / total_orders, 2),
            "null_line_discount_items": int(null_line_discount_items),
            "null_line_discount_pct": round(null_line_discount_items * 100.0 / total_items, 2),
            "split_payment_orders": int(split_payment_orders),
            "split_payment_orders_pct": round(split_payment_orders * 100.0 / total_orders, 2),
            "duplicate_name_groups": int(duplicate_name_groups),
            "returned_orders_count": int(returned_orders_count),
            "returns_by_status": returns_by_status,
        },
        "financials": {
            "gross_sales_non_cancelled": float(revenue_row["gross_sales_non_cancelled"] or 0.0),
            "net_revenue": float(revenue_row["net_revenue"] or 0.0),
        },
    }


def _print_summary(summary: dict[str, Any], elapsed_s: float) -> None:
    status_label = "SEEDED NEW DATABASE" if summary.get("seeded") else "EXISTING DATABASE KEPT (use --reset to rebuild)"
    print(f"\n=== Retail Text-to-SQL Database Summary ({status_label}) ===")
    print(f"Elapsed: {elapsed_s:.2f}s | Foreign key violations: {summary['foreign_key_violations']}")
    print("\n--- Table Row Counts ---")
    print(f"{'Table':<18} {'Rows':>10}")
    print("-" * 30)
    for table_name in ALL_TABLE_NAMES:
        print(f"{table_name:<18} {summary['table_counts'][table_name]:>10,}")

    dr = summary["date_range"]
    traps = summary["traps"]
    fin = summary["financials"]
    print("\n--- Business Traps & Data Verification ---")
    print(f"Order date range         : {dr['min_date']} -> {dr['max_date']} ({dr['distinct_months']} months)")
    print(f"unit_price != list_price : {traps['price_diff_items']:,} items ({traps['price_diff_pct']:.2f}%)")
    print(f"Cancelled orders         : {traps['cancelled_orders']:,} orders ({traps['cancelled_orders_pct']:.2f}%)")
    print(f"NULL promo & order_disc  : {traps['null_promo_orders']:,} orders ({traps['null_promo_orders_pct']:.2f}%)")
    print(f"NULL line_discount       : {traps['null_line_discount_items']:,} items ({traps['null_line_discount_pct']:.2f}%)")
    print(f"Split payment orders (>=2): {traps['split_payment_orders']:,} orders ({traps['split_payment_orders_pct']:.2f}%)")
    print(f"Duplicate customer names : {traps['duplicate_name_groups']:,} shared full_name groups")
    print(f"Orders with returns      : {traps['returned_orders_count']:,} orders")
    for status_key in ("approved", "pending", "rejected"):
        info = traps["returns_by_status"].get(status_key, {"count": 0, "total_refund": 0.0})
        print(f"  - return_status={status_key:<8}: {info['count']:,} rows | refund={info['total_refund']:,.2f}")
    print(f"Gross Sales (non-cancel) : {fin['gross_sales_non_cancelled']:,.2f}")
    print(f"Canonical Net Revenue    : {fin['net_revenue']:,.2f}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Seed the 10-table 3NF Retail Sales SQLite database deterministically."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete/drop existing database and recreate from scratch.",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="Override DATABASE_URL from environment/.env.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for deterministic data generation (default: 42).",
    )
    parser.add_argument(
        "--orders",
        type=int,
        default=10_000,
        help="Number of orders to generate (default: 10000).",
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    summary = seed_database(
        database_url=args.database_url,
        reset=args.reset,
        seed=args.seed,
        num_orders=args.orders,
    )
    elapsed = time.perf_counter() - t0
    _print_summary(summary, elapsed)


if __name__ == "__main__":
    main()
