"""SQLAlchemy 2.x ORM models for the 10-table 3NF Retail Sales database."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base declarative class for all retail database models."""


class Region(Base):
    __tablename__ = "regions"

    region_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    region_code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    region_name: Mapped[str] = mapped_column(Text, nullable=False)
    country: Mapped[str] = mapped_column(
        Text, nullable=False, default="VN", server_default=text("'VN'")
    )

    stores: Mapped[list["Store"]] = relationship(back_populates="region")


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (
        CheckConstraint(
            "store_type IN ('flagship', 'mall', 'street', 'online')",
            name="ck_stores_store_type",
        ),
        Index("ix_stores_region_id", "region_id"),
        Index("ix_stores_city", "city"),
    )

    store_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    region_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("regions.region_id"), nullable=False
    )
    store_code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    store_name: Mapped[str] = mapped_column(Text, nullable=False)
    store_type: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(Text, nullable=False)
    opened_date: Mapped[date] = mapped_column(Date, nullable=False)

    region: Mapped["Region"] = relationship(back_populates="stores")
    orders: Mapped[list["Order"]] = relationship(back_populates="store")


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            "segment IN ('standard', 'silver', 'gold', 'vip')",
            name="ck_customers_segment",
        ),
        Index("ix_customers_full_name", "full_name"),
        Index("ix_customers_segment", "segment"),
        Index("ix_customers_city", "city"),
    )

    customer_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    full_name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    phone: Mapped[str] = mapped_column(Text, nullable=False)
    segment: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    orders: Mapped[list["Order"]] = relationship(back_populates="customer")


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        Index("ix_categories_parent_category_id", "parent_category_id"),
        Index("ix_categories_department", "department"),
    )

    category_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_category_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("categories.category_id"), nullable=True
    )
    category_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    department: Mapped[str] = mapped_column(Text, nullable=False)

    parent: Mapped[Optional["Category"]] = relationship(
        remote_side="Category.category_id", back_populates="children"
    )
    children: Mapped[list["Category"]] = relationship(back_populates="parent")
    products: Mapped[list["Product"]] = relationship(back_populates="category")


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("list_price > 0", name="ck_products_list_price"),
        CheckConstraint("unit_cost >= 0", name="ck_products_unit_cost"),
        Index("ix_products_category_id", "category_id"),
        Index("ix_products_brand", "brand"),
    )

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("categories.category_id"), nullable=False
    )
    sku: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    product_name: Mapped[str] = mapped_column(Text, nullable=False)
    brand: Mapped[str] = mapped_column(Text, nullable=False)
    list_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )

    category: Mapped["Category"] = relationship(back_populates="products")
    order_items: Mapped[list["OrderItem"]] = relationship(back_populates="product")


class Promotion(Base):
    __tablename__ = "promotions"
    __table_args__ = (
        CheckConstraint(
            "discount_type IN ('percent', 'fixed')",
            name="ck_promotions_discount_type",
        ),
        CheckConstraint("discount_value > 0", name="ck_promotions_discount_value"),
        CheckConstraint("end_date >= start_date", name="ck_promotions_date_range"),
        Index("ix_promotions_dates", "start_date", "end_date"),
    )

    promotion_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promo_code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    promo_name: Mapped[str] = mapped_column(Text, nullable=False)
    discount_type: Mapped[str] = mapped_column(Text, nullable=False)
    discount_value: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    orders: Mapped[list["Order"]] = relationship(back_populates="promotion")


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "status IN ('completed', 'pending', 'cancelled', 'partially_returned', 'returned')",
            name="ck_orders_status",
        ),
        CheckConstraint(
            "order_discount_amount IS NULL OR order_discount_amount >= 0",
            name="ck_orders_discount_non_negative",
        ),
        CheckConstraint("shipping_fee >= 0", name="ck_orders_shipping_non_negative"),
        CheckConstraint(
            "channel IN ('in_store', 'web', 'app')",
            name="ck_orders_channel",
        ),
        Index("ix_orders_customer_id", "customer_id"),
        Index("ix_orders_store_id", "store_id"),
        Index("ix_orders_promotion_id", "promotion_id"),
        Index("ix_orders_order_date", "order_date"),
        Index("ix_orders_status", "status"),
        Index("ix_orders_channel", "channel"),
        Index("ix_orders_date_status", "order_date", "status"),
    )

    order_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_number: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    customer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("customers.customer_id"), nullable=False
    )
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.store_id"), nullable=False
    )
    promotion_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("promotions.promotion_id"), nullable=True
    )
    order_date: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    order_discount_amount: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    shipping_fee: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    channel: Mapped[str] = mapped_column(Text, nullable=False)

    customer: Mapped["Customer"] = relationship(back_populates="orders")
    store: Mapped["Store"] = relationship(back_populates="orders")
    promotion: Mapped[Optional["Promotion"]] = relationship(back_populates="orders")
    order_items: Mapped[list["OrderItem"]] = relationship(back_populates="order")
    payments: Mapped[list["Payment"]] = relationship(back_populates="order")
    returns: Mapped[list["Return"]] = relationship(back_populates="order")


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_quantity"),
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price"),
        CheckConstraint(
            "line_discount IS NULL OR line_discount >= 0",
            name="ck_order_items_line_discount",
        ),
        Index("ix_order_items_order_id", "order_id"),
        Index("ix_order_items_product_id", "product_id"),
    )

    order_item_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.order_id"), nullable=False
    )
    product_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("products.product_id"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    line_discount: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)

    order: Mapped["Order"] = relationship(back_populates="order_items")
    product: Mapped["Product"] = relationship(back_populates="order_items")
    returns: Mapped[list["Return"]] = relationship(back_populates="order_item")


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "payment_method IN ('cash', 'credit_card', 'debit_card', 'e_wallet', 'gift_card', 'bank_transfer')",
            name="ck_payments_method",
        ),
        CheckConstraint(
            "payment_status IN ('captured', 'pending', 'failed', 'refunded')",
            name="ck_payments_status",
        ),
        CheckConstraint("amount >= 0", name="ck_payments_amount"),
        Index("ix_payments_order_id", "order_id"),
        Index("ix_payments_payment_method", "payment_method"),
        Index("ix_payments_payment_status", "payment_status"),
        Index("ix_payments_paid_at", "paid_at"),
    )

    payment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.order_id"), nullable=False
    )
    payment_method: Mapped[str] = mapped_column(Text, nullable=False)
    payment_status: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    paid_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    order: Mapped["Order"] = relationship(back_populates="payments")


class Return(Base):
    __tablename__ = "returns"
    __table_args__ = (
        CheckConstraint("returned_quantity > 0", name="ck_returns_quantity"),
        CheckConstraint("refund_amount >= 0", name="ck_returns_refund_amount"),
        CheckConstraint(
            "reason IN ('damaged', 'wrong_item', 'size_issue', 'customer_remorse', 'defective')",
            name="ck_returns_reason",
        ),
        CheckConstraint(
            "return_status IN ('approved', 'pending', 'rejected')",
            name="ck_returns_status",
        ),
        Index("ix_returns_order_id", "order_id"),
        Index("ix_returns_order_item_id", "order_item_id"),
        Index("ix_returns_return_date", "return_date"),
        Index("ix_returns_return_status", "return_status"),
    )

    return_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("orders.order_id"), nullable=False
    )
    order_item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("order_items.order_item_id"), nullable=False
    )
    return_date: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    returned_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    refund_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    return_status: Mapped[str] = mapped_column(Text, nullable=False)

    order: Mapped["Order"] = relationship(back_populates="returns")
    order_item: Mapped["OrderItem"] = relationship(back_populates="returns")


ALL_TABLE_NAMES: tuple[str, ...] = (
    "regions",
    "stores",
    "customers",
    "categories",
    "products",
    "promotions",
    "orders",
    "order_items",
    "payments",
    "returns",
)
