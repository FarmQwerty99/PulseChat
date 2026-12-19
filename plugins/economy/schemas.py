from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TopupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int = Field(ge=1, le=1_000_000)
    card_number: str = Field(min_length=4, max_length=24)


class TransferPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=2, max_length=64)  # @username или #public_id
    amount: int = Field(ge=1, le=1_000_000)


class TransferExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient_user_id: int = Field(gt=0)
    amount: int = Field(ge=1, le=1_000_000)


class BuyItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: int = Field(gt=0)


class EquipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "profile_bg",
        "avatar_frame",
        "nick_style",
        "prefix",
        "message_bg",
        "message_effect",
    ]
    inventory_item_id: int | None = None  # None = "Без персы"


class CreateListingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inventory_item_id: int = Field(gt=0)
    price: int = Field(ge=1, le=100_000_000)


class CreateTradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    listing_id: int = Field(gt=0)


class DisputeTradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500)


class ResolveDisputeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["release_to_seller", "refund_to_buyer"]


class AdminGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: int = Field(gt=0)
    amount: int = Field(ge=1, le=10_000_000)
    reason: str = Field(default="admin_grant", max_length=200)


class WalletResponse(BaseModel):
    user_id: int
    balance: int
    escrow_locked: int
    has_transfer_license: bool
    transfer_fee_bps: int
    license_price: int


class TransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    amount: int
    balance_after: int
    tx_type: str
    ref_type: str | None
    ref_id: int | None
    meta: dict[str, Any] | None
    created_at: datetime