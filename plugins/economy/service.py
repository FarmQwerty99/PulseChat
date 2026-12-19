from __future__ import annotations

import secrets
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.economy import (
    CosmeticItem,
    EconomySetting,
    MarketListing,
    TradeDeal,
    UserInventory,
    Wallet,
    WalletTransaction,
)
from models.user import User

DEFAULT_SETTINGS: list[tuple[str, int, str]] = [
    ("transfer_fee_bps", 500, "Комиссия за перевод и сделки в базисных пунктах (500 = 5%)"),
    ("license_price", 10000, "Цена разовой лицензии на переводы Пульсов"),
]

SEED_CATALOG: list[dict[str, Any]] = [
    {
        "slug": "license_transfer",
        "title": "Лицензия на переводы",
        "description": "Разовая покупка навсегда: открывает переводы Пульсов другим пользователям.",
        "kind": "license",
        "rarity": "unique",
        "price": 10000,
        "is_tradable": False,
        "max_supply": None,
        "style_payload": {"icon": "key"},
    },
    {
        "slug": "case_pulse_starter",
        "title": "Кейс Pulse Starter",
        "description": "Шанс выбить редкую или мифическую персонализацию. Выпавший предмет можно надевать или продать.",
        "kind": "case",
        "rarity": "rare",
        "price": 350,
        "is_tradable": False,
        "max_supply": None,
        "style_payload": {"pool": "starter"},
    },
    {
        "slug": "frame_none_free",
        "title": "Базовый неон",
        "description": "Лёгкая фиолетовая рамка аватарки.",
        "kind": "avatar_frame",
        "rarity": "free",
        "price": 0,
        "is_tradable": False,
        "max_supply": None,
        "style_payload": {"css_class": "pc-frame-neon"},
    },
    {
        "slug": "frame_gold",
        "title": "Золотая корона",
        "description": "Сияющая золотая рамка аватарки.",
        "kind": "avatar_frame",
        "rarity": "epic",
        "price": 1200,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"css_class": "pc-frame-gold"},
    },
    {
        "slug": "frame_cyber_unique",
        "title": "Кибер-пульс #Лимит",
        "description": "Лимитированная анимированная рамка (всего 10 шт. на сервере).",
        "kind": "avatar_frame",
        "rarity": "unique",
        "price": 15000,
        "is_tradable": True,
        "max_supply": 10,
        "style_payload": {"css_class": "pc-frame-cyber"},
    },
    {
        "slug": "nick_gradient_cyber",
        "title": "Перелив Киберпанк",
        "description": "Плавный неоновый градиент на нике везде в чате и профиле.",
        "kind": "nick_style",
        "rarity": "rare",
        "price": 600,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"css_class": "pc-nick-cyber"},
    },
    {
        "slug": "nick_shimmer_gold",
        "title": "Золотой перелив",
        "description": "Анимированный золотой перелив ника.",
        "kind": "nick_style",
        "rarity": "mythic",
        "price": 3500,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"css_class": "pc-nick-gold"},
    },
    {
        "slug": "prefix_vip",
        "title": "[VIP]",
        "description": "Статусный префикс рядом с именем.",
        "kind": "prefix",
        "rarity": "rare",
        "price": 500,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"label": "VIP", "css_class": "pc-prefix-vip"},
    },
    {
        "slug": "prefix_og",
        "title": "[OG]",
        "description": "Легендарный префикс раннего игрока.",
        "kind": "prefix",
        "rarity": "mythic",
        "price": 2500,
        "is_tradable": True,
        "max_supply": 50,
        "style_payload": {"label": "OG", "css_class": "pc-prefix-og"},
    },
    {
        "slug": "bg_aurora",
        "title": "Северное сияние",
        "description": "Глубокий тёмно-бирюзовый фон профиля.",
        "kind": "profile_bg",
        "rarity": "common",
        "price": 250,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"css_class": "pc-bg-aurora"},
    },
    {
        "slug": "msg_bg_midnight",
        "title": "Полночный пузырь",
        "description": "Стильный градиентный фон твоих сообщений.",
        "kind": "message_bg",
        "rarity": "rare",
        "price": 700,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"css_class": "pc-msg-midnight"},
    },
    {
        "slug": "msg_fx_glow",
        "title": "Неоновое свечение",
        "description": "Мягкий эффект свечения вокруг сообщений.",
        "kind": "message_effect",
        "rarity": "epic",
        "price": 1500,
        "is_tradable": True,
        "max_supply": None,
        "style_payload": {"css_class": "pc-msg-fx-glow"},
    },
]


def calc_fee(amount: int, fee_bps: int) -> int:
    """Банковский расчёт комиссии с округлением вверх (CEIL), без float."""
    if amount <= 0 or fee_bps <= 0:
        return 0
    return (amount * fee_bps + 9999) // 10000


async def ensure_economy_seeded(session: AsyncSession) -> None:
    for key, value_int, description in DEFAULT_SETTINGS:
        existing = await session.get(EconomySetting, key)
        if not existing:
            session.add(EconomySetting(key=key, value_int=value_int, description=description))

    for item_data in SEED_CATALOG:
        existing_item = await session.scalar(
            select(CosmeticItem).where(CosmeticItem.slug == item_data["slug"])
        )
        if not existing_item:
            session.add(CosmeticItem(**item_data))

    await session.commit()


class EconomyService:
    def __init__(self, session: AsyncSession, cache: Any | None = None) -> None:
        self.session = session
        self.cache = cache

    async def get_setting(self, key: str, default: int) -> int:
        row = await self.session.get(EconomySetting, key)
        return int(row.value_int) if row else default

    async def get_or_create_wallet(self, user_id: int) -> Wallet:
        wallet = await self.session.get(Wallet, user_id)
        if wallet is None:
            wallet = Wallet(user_id=user_id, balance=0, escrow_locked=0, has_transfer_license=False)
            self.session.add(wallet)
            try:
                await self.session.flush()
            except IntegrityError:
                await self.session.rollback()
                wallet = await self.session.get(Wallet, user_id)
                if wallet is None:
                    raise
        return wallet

    async def _invalidate_user_cache(self, user_id: int) -> None:
        if self.cache is not None:
            try:
                await self.cache.delete(f"auth:user:v2:{user_id}")
            except Exception:
                pass

    async def _check_idempotency(self, key: str) -> WalletTransaction | None:
        return await self.session.scalar(
            select(WalletTransaction).where(WalletTransaction.idempotency_key == key)
        )

    async def _credit_wallet(
        self,
        user_id: int,
        amount: int,
        *,
        idempotency_key: str,
        tx_type: str,
        ref_type: str | None = None,
        ref_id: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> WalletTransaction:
        if amount <= 0:
            raise HTTPException(status_code=400, detail="Сумма должна быть больше нуля.")
        await self.get_or_create_wallet(user_id)
        result = await self.session.execute(
            update(Wallet)
            .where(Wallet.user_id == user_id)
            .values(balance=Wallet.balance + amount)
            .returning(Wallet.balance)
        )
        new_balance = result.scalar_one()
        tx = WalletTransaction(
            idempotency_key=idempotency_key,
            user_id=user_id,
            amount=amount,
            balance_after=int(new_balance),
            tx_type=tx_type,
            ref_type=ref_type,
            ref_id=ref_id,
            meta=meta,
        )
        self.session.add(tx)
        await self.session.flush()
        return tx

    async def _debit_wallet(
        self,
        user_id: int,
        amount: int,
        *,
        idempotency_key: str,
        tx_type: str,
        ref_type: str | None = None,
        ref_id: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> WalletTransaction:
        if amount <= 0:
            raise HTTPException(status_code=400, detail="Сумма должна быть больше нуля.")
        await self.get_or_create_wallet(user_id)
        result = await self.session.execute(
            update(Wallet)
            .where(and_(Wallet.user_id == user_id, Wallet.balance >= amount))
            .values(balance=Wallet.balance - amount)
            .returning(Wallet.balance)
        )
        new_balance = result.scalar_one_or_none()
        if new_balance is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Недостаточно Пульсов на балансе.",
            )
        tx = WalletTransaction(
            idempotency_key=idempotency_key,
            user_id=user_id,
            amount=-amount,
            balance_after=int(new_balance),
            tx_type=tx_type,
            ref_type=ref_type,
            ref_id=ref_id,
            meta=meta,
        )
        self.session.add(tx)
        await self.session.flush()
        return tx

    async def topup_test(self, user_id: int, amount: int, idempotency_key: str) -> Wallet:
        existing = await self._check_idempotency(idempotency_key)
        if existing:
            return await self.get_or_create_wallet(user_id)
        try:
            await self._credit_wallet(
                user_id,
                amount,
                idempotency_key=idempotency_key,
                tx_type="topup",
                meta={"mode": "test_card"},
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await self._invalidate_user_cache(user_id)
        return await self.get_or_create_wallet(user_id)

    async def resolve_target_user(self, target: str) -> User:
        raw = target.strip()
        if raw.startswith("#"):
            pub = raw.removeprefix("#").strip()
            user = await self.session.scalar(select(User).where(User.public_id == pub))
        else:
            uname = raw.removeprefix("@").strip().lower()
            user = await self.session.scalar(select(User).where(User.username == uname))
        if not user or user.is_banned:
            raise HTTPException(status_code=404, detail="Пользователь не найден.")
        return user

    async def transfer_preview(self, sender_id: int, target: str, amount: int) -> dict[str, Any]:
        recipient = await self.resolve_target_user(target)
        if recipient.id == sender_id:
            raise HTTPException(status_code=400, detail="Нельзя перевести Пульсы самому себе.")
        fee_bps = await self.get_setting("transfer_fee_bps", 500)
        fee = calc_fee(amount, fee_bps)
        return {
            "recipient_user_id": recipient.id,
            "recipient_username": recipient.username,
            "recipient_display_name": recipient.display_name,
            "recipient_public_id": recipient.public_id,
            "amount": amount,
            "fee": fee,
            "total": amount + fee,
            "fee_bps": fee_bps,
        }

    async def transfer_execute(
        self, sender_id: int, recipient_user_id: int, amount: int, idempotency_key: str
    ) -> dict[str, Any]:
        existing = await self._check_idempotency(f"{idempotency_key}:out")
        if existing:
            wallet = await self.get_or_create_wallet(sender_id)
            return {"ok": True, "balance": wallet.balance, "duplicate": True}

        if recipient_user_id == sender_id:
            raise HTTPException(status_code=400, detail="Нельзя перевести Пульсы самому себе.")

        try:
            sender_wallet = await self.get_or_create_wallet(sender_id)
            if not sender_wallet.has_transfer_license:
                raise HTTPException(
                    status_code=403,
                    detail="Для перевода Пульсов нужна лицензия (Магазин -> Лицензия на переводы).",
                )
            recipient = await self.session.get(User, recipient_user_id)
            if not recipient or recipient.is_banned:
                raise HTTPException(status_code=404, detail="Получатель не найден.")

            fee_bps = await self.get_setting("transfer_fee_bps", 500)
            fee = calc_fee(amount, fee_bps)
            total = amount + fee

            out_tx = await self._debit_wallet(
                sender_id,
                total,
                idempotency_key=f"{idempotency_key}:out",
                tx_type="transfer_out",
                ref_type="user",
                ref_id=recipient.id,
                meta={"amount": amount, "fee": fee, "fee_bps": fee_bps},
            )
            await self._credit_wallet(
                recipient.id,
                amount,
                idempotency_key=f"{idempotency_key}:in",
                tx_type="transfer_in",
                ref_type="user",
                ref_id=sender_id,
                meta={"amount": amount, "fee_paid_by_sender": fee},
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        await self._invalidate_user_cache(sender_id)
        await self._invalidate_user_cache(recipient_user_id)
        return {
            "ok": True,
            "balance": out_tx.balance_after,
            "amount": amount,
            "fee": fee,
            "total": total,
        }

    async def buy_item(self, user_id: int, item_id: int, idempotency_key: str) -> dict[str, Any]:
        existing = await self._check_idempotency(idempotency_key)
        if existing:
            wallet = await self.get_or_create_wallet(user_id)
            return {"ok": True, "balance": wallet.balance, "duplicate": True}

        try:
            item = await self.session.get(CosmeticItem, item_id)
            if not item or not item.is_active:
                raise HTTPException(status_code=404, detail="Товар не найден.")

            wallet = await self.get_or_create_wallet(user_id)
            if item.kind == "license":
                if wallet.has_transfer_license:
                    raise HTTPException(status_code=400, detail="Лицензия уже приобретена.")
                price = await self.get_setting("license_price", item.price)
                tx = await self._debit_wallet(
                    user_id,
                    price,
                    idempotency_key=idempotency_key,
                    tx_type="license_buy",
                    ref_type="cosmetic",
                    ref_id=item.id,
                )
                await self.session.execute(
                    update(Wallet)
                    .where(Wallet.user_id == user_id)
                    .values(has_transfer_license=True)
                )
                await self.session.commit()
                await self._invalidate_user_cache(user_id)
                return {"ok": True, "balance": tx.balance_after, "license": True}

            if item.max_supply is not None:
                mint_res = await self.session.execute(
                    update(CosmeticItem)
                    .where(
                        and_(
                            CosmeticItem.id == item.id,
                            CosmeticItem.minted_count < item.max_supply,
                        )
                    )
                    .values(minted_count=CosmeticItem.minted_count + 1)
                    .returning(CosmeticItem.minted_count)
                )
                serial = mint_res.scalar_one_or_none()
                if serial is None:
                    raise HTTPException(status_code=409, detail="Лимитированный товар распродан.")
            else:
                serial = None

            if item.price > 0:
                tx = await self._debit_wallet(
                    user_id,
                    item.price,
                    idempotency_key=idempotency_key,
                    tx_type="shop_buy",
                    ref_type="cosmetic",
                    ref_id=item.id,
                )
                new_balance = tx.balance_after
            else:
                already_owned = await self.session.scalar(
                    select(UserInventory).where(
                        and_(
                            UserInventory.owner_id == user_id,
                            UserInventory.item_id == item.id,
                        )
                    )
                )
                if already_owned:
                    raise HTTPException(status_code=400, detail="Бесплатный предмет уже в инвентаре.")
                new_balance = wallet.balance

            # Если это кейс — сразу крутим дроп из каталога
            if item.kind == "case":
                dropped = await self._roll_case_item()
                if dropped is None:
                    raise HTTPException(status_code=500, detail="Пул кейса пуст.")
                inv = UserInventory(
                    item_id=dropped.id,
                    owner_id=user_id,
                    serial_number=None,
                )
                self.session.add(inv)
                await self.session.commit()
                return {
                    "ok": True,
                    "balance": new_balance,
                    "case_drop": {
                        "id": dropped.id,
                        "title": dropped.title,
                        "kind": dropped.kind,
                        "rarity": dropped.rarity,
                        "style_payload": dropped.style_payload,
                    },
                }

            inv = UserInventory(item_id=item.id, owner_id=user_id, serial_number=serial)
            self.session.add(inv)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        await self._invalidate_user_cache(user_id)
        return {"ok": True, "balance": new_balance, "inventory_item_id": inv.id}

    async def _roll_case_item(self) -> CosmeticItem | None:
        pool = list(
            (
                await self.session.scalars(
                    select(CosmeticItem).where(
                        and_(
                            CosmeticItem.is_active.is_(True),
                            CosmeticItem.is_tradable.is_(True),
                            CosmeticItem.kind.notin_(["case", "license"]),
                            CosmeticItem.max_supply.is_(None),
                        )
                    )
                )
            ).all()
        )
        if not pool:
            return None
        weights = {"common": 55, "rare": 30, "epic": 12, "mythic": 3}
        weighted: list[CosmeticItem] = []
        for item in pool:
            w = weights.get(item.rarity, 10)
            weighted.extend([item] * w)
        return secrets.choice(weighted)

    async def equip_item(
        self, user_id: int, kind: str, inventory_item_id: int | None
    ) -> dict[str, Any]:
        try:
            # Снимаем все текущие предметы этого типа у пользователя
            owned_ids = list(
                (
                    await self.session.scalars(
                        select(UserInventory.id)
                        .join(CosmeticItem, CosmeticItem.id == UserInventory.item_id)
                        .where(
                            and_(
                                UserInventory.owner_id == user_id,
                                CosmeticItem.kind == kind,
                            )
                        )
                    )
                ).all()
            )
            if owned_ids:
                await self.session.execute(
                    update(UserInventory)
                    .where(UserInventory.id.in_(owned_ids))
                    .values(is_equipped=False)
                )

            if inventory_item_id is not None:
                inv = await self.session.get(UserInventory, inventory_item_id)
                if not inv or inv.owner_id != user_id:
                    raise HTTPException(status_code=404, detail="Предмет не найден в инвентаре.")
                if inv.is_locked_in_trade:
                    raise HTTPException(
                        status_code=400,
                        detail="Предмет сейчас выставлен на продажу или участвует в сделке.",
                    )
                item = await self.session.get(CosmeticItem, inv.item_id)
                if not item or item.kind != kind:
                    raise HTTPException(status_code=400, detail="Неверный тип предмета.")
                inv.is_equipped = True

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        await self._invalidate_user_cache(user_id)
        return {"ok": True, "equipped_cosmetics": await self.get_equipped_map(user_id)}

    async def get_equipped_map(self, user_id: int) -> dict[str, dict[str, Any]]:
        bulk = await self.get_equipped_map_bulk([user_id])
        return bulk.get(user_id, {})

    async def get_equipped_map_bulk(
        self, user_ids: list[int] | set[int]
    ) -> dict[int, dict[str, dict[str, Any]]]:
        ids = list(dict.fromkeys(user_ids))
        if not ids:
            return {}
        rows = (
            await self.session.execute(
                select(UserInventory.owner_id, CosmeticItem)
                .join(CosmeticItem, CosmeticItem.id == UserInventory.item_id)
                .where(
                    and_(
                        UserInventory.owner_id.in_(ids),
                        UserInventory.is_equipped.is_(True),
                    )
                )
            )
        ).all()
        result: dict[int, dict[str, dict[str, Any]]] = {}
        for owner_id, item in rows:
            result.setdefault(owner_id, {})[item.kind] = {
                "id": item.id,
                "slug": item.slug,
                "title": item.title,
                "rarity": item.rarity,
                "style_payload": item.style_payload,
            }
        return result

    async def create_listing(
        self, seller_id: int, inventory_item_id: int, price: int
    ) -> dict[str, Any]:
        try:
            inv = await self.session.get(UserInventory, inventory_item_id)
            if not inv or inv.owner_id != seller_id:
                raise HTTPException(status_code=404, detail="Предмет не найден.")
            if inv.is_locked_in_trade:
                raise HTTPException(status_code=409, detail="Предмет уже заблокирован в сделке.")
            item = await self.session.get(CosmeticItem, inv.item_id)
            if not item or not item.is_tradable:
                raise HTTPException(status_code=400, detail="Этот предмет нельзя продавать.")

            inv.is_locked_in_trade = True
            inv.is_equipped = False
            listing = MarketListing(
                seller_id=seller_id,
                inventory_item_id=inv.id,
                price=price,
                status="active",
            )
            self.session.add(listing)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await self._invalidate_user_cache(seller_id)
        return {"ok": True, "listing_id": listing.id}

    async def create_escrow_trade(
        self, buyer_id: int, listing_id: int, idempotency_key: str
    ) -> dict[str, Any]:
        existing = await self._check_idempotency(idempotency_key)
        if existing:
            return {"ok": True, "duplicate": True}

        try:
            listing = await self.session.get(MarketListing, listing_id)
            if not listing or listing.status != "active":
                raise HTTPException(status_code=404, detail="Лот уже продан или снят.")
            if listing.seller_id == buyer_id:
                raise HTTPException(status_code=400, detail="Нельзя купить собственный лот.")

            fee_bps = await self.get_setting("transfer_fee_bps", 500)
            fee = calc_fee(listing.price, fee_bps)
            total = listing.price + fee

            await self._debit_wallet(
                buyer_id,
                total,
                idempotency_key=idempotency_key,
                tx_type="escrow_lock",
                ref_type="listing",
                ref_id=listing.id,
                meta={"price": listing.price, "fee": fee},
            )
            await self.session.execute(
                update(Wallet)
                .where(Wallet.user_id == buyer_id)
                .values(escrow_locked=Wallet.escrow_locked + total)
            )
            listing.status = "sold"
            deal = TradeDeal(
                buyer_id=buyer_id,
                seller_id=listing.seller_id,
                inventory_item_id=listing.inventory_item_id,
                price=listing.price,
                fee=fee,
                status="funded",
            )
            self.session.add(deal)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        await self._invalidate_user_cache(buyer_id)
        return {"ok": True, "deal_id": deal.id, "status": "funded"}

    async def confirm_trade(self, user_id: int, deal_id: int) -> dict[str, Any]:
        try:
            deal = await self.session.get(TradeDeal, deal_id)
            if not deal or deal.status != "funded":
                raise HTTPException(status_code=404, detail="Активная сделка не найдена.")
            if user_id == deal.buyer_id:
                deal.buyer_confirmed = True
            elif user_id == deal.seller_id:
                deal.seller_confirmed = True
            else:
                raise HTTPException(status_code=403, detail="Вы не участник сделки.")

            if deal.buyer_confirmed and deal.seller_confirmed:
                await self._finalize_release(deal, f"deal:{deal.id}:release")

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        return {"ok": True, "status": deal.status}

    async def _finalize_release(self, deal: TradeDeal, key: str) -> None:
        total = deal.price + deal.fee
        await self.session.execute(
            update(Wallet)
            .where(Wallet.user_id == deal.buyer_id)
            .values(escrow_locked=Wallet.escrow_locked - total)
        )
        await self._credit_wallet(
            deal.seller_id,
            deal.price,
            idempotency_key=key,
            tx_type="escrow_release",
            ref_type="deal",
            ref_id=deal.id,
        )
        await self.session.execute(
            update(UserInventory)
            .where(UserInventory.id == deal.inventory_item_id)
            .values(owner_id=deal.buyer_id, is_locked_in_trade=False, is_equipped=False)
        )
        deal.status = "completed"
        await self._invalidate_user_cache(deal.buyer_id)
        await self._invalidate_user_cache(deal.seller_id)

    async def _finalize_refund(self, deal: TradeDeal, key: str) -> None:
        total = deal.price + deal.fee
        await self.session.execute(
            update(Wallet)
            .where(Wallet.user_id == deal.buyer_id)
            .values(escrow_locked=Wallet.escrow_locked - total)
        )
        await self._credit_wallet(
            deal.buyer_id,
            total,
            idempotency_key=key,
            tx_type="escrow_refund",
            ref_type="deal",
            ref_id=deal.id,
        )
        await self.session.execute(
            update(UserInventory)
            .where(UserInventory.id == deal.inventory_item_id)
            .values(is_locked_in_trade=False)
        )
        deal.status = "cancelled"
        await self._invalidate_user_cache(deal.buyer_id)
        await self._invalidate_user_cache(deal.seller_id)

    async def open_dispute(self, user_id: int, deal_id: int, reason: str) -> dict[str, Any]:
        deal = await self.session.get(TradeDeal, deal_id)
        if not deal or deal.status != "funded":
            raise HTTPException(status_code=404, detail="Сделка недоступна для спора.")
        if user_id not in (deal.buyer_id, deal.seller_id):
            raise HTTPException(status_code=403, detail="Вы не участник сделки.")
        deal.status = "disputed"
        deal.dispute_reason = reason.strip()
        await self.session.commit()
        return {"ok": True, "status": "disputed"}

    async def resolve_dispute(
        self, arbiter_id: int, deal_id: int, resolution: str
    ) -> dict[str, Any]:
        try:
            deal = await self.session.get(TradeDeal, deal_id)
            if not deal or deal.status != "disputed":
                raise HTTPException(status_code=404, detail="Спор не найден.")
            deal.arbiter_id = arbiter_id
            if resolution == "release_to_seller":
                await self._finalize_release(deal, f"deal:{deal.id}:arb_release")
            else:
                await self._finalize_refund(deal, f"deal:{deal.id}:arb_refund")
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        return {"ok": True, "status": deal.status}