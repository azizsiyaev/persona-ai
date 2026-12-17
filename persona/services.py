"""Business logic. No Telegram or OpenAI here, so it is easy to test.

Functions that need to tell someone something return a list of Notice objects;
the bot layer sends them.
"""
import secrets
import string
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import Booking, Campaign, Fee, Media, Message, Service, Shop, Slot, User, Visit
from .texts import money, t
from .timeutil import fmt, to_local, utcnow

# How long an owner has to accept a booking before it is dropped.
OWNER_NUDGE_AFTER = timedelta(minutes=30)
OWNER_ANSWER_TIMEOUT = timedelta(hours=3)
# Do not offer slots that start sooner than this.
MIN_LEAD = timedelta(minutes=30)
VISIT_REASK_AFTER = timedelta(hours=2)
FEE_REMIND_AFTER = timedelta(hours=24)


class ServiceError(Exception):
    """A user-facing problem the agent should explain (wrong id, slot taken...)."""


@dataclass
class Notice:
    tg_id: int
    text: str
    photo_file_id: str | None = None
    video_path: str | None = None  # local video file to send
    record: bool = True  # add to the receiver's chat history so the agent sees it


# ---------- users ----------


async def get_or_create_user(
    s: AsyncSession, tg_id: int, username: str | None = None, name: str | None = None
) -> User:
    user = await s.get(User, tg_id)
    if user is None:
        user = User(tg_id=tg_id, username=username, name=name)
        s.add(user)
        await s.flush()
    elif username and user.username != username:
        user.username = username
    return user


async def get_or_create_ig_user(s: AsyncSession, igsid: str, username: str | None = None) -> User:
    uid = -int(igsid)
    user = await s.get(User, uid)
    if user is None:
        user = User(tg_id=uid, channel="ig", ig_id=igsid, username=username)
        s.add(user)
        await s.flush()
    user.last_inbound_at = utcnow()
    return user


async def attribute_ig_entry(s: AsyncSession, user: User, ad_id: str | None = None, ref: str | None = None) -> str | None:
    """A Direct chat that started from an ad (ad_id) or a link with ?ref=<campaign code>."""
    campaign = None
    if ad_id:
        campaign = await s.scalar(select(Campaign).where(Campaign.meta_ad_id == str(ad_id)))
    if campaign is None and ref:
        campaign = await s.scalar(select(Campaign).where(Campaign.code == ref))
    if campaign is None:
        return None
    s.add(Visit(campaign_id=campaign.id, tg_id=user.tg_id))
    user.role = "client"
    user.current_shop_id = campaign.shop_id
    user.current_campaign_id = campaign.id
    shop = await s.get(Shop, campaign.shop_id)
    return f"The client came from an ad for shop «{shop.name}» (id {shop.id})."


async def telegram_link_for(s: AsyncSession, user: User, bot_username: str) -> str:
    if not user.link_token:
        user.link_token = _code(12)
    return bot_link(bot_username, f"igl_{user.link_token}")


async def _move_from_instagram(s: AsyncSession, user: User, token: str) -> str:
    ig_user = await s.scalar(select(User).where(User.link_token == token))
    if ig_user is None or ig_user.tg_id == user.tg_id:
        return "The person opened an old or unknown link."
    moved = 0
    for b in await s.scalars(select(Booking).where(Booking.client_tg_id == ig_user.tg_id)):
        b.client_tg_id = user.tg_id
        moved += 1
    if user.role != "owner":
        user.role = "client"
        user.current_shop_id = ig_user.current_shop_id
        user.current_campaign_id = ig_user.current_campaign_id
        user.name = user.name or ig_user.name
        user.phone = user.phone or ig_user.phone
        user.lang = ig_user.lang
    ig_user.link_token = None
    return (
        f"The client came over from Instagram Direct; {moved} booking(s) moved here. "
        "Greet them, confirm their booking details and say reminders will come here."
    )


async def lang_of(s: AsyncSession, tg_id: int) -> str:
    user = await s.get(User, tg_id)
    return user.lang if user else "ru"


async def owner_shop(s: AsyncSession, tg_id: int) -> Shop | None:
    return await s.scalar(select(Shop).where(Shop.owner_tg_id == tg_id).order_by(Shop.id))


async def make_owner(s: AsyncSession, user: User) -> Shop:
    user.role = "owner"
    shop = await owner_shop(s, user.tg_id)
    if shop is None:
        shop = Shop(owner_tg_id=user.tg_id)
        s.add(shop)
        await s.flush()
    return shop


async def handle_start(s: AsyncSession, user: User, code: str | None) -> str:
    """Apply a /start payload. Returns a short note for the agent about what happened."""
    code = (code or "").strip()
    if code.startswith("igl_"):
        return await _move_from_instagram(s, user, code[4:])
    if code and code == settings.owner_start_code:
        await make_owner(s, user)
        return "The person opened the owner invite link: they are a shop owner starting onboarding."
    if code:
        campaign = await s.scalar(select(Campaign).where(Campaign.code == code))
        if campaign:
            s.add(Visit(campaign_id=campaign.id, tg_id=user.tg_id))
            if user.role != "owner":
                user.role = "client"
                user.current_shop_id = campaign.shop_id
                user.current_campaign_id = campaign.id
                shop = await s.get(Shop, campaign.shop_id)
                return f"The client came from a link for shop «{shop.name}» (id {shop.id})."
            return "An owner opened a client link (ignored)."
    if user.role == "new":
        return "The person opened the bot without a link. Find out whether they own a shop or want to book."
    return "The person restarted the bot."


# ---------- owner onboarding ----------

SHOP_FIELDS = ("name", "category", "address", "description", "offer", "phone")


async def update_shop(s: AsyncSession, shop: Shop, **fields) -> list[str]:
    for key, value in fields.items():
        if key in SHOP_FIELDS and value not in (None, ""):
            setattr(shop, key, str(value).strip())
    return await try_activate(s, shop)


async def add_service(
    s: AsyncSession, shop: Shop, name: str, price_uzs: int, duration_min: int = 60
) -> Service:
    if price_uzs <= 0:
        raise ServiceError("price must be positive")
    # Compare in Python: SQLite's lower() only folds ASCII, so Cyrillic names never matched.
    key = name.strip().casefold()
    services = await s.scalars(select(Service).where(Service.shop_id == shop.id))
    existing = next((x for x in services if x.name.strip().casefold() == key), None)
    if existing:
        existing.price_uzs = price_uzs
        existing.duration_min = duration_min
        existing.active = True
        return existing
    service = Service(shop_id=shop.id, name=name.strip(), price_uzs=price_uzs, duration_min=duration_min)
    s.add(service)
    await s.flush()
    return service


async def remove_service(s: AsyncSession, shop: Shop, service_id: int) -> None:
    service = await s.get(Service, service_id)
    if not service or service.shop_id != shop.id:
        raise ServiceError(f"no service {service_id} in this shop")
    service.active = False


async def services_of(s: AsyncSession, shop_id: int) -> list[Service]:
    rows = await s.scalars(
        select(Service).where(Service.shop_id == shop_id, Service.active).order_by(Service.id)
    )
    return list(rows)


async def add_slots(
    s: AsyncSession, shop: Shop, starts: list[datetime], service_id: int | None = None
) -> tuple[list[Slot], list[str]]:
    """Add free slots (UTC datetimes). Returns (added, skipped reasons)."""
    if service_id is not None:
        service = await s.get(Service, service_id)
        if not service or service.shop_id != shop.id:
            raise ServiceError(f"no service {service_id} in this shop")
    added, skipped = [], []
    now = utcnow()
    for start in starts:
        if start <= now:
            skipped.append(f"{fmt(start)}: in the past")
            continue
        dup = await s.scalar(
            select(Slot).where(
                Slot.shop_id == shop.id, Slot.start_at == start, Slot.status != "removed"
            )
        )
        if dup:
            skipped.append(f"{fmt(start)}: already exists")
            continue
        slot = Slot(shop_id=shop.id, service_id=service_id, start_at=start)
        s.add(slot)
        added.append(slot)
    await s.flush()
    await try_activate(s, shop)
    return added, skipped


async def remove_slot(s: AsyncSession, shop: Shop, slot_id: int) -> None:
    slot = await s.get(Slot, slot_id)
    if not slot or slot.shop_id != shop.id:
        raise ServiceError(f"no slot {slot_id} in this shop")
    if slot.status != "free":
        raise ServiceError("this slot already has a booking; cancel is not possible from here")
    slot.status = "removed"


async def agree_fee(s: AsyncSession, shop: Shop) -> list[str]:
    shop.fee_agreed = True
    return await try_activate(s, shop)


async def missing_for_activation(s: AsyncSession, shop: Shop) -> list[str]:
    missing = []
    for key in ("name", "address"):
        if not getattr(shop, key):
            missing.append(key)
    if not await services_of(s, shop.id):
        missing.append("at least one service with a price")
    if not await free_slots(s, shop.id, limit=1):
        missing.append("at least one free future slot")
    if not shop.fee_agreed:
        missing.append("agreement to the per-visit fee")
    return missing


async def try_activate(s: AsyncSession, shop: Shop) -> list[str]:
    missing = await missing_for_activation(s, shop)
    if not missing and shop.status == "draft":
        shop.status = "active"
    return missing


async def add_media(
    s: AsyncSession, owner_tg_id: int, file_id: str, kind: str, shop_id: int | None
) -> Media:
    media = Media(owner_tg_id=owner_tg_id, file_id=file_id, kind=kind, shop_id=shop_id)
    s.add(media)
    await s.flush()
    return media


# ---------- campaigns / links ----------


def _code(n: int = 8) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


async def create_campaign(
    s: AsyncSession, shop: Shop, kind: str = "organic", note: str | None = None
) -> Campaign:
    if shop.status != "active":
        raise ServiceError("the shop is not active yet: " + ", ".join(await missing_for_activation(s, shop)))
    campaign = Campaign(shop_id=shop.id, code=f"s{shop.id}_{_code()}", kind=kind, note=note)
    s.add(campaign)
    await s.flush()
    return campaign


def bot_link(bot_username: str, code: str) -> str:
    return f"https://t.me/{bot_username}?start={code}"


async def campaign_blockers(s: AsyncSession, shop: Shop) -> list[str]:
    """Reasons new ad spend for this shop should wait (plan: unpaid fees, open visit questions)."""
    reasons = []
    unpaid = await s.scalar(
        select(func.count()).select_from(Fee).where(Fee.shop_id == shop.id, Fee.status != "paid")
    )
    if unpaid:
        reasons.append(f"{unpaid} unpaid fee(s)")
    open_visits = await s.scalar(
        select(func.count())
        .select_from(Booking)
        .where(Booking.shop_id == shop.id, Booking.status == "confirmed", Booking.visit_asks > 0)
    )
    if open_visits:
        reasons.append(f"{open_visits} visit question(s) not answered")
    return reasons


# ---------- booking ----------


async def free_slots(s: AsyncSession, shop_id: int, limit: int = 20) -> list[Slot]:
    rows = await s.scalars(
        select(Slot)
        .where(Slot.shop_id == shop_id, Slot.status == "free", Slot.start_at >= utcnow() + MIN_LEAD)
        .order_by(Slot.start_at)
        .limit(limit)
    )
    return list(rows)


async def _service_for(s: AsyncSession, shop_id: int, slot: Slot, service_id: int | None) -> Service:
    sid = service_id or slot.service_id
    if sid is None:
        services = await services_of(s, shop_id)
        if len(services) == 1:
            return services[0]
        raise ServiceError("ask the client which service they want (service_id is required)")
    service = await s.get(Service, sid)
    if not service or service.shop_id != shop_id or not service.active:
        raise ServiceError(f"no service {sid} in this shop")
    if slot.service_id and slot.service_id != service.id:
        raise ServiceError("this slot is only for another service")
    return service


async def book(
    s: AsyncSession,
    client: User,
    slot_id: int,
    client_name: str,
    client_phone: str | None = None,
    service_id: int | None = None,
) -> tuple[Booking, list[Notice]]:
    slot = await s.get(Slot, slot_id)
    if not slot or slot.status != "free" or slot.start_at < utcnow() + MIN_LEAD:
        raise ServiceError("this slot is no longer free; offer other times")
    shop = await s.get(Shop, slot.shop_id)
    if shop.status != "active":
        raise ServiceError("this shop is not taking bookings right now")
    active = await s.scalar(
        select(Booking).where(
            Booking.client_tg_id == client.tg_id,
            Booking.shop_id == shop.id,
            Booking.status.in_(("pending_owner", "confirmed")),
            Booking.start_at > utcnow(),
        )
    )
    if active:
        raise ServiceError(f"the client already has booking {active.id} at this shop; cancel it first")
    service = await _service_for(s, shop.id, slot, service_id)
    slot.status = "held"
    client.name = client.name or client_name
    if client_phone:
        client.phone = client_phone
    booking = Booking(
        shop_id=shop.id,
        slot_id=slot.id,
        service_id=service.id,
        client_tg_id=client.tg_id,
        campaign_id=client.current_campaign_id if client.current_shop_id == shop.id else None,
        client_name=client_name,
        client_phone=client_phone,
        price_uzs=service.price_uzs,
        start_at=slot.start_at,
        end_at=slot.start_at + timedelta(minutes=service.duration_min),
    )
    s.add(booking)
    await s.flush()
    owner_lang = await lang_of(s, shop.owner_tg_id)
    who = client_name + (f", {client_phone}" if client_phone else "")
    notice = Notice(
        shop.owner_tg_id,
        t("booking_request", owner_lang, id=booking.id, client=who, service=service.name, when=fmt(slot.start_at)),
    )
    return booking, [notice]


async def _owner_booking(s: AsyncSession, shop: Shop, booking_id: int) -> Booking:
    booking = await s.get(Booking, booking_id)
    if not booking or booking.shop_id != shop.id:
        raise ServiceError(f"no booking {booking_id} in this shop")
    return booking


async def answer_booking(
    s: AsyncSession, shop: Shop, booking_id: int, accept: bool
) -> list[Notice]:
    booking = await _owner_booking(s, shop, booking_id)
    if booking.status != "pending_owner":
        raise ServiceError(f"booking {booking_id} is already {booking.status}")
    slot = await s.get(Slot, booking.slot_id)
    service = await s.get(Service, booking.service_id) if booking.service_id else None
    lang = await lang_of(s, booking.client_tg_id)
    if accept:
        booking.status = "confirmed"
        slot.status = "booked"
        text = t(
            "booking_confirmed_client", lang, service=service.name if service else "",
            shop=shop.name, when=fmt(booking.start_at), address=shop.address or "",
        )
    else:
        booking.status = "declined"
        slot.status = "free"
        text = t("booking_declined_client", lang, shop=shop.name, when=fmt(booking.start_at))
    return [Notice(booking.client_tg_id, text)]


async def cancel_by_client(s: AsyncSession, client: User, booking_id: int) -> list[Notice]:
    booking = await s.get(Booking, booking_id)
    if not booking or booking.client_tg_id != client.tg_id:
        raise ServiceError(f"no booking {booking_id} for this client")
    if booking.status not in ("pending_owner", "confirmed"):
        raise ServiceError(f"booking {booking_id} is already {booking.status}")
    booking.status = "cancelled"
    slot = await s.get(Slot, booking.slot_id)
    if slot.start_at > utcnow():
        slot.status = "free"
    shop = await s.get(Shop, booking.shop_id)
    lang = await lang_of(s, shop.owner_tg_id)
    return [
        Notice(
            shop.owner_tg_id,
            t("booking_cancelled_owner", lang, client=booking.client_name, id=booking.id, when=fmt(booking.start_at)),
        )
    ]


async def client_bookings(s: AsyncSession, tg_id: int) -> list[Booking]:
    rows = await s.scalars(
        select(Booking)
        .where(
            Booking.client_tg_id == tg_id,
            Booking.status.in_(("pending_owner", "confirmed")),
            Booking.end_at > utcnow(),
        )
        .order_by(Booking.start_at)
    )
    return list(rows)


# ---------- visit confirmation and fees ----------


def fee_for(price_uzs: int) -> int:
    fee = price_uzs * settings.fee_percent // 100
    fee = max(fee, settings.fee_min_uzs)
    return int(round(fee / 1000) * 1000)


def _fee_text(key: str, lang: str, fee: Fee, booking_id: int) -> str:
    return t(
        key, lang, amount=money(fee.amount_uzs), booking_id=booking_id,
        card=settings.fee_card or "(card not set)", holder=settings.fee_card_holder,
    )


async def report_visit(s: AsyncSession, shop: Shop, booking_id: int, came: bool) -> list[Notice]:
    booking = await _owner_booking(s, shop, booking_id)
    if booking.status != "confirmed":
        raise ServiceError(f"booking {booking_id} is {booking.status}, not waiting for a visit answer")
    if booking.start_at > utcnow():
        raise ServiceError("this visit has not started yet")
    if not came:
        booking.status = "no_show"
        return []
    booking.status = "visited"
    fee = Fee(booking_id=booking.id, shop_id=shop.id, amount_uzs=fee_for(booking.price_uzs))
    s.add(fee)
    await s.flush()
    lang = await lang_of(s, shop.owner_tg_id)
    return [Notice(shop.owner_tg_id, _fee_text("fee_request", lang, fee, booking.id))]


async def open_fees(s: AsyncSession, shop_id: int) -> list[Fee]:
    rows = await s.scalars(
        select(Fee).where(Fee.shop_id == shop_id, Fee.status != "paid").order_by(Fee.id)
    )
    return list(rows)


async def attach_payment_screenshot(
    s: AsyncSession, shop: Shop, fee_id: int, media_id: int
) -> list[Notice]:
    fee = await s.get(Fee, fee_id)
    if not fee or fee.shop_id != shop.id:
        raise ServiceError(f"no fee {fee_id} for this shop")
    if fee.status == "paid":
        raise ServiceError("this fee is already paid")
    media = await s.get(Media, media_id)
    if not media or media.owner_tg_id != shop.owner_tg_id:
        raise ServiceError(f"no uploaded file {media_id} from this owner")
    media.purpose = "payment"
    fee.status = "screenshot"
    fee.screenshot_media_id = media.id
    caption = (
        f"Скриншот оплаты: комиссия №{fee.id}, визит №{fee.booking_id}, «{shop.name}», "
        f"{money(fee.amount_uzs)} сум.\nКогда деньги придут на карту: /paid {fee.id}\n"
        f"Если не пришли: /unpaid {fee.id}"
    )
    return [Notice(admin, caption, photo_file_id=media.file_id, record=False) for admin in settings.admin_ids]


async def mark_fee(s: AsyncSession, fee_id: int, paid: bool) -> list[Notice]:
    fee = await s.get(Fee, fee_id)
    if not fee:
        raise ServiceError(f"no fee {fee_id}")
    shop = await s.get(Shop, fee.shop_id)
    lang = await lang_of(s, shop.owner_tg_id)
    if paid:
        fee.status = "paid"
        fee.paid_at = utcnow()
        return [Notice(shop.owner_tg_id, _fee_text("fee_paid", lang, fee, fee.booking_id))]
    fee.status = "unpaid"
    return [Notice(shop.owner_tg_id, _fee_text("fee_rejected", lang, fee, fee.booking_id))]


# ---------- scheduler ----------


async def tick(s: AsyncSession, now: datetime | None = None) -> list[Notice]:
    """Everything time-driven: owner nudges, expiries, client reminders, visit questions, fee reminders."""
    now = now or utcnow()
    out: list[Notice] = []

    # Owner has not answered a booking request.
    pending = await s.scalars(select(Booking).where(Booking.status == "pending_owner"))
    for b in pending:
        shop = await s.get(Shop, b.shop_id)
        owner_lang = await lang_of(s, shop.owner_tg_id)
        if now - b.created_at >= OWNER_ANSWER_TIMEOUT or b.start_at <= now + MIN_LEAD:
            b.status = "expired"
            slot = await s.get(Slot, b.slot_id)
            if slot.start_at > now:
                slot.status = "free"
            client_lang = await lang_of(s, b.client_tg_id)
            out.append(Notice(b.client_tg_id, t("booking_expired_client", client_lang, when=fmt(b.start_at))))
            out.append(
                Notice(shop.owner_tg_id, t("booking_expired_owner", owner_lang, id=b.id, client=b.client_name, when=fmt(b.start_at)))
            )
        elif not b.owner_nudged and now - b.created_at >= OWNER_NUDGE_AFTER:
            b.owner_nudged = True
            out.append(Notice(shop.owner_tg_id, t("booking_nudge", owner_lang, id=b.id, client=b.client_name, when=fmt(b.start_at))))

    confirmed = await s.scalars(select(Booking).where(Booking.status == "confirmed"))
    for b in confirmed:
        shop = await s.get(Shop, b.shop_id)
        service = await s.get(Service, b.service_id) if b.service_id else None
        until = b.start_at - now
        params = dict(
            time=to_local(b.start_at).strftime("%H:%M"), service=service.name if service else "",
            shop=shop.name, address=shop.address or "",
        )
        client_lang = await lang_of(s, b.client_tg_id)
        booked_ahead = b.start_at - b.created_at
        # Day-before reminder only when the booking was made well in advance.
        if not b.reminded_day and booked_ahead > timedelta(hours=26) and timedelta(hours=3) < until <= timedelta(hours=24):
            b.reminded_day = True
            out.append(Notice(b.client_tg_id, t("remind_day", client_lang, **params)))
        if not b.reminded_hours and booked_ahead > timedelta(hours=3) and timedelta(0) < until <= timedelta(hours=2):
            b.reminded_hours = True
            out.append(Notice(b.client_tg_id, t("remind_hours", client_lang, **params)))
        # Ask the owner whether the client came: at the end of the visit, then once more 2h later.
        due = (b.visit_asks == 0 and now >= b.end_at) or (
            b.visit_asks == 1 and b.visit_asked_at and now - b.visit_asked_at >= VISIT_REASK_AFTER
        )
        if due:
            b.visit_asks += 1
            b.visit_asked_at = now
            owner_lang = await lang_of(s, shop.owner_tg_id)
            out.append(Notice(shop.owner_tg_id, t("visit_question", owner_lang, client=b.client_name, id=b.id, when=fmt(b.start_at))))

    fees = await s.scalars(select(Fee).where(Fee.status == "unpaid", Fee.reminded.is_(False)))
    for fee in fees:
        if now - fee.created_at >= FEE_REMIND_AFTER:
            fee.reminded = True
            shop = await s.get(Shop, fee.shop_id)
            lang = await lang_of(s, shop.owner_tg_id)
            out.append(Notice(shop.owner_tg_id, _fee_text("fee_reminder", lang, fee, fee.booking_id)))
    return out


# ---------- history ----------


async def add_history(s: AsyncSession, tg_id: int, role: str, content: str) -> None:
    s.add(Message(tg_id=tg_id, role=role, content=content))


async def history(s: AsyncSession, tg_id: int, limit: int) -> list[Message]:
    rows = await s.scalars(
        select(Message).where(Message.tg_id == tg_id).order_by(Message.id.desc()).limit(limit)
    )
    return list(reversed(list(rows)))


# ---------- stats for the team ----------


async def stats(s: AsyncSession) -> list[str]:
    lines = []
    shops = await s.scalars(select(Shop).order_by(Shop.id))
    for shop in shops:
        counts = {}
        for status in ("pending_owner", "confirmed", "visited", "no_show", "declined", "expired", "cancelled"):
            counts[status] = await s.scalar(
                select(func.count()).select_from(Booking).where(Booking.shop_id == shop.id, Booking.status == status)
            )
        clicks = await s.scalar(
            select(func.count()).select_from(Visit).join(Campaign).where(Campaign.shop_id == shop.id)
        )
        paid = await s.scalar(
            select(func.coalesce(func.sum(Fee.amount_uzs), 0)).where(Fee.shop_id == shop.id, Fee.status == "paid")
        )
        owed = await s.scalar(
            select(func.coalesce(func.sum(Fee.amount_uzs), 0)).where(Fee.shop_id == shop.id, Fee.status != "paid")
        )
        done = counts["visited"] + counts["no_show"]
        no_show = f"{100 * counts['no_show'] // done}%" if done else "-"
        lines.append(
            f"#{shop.id} {shop.name or '(без названия)'} [{shop.status}]: переходы {clicks}, "
            f"записи {sum(counts.values())}, визиты {counts['visited']}, неявки {counts['no_show']} ({no_show}), "
            f"оплачено {money(paid)}, долг {money(owed)}"
        )
    return lines or ["Магазинов пока нет."]
