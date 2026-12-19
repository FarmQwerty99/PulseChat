from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from models import ChatMember
from models.economy import CosmeticItem, MarketListing, TradeDeal, UserInventory, WalletTransaction
from models.user import User
from plugins.auth.dependencies import get_current_user
from plugins.economy.schemas import (
    AdminGrantRequest,
    BuyItemRequest,
    CreateListingRequest,
    CreateTradeRequest,
    DisputeTradeRequest,
    EquipRequest,
    ResolveDisputeRequest,
    TopupRequest,
    TransferExecuteRequest,
    TransferPreviewRequest,
    WalletResponse,
)
from plugins.economy.service import EconomyService

router = APIRouter()


def _idem_key(header_key: str | None) -> str:
    return (header_key or "").strip() or f"auto:{secrets.token_hex(16)}"


def _require_staff(user: User) -> None:
    if user.global_role not in ("moderator", "admin", "superadmin"):
        raise HTTPException(status_code=403, detail="Доступно только модераторам и администраторам.")


@router.get("/wallet", response_model=WalletResponse)
async def get_wallet(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WalletResponse:
    svc = EconomyService(db)
    wallet = await svc.get_or_create_wallet(user.id)
    await db.commit()
    return WalletResponse(
        user_id=user.id,
        balance=wallet.balance,
        escrow_locked=wallet.escrow_locked,
        has_transfer_license=wallet.has_transfer_license,
        transfer_fee_bps=await svc.get_setting("transfer_fee_bps", 500),
        license_price=await svc.get_setting("license_price", 10000),
    )


@router.get("/transactions")
async def get_transactions(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(WalletTransaction)
            .where(WalletTransaction.user_id == user.id)
            .order_by(desc(WalletTransaction.id))
            .limit(50)
        )
    ).all()
    return [
        {
            "id": r.id,
            "amount": r.amount,
            "balance_after": r.balance_after,
            "tx_type": r.tx_type,
            "meta": r.meta,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@router.post("/topup")
async def topup(
    payload: TopupRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    svc = EconomyService(db)
    wallet = await svc.topup_test(user.id, payload.amount, _idem_key(idempotency_key))
    return {"ok": True, "balance": wallet.balance}


@router.post("/transfer/preview")
async def transfer_preview(
    payload: TransferPreviewRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    svc = EconomyService(db)
    return await svc.transfer_preview(user.id, payload.target, payload.amount)


@router.post("/transfer/execute")
async def transfer_execute(
    payload: TransferExecuteRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    cache = getattr(request.app.state, "cache", None)
    svc = EconomyService(db, cache=cache)
    return await svc.transfer_execute(
        user.id, payload.recipient_user_id, payload.amount, _idem_key(idempotency_key)
    )


@router.get("/catalog")
async def get_catalog(
    kind: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(CosmeticItem).where(CosmeticItem.is_active.is_(True))
    if kind:
        stmt = stmt.where(CosmeticItem.kind == kind)
    rows = (await db.scalars(stmt.order_by(CosmeticItem.kind, CosmeticItem.price))).all()
    return [
        {
            "id": i.id,
            "slug": i.slug,
            "title": i.title,
            "description": i.description,
            "kind": i.kind,
            "rarity": i.rarity,
            "price": i.price,
            "is_tradable": i.is_tradable,
            "max_supply": i.max_supply,
            "minted_count": i.minted_count,
            "style_payload": i.style_payload,
        }
        for i in rows
    ]


@router.post("/shop/buy")
async def buy_item(
    payload: BuyItemRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    cache = getattr(request.app.state, "cache", None)
    svc = EconomyService(db, cache=cache)
    return await svc.buy_item(user.id, payload.item_id, _idem_key(idempotency_key))


@router.get("/inventory")
async def get_inventory(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(UserInventory, CosmeticItem)
            .join(CosmeticItem, CosmeticItem.id == UserInventory.item_id)
            .where(UserInventory.owner_id == user.id)
            .order_by(desc(UserInventory.id))
        )
    ).all()
    return [
        {
            "inventory_item_id": inv.id,
            "item_id": item.id,
            "title": item.title,
            "kind": item.kind,
            "rarity": item.rarity,
            "is_tradable": item.is_tradable,
            "serial_number": inv.serial_number,
            "is_equipped": inv.is_equipped,
            "is_locked_in_trade": inv.is_locked_in_trade,
            "style_payload": item.style_payload,
        }
        for inv, item in rows
    ]


@router.post("/inventory/equip")
async def equip_item(
    payload: EquipRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    kernel = getattr(request.app.state, "kernel", None)
    cache = kernel.cache if kernel is not None else getattr(request.app.state, "cache", None)
    svc = EconomyService(db, cache=cache)
    result = await svc.equip_item(user.id, payload.kind, payload.inventory_item_id)

    # Инвалидируем кэш списков чатов и рассылаем обновление профиля по WebSocket
    my_chat_ids = list(
        (
            await db.scalars(
                select(ChatMember.chat_id).where(
                    ChatMember.user_id == user.id,
                    ChatMember.is_active.is_(True),
                )
            )
        ).all()
    )
    recipients = {user.id}
    if my_chat_ids:
        peer_ids = (
            await db.scalars(
                select(ChatMember.user_id).where(
                    ChatMember.chat_id.in_(my_chat_ids),
                    ChatMember.is_active.is_(True),
                )
            )
        ).all()
        recipients.update(peer_ids)

    if cache is not None:
        await cache.delete_many(
            [
                f"auth:user:v2:{user.id}",
                *(f"chat:list:v1:{uid}" for uid in recipients),
                *(
                    f"chat:messages:v1:{cid}:{uid}:first50"
                    for cid in my_chat_ids
                    for uid in recipients
                ),
            ]
        )

    if kernel is not None and getattr(kernel, "ws_manager", None) is not None:
        await kernel.ws_manager.send_to_many(
            list(recipients),
            {
                "type": "user.profile.updated",
                "user": {
                    "id": user.id,
                    "display_name": user.display_name,
                    "username": user.username,
                    "avatar_url": user.avatar_url,
                    "bio": user.bio,
                    "equipped_cosmetics": result["equipped_cosmetics"],
                },
            },
        )

    return result
@router.get("/market/listings")
async def list_market(db: AsyncSession = Depends(get_db)) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(MarketListing, UserInventory, CosmeticItem, User)
            .join(UserInventory, UserInventory.id == MarketListing.inventory_item_id)
            .join(CosmeticItem, CosmeticItem.id == UserInventory.item_id)
            .join(User, User.id == MarketListing.seller_id)
            .where(MarketListing.status == "active")
            .order_by(desc(MarketListing.id))
            .limit(100)
        )
    ).all()
    return [
        {
            "listing_id": lst.id,
            "price": lst.price,
            "created_at": lst.created_at.isoformat(),
            "seller": {"id": seller.id, "username": seller.username, "display_name": seller.display_name},
            "item": {
                "title": item.title,
                "kind": item.kind,
                "rarity": item.rarity,
                "serial_number": inv.serial_number,
                "style_payload": item.style_payload,
            },
        }
        for lst, inv, item, seller in rows
    ]


@router.post("/market/listings")
async def create_listing(
    payload: CreateListingRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    svc = EconomyService(db, cache=getattr(request.app.state, "cache", None))
    return await svc.create_listing(user.id, payload.inventory_item_id, payload.price)


@router.post("/trades")
async def create_trade(
    payload: CreateTradeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    svc = EconomyService(db, cache=getattr(request.app.state, "cache", None))
    return await svc.create_escrow_trade(user.id, payload.listing_id, _idem_key(idempotency_key))


@router.post("/trades/{deal_id}/confirm")
async def confirm_trade(
    deal_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    svc = EconomyService(db, cache=getattr(request.app.state, "cache", None))
    return await svc.confirm_trade(user.id, deal_id)


@router.post("/trades/{deal_id}/dispute")
async def dispute_trade(
    deal_id: int,
    payload: DisputeTradeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    svc = EconomyService(db)
    return await svc.open_dispute(user.id, deal_id, payload.reason)


@router.post("/trades/{deal_id}/resolve")
async def resolve_trade(
    deal_id: int,
    payload: ResolveDisputeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_staff(user)
    svc = EconomyService(db, cache=getattr(request.app.state, "cache", None))
    return await svc.resolve_dispute(user.id, deal_id, payload.resolution)


@router.post("/admin/grant")
async def admin_grant(
    payload: AdminGrantRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_staff(user)
    svc = EconomyService(db, cache=getattr(request.app.state, "cache", None))
    tx = await svc._credit_wallet(
        payload.user_id,
        payload.amount,
        idempotency_key=f"admin:{user.id}:{secrets.token_hex(8)}",
        tx_type="admin_grant",
        ref_type="admin",
        ref_id=user.id,
        meta={"reason": payload.reason},
    )
    await db.commit()
    return {"ok": True, "user_id": payload.user_id, "balance": tx.balance_after}