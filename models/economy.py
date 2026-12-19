from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, utc_now


class EconomySetting(Base):
    """Динамические настройки экономики без хардкода (комиссия в bps, цена лицензии)."""
    __tablename__ = "economy_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_int: Mapped[int] = mapped_column(BigInteger, nullable=False)
    description: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (
        CheckConstraint("balance >= 0", name="wallet_balance_non_negative"),
        CheckConstraint("escrow_locked >= 0", name="wallet_escrow_non_negative"),
    )

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    balance: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    escrow_locked: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    has_transfer_license: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class WalletTransaction(Base):
    """Неизменяемая бухгалтерская книга (Ledger) с защитой от дублей по idempotency_key."""
    __tablename__ = "wallet_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tx_type: Mapped[str] = mapped_column(String(32), index=True)
    ref_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True
    )


class CosmeticItem(Base):
    """Готовый каталог персонализации в БД (безопасные ключи стилей, без сырого CSS)."""
    __tablename__ = "cosmetics_catalog"
    __table_args__ = (
        CheckConstraint("price >= 0", name="cosmetic_price_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # kind: profile_bg | avatar_frame | nick_style | prefix | message_bg | message_effect | case | license
    rarity: Mapped[str] = mapped_column(String(24), default="common")
    # rarity: free | common | rare | epic | mythic | unique
    price: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    is_tradable: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    max_supply: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minted_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    style_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class UserInventory(Base):
    __tablename__ = "user_inventory"
    __table_args__ = (
        UniqueConstraint("owner_id", "item_id", "serial_number", name="uq_inv_owner_item_serial"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cosmetics_catalog.id", ondelete="RESTRICT"), index=True
    )
    owner_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    serial_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_equipped: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    is_locked_in_trade: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class MarketListing(Base):
    """Выставленные игроками предметы на торговую площадку."""
    __tablename__ = "market_listings"
    __table_args__ = (
        CheckConstraint("price > 0", name="market_price_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seller_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    inventory_item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user_inventory.id", ondelete="RESTRICT"), unique=True
    )
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    # status: active | sold | cancelled
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True
    )


class TradeDeal(Base):
    """Эскроу-сделка (гарант) с заморозкой Пульсов и возможностью подключения арбитра."""
    __tablename__ = "trade_deals"
    __table_args__ = (
        CheckConstraint("price > 0", name="trade_price_positive"),
        CheckConstraint("fee >= 0", name="trade_fee_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    buyer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    seller_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    inventory_item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user_inventory.id", ondelete="RESTRICT"), index=True
    )
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fee: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="funded", index=True)
    # status: funded | completed | cancelled | disputed
    buyer_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    seller_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    arbiter_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    dispute_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )