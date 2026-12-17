"""The conversation agent: one OpenAI chat model with tools, for owners and clients."""
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import services as svc
from .config import settings
from .db import Booking, Media, Service, Shop, Slot, User
from .texts import money
from .timeutil import fmt, fmt_iso, parse_local, to_local, utcnow

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 8
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

COMMON_RULES = """You are Persona AI, a friendly assistant in a Telegram chat in Tashkent.
Style: write like a real person in a messenger. Short messages, plain text, no markdown, no lists of options with numbers unless asked, no buttons, at most one emoji.
Language: answer in the language the person writes in. Russian or Uzbek (Latin or Cyrillic, matching the person). When you learn their language, call set_language once.
Never invent facts: prices, offers, slots and addresses come only from the data below or from tools.
Times are local Tashkent time. When a tool needs a time, use the format YYYY-MM-DD HH:MM.
Ids in the data (slot 12, booking 5) are for tools only; you may mention booking numbers, but never slot or service ids.
If a tool returns an error, explain it simply and continue."""

OWNER_RULES = """You talk to a shop OWNER (barber, beauty salon...). Persona AI fills the shop's free slots with new clients: it makes reels on Persona AI's own Instagram and brings clients through Telegram links. The shop pays nothing upfront, only a fee for each visit the owner confirms.
Onboarding: collect, one or two questions at a time: shop name, category, address (with a landmark), a short description, any special offer, services with prices (and duration), free slots, and photos or videos of the work and the place. Save each piece with tools as soon as you get it, don't wait for everything.
Explain the fee before asking for agreement: {fee_percent}% of the service price per confirmed visit, at least {fee_min} UZS, paid by card transfer after the visit. Call agree_to_fee only after the owner clearly agrees.
Slots: the owner can say things like "every day this week 10:00 to 18:00, every hour"; expand it into exact times and add them. Confirm what you added.
Booking requests: when the owner answers yes/no to a pending booking, call answer_booking. If it is unclear which booking they mean, ask.
Visit questions: when the owner says the client came or didn't come, call report_visit. You never ask the client. If the owner says the client came, the fee request is sent automatically.
Payment: when the owner sends a picture while a fee is waiting, and it looks like the payment proof, call attach_payment_screenshot with that upload id. The team marks it paid when money arrives, so say thanks and that it will be checked.
Photos and videos otherwise are material for reels; thank the owner briefly. Ask for 3-6 good photos or short videos of the work and the place if there are none yet. Once the shop is active and has media, the first reel is made automatically and the owner gets a message when it is posted.
The owner can ask for a link to share; use get_bot_link. Reels are made and posted by Persona AI without owner approval; the owner can ask to pull one, then tell them the team will remove it."""

CLIENT_RULES = """You talk to a CLIENT who wants a service. Help them pick a time and book.
Offer 2-4 suitable free times, not the whole list. Ask the client's name (and phone if they want to leave one) before booking. Then call book_slot.
After booking, say the master will confirm shortly and you will write back. Never promise that the booking is confirmed until the owner confirms.
Never share the shop owner's phone or Telegram. You may share the address.
The client never needs to confirm anything later; just tell them you will remind them before the visit.
If the client has no shop chosen, show the active shops briefly and let them choose (choose_shop)."""

IG_RULES = """This chat is Instagram Direct. Instagram lets us write back only within 24 hours of the person's last message, so reminders and the master's confirmation may not reach them here.
Right after book_slot succeeds, ask them to open this Telegram link so the booking moves there and they get the confirmation and reminders: {link}
Owners do not use Instagram Direct: if the person owns a shop, ask them to write to the Telegram bot instead (same link)."""

NEW_RULES = """This person opened the bot without a link. Find out in one short question whether they own a shop/salon and want clients, or want to book a service.
If they are an owner, call become_owner and start onboarding. If they want to book, help them choose a shop."""


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": required or [],
                "additionalProperties": False,
            },
        },
    }


LANG_TOOL = _fn("set_language", "Remember the person's language.", {"lang": {"type": "string", "enum": ["ru", "uz"]}}, ["lang"])

OWNER_TOOLS = [
    LANG_TOOL,
    _fn(
        "update_shop_profile",
        "Save shop details. Pass only fields you learned.",
        {k: {"type": "string"} for k in ("name", "category", "address", "description", "offer", "phone")},
    ),
    _fn(
        "add_service",
        "Add or update a service and its price.",
        {
            "name": {"type": "string"},
            "price_uzs": {"type": "integer"},
            "duration_min": {"type": "integer", "description": "default 60"},
        },
        ["name", "price_uzs"],
    ),
    _fn("remove_service", "Stop offering a service.", {"service_id": {"type": "integer"}}, ["service_id"]),
    _fn(
        "add_slots",
        "Add free time slots.",
        {
            "times": {"type": "array", "items": {"type": "string", "description": "YYYY-MM-DD HH:MM"}},
            "service_id": {"type": "integer", "description": "only if the slot is for one specific service"},
        },
        ["times"],
    ),
    _fn("remove_slot", "Remove a free slot.", {"slot_id": {"type": "integer"}}, ["slot_id"]),
    _fn("agree_to_fee", "The owner clearly agreed to the per-visit fee."),
    _fn(
        "answer_booking",
        "Owner accepts or declines a pending booking request.",
        {"booking_id": {"type": "integer"}, "accept": {"type": "boolean"}},
        ["booking_id", "accept"],
    ),
    _fn(
        "report_visit",
        "Owner says whether the client came to a booking.",
        {"booking_id": {"type": "integer"}, "came": {"type": "boolean"}},
        ["booking_id", "came"],
    ),
    _fn(
        "attach_payment_screenshot",
        "Mark an uploaded picture as the payment proof for a fee.",
        {"fee_id": {"type": "integer"}, "upload_id": {"type": "integer"}},
        ["fee_id", "upload_id"],
    ),
    _fn(
        "request_reel_removal",
        "The owner wants a reel about their shop taken down. The team removes it.",
        {"reason": {"type": "string"}},
        ["reason"],
    ),
    _fn("get_bot_link", "Create a tracking link that sends clients to this shop.", {"note": {"type": "string"}}),
]

CLIENT_TOOLS = [
    LANG_TOOL,
    _fn("list_shops", "List shops taking bookings."),
    _fn("choose_shop", "Set which shop the client wants.", {"shop_id": {"type": "integer"}}, ["shop_id"]),
    _fn(
        "book_slot",
        "Book a free slot for the client. The owner then confirms.",
        {
            "slot_id": {"type": "integer"},
            "client_name": {"type": "string"},
            "client_phone": {"type": "string"},
            "service_id": {"type": "integer"},
        },
        ["slot_id", "client_name"],
    ),
    _fn("cancel_booking", "Cancel the client's booking.", {"booking_id": {"type": "integer"}}, ["booking_id"]),
]

NEW_TOOLS = CLIENT_TOOLS + [_fn("become_owner", "The person owns a shop and wants clients.")]


@dataclass
class TurnResult:
    reply: str
    notices: list[svc.Notice] = field(default_factory=list)


def _now_line() -> str:
    now = to_local(utcnow())
    return f"Now: {now:%Y-%m-%d %H:%M}, {WEEKDAYS[now.weekday()]}."


async def _owner_context(s: AsyncSession, shop: Shop) -> str:
    lines = [f"SHOP #{shop.id} status={shop.status}"]
    for key in svc.SHOP_FIELDS:
        lines.append(f"  {key}: {getattr(shop, key) or '-'}")
    lines.append(f"  fee agreed: {'yes' if shop.fee_agreed else 'no'}")
    missing = await svc.missing_for_activation(s, shop)
    if missing:
        lines.append("Still missing before clients can book: " + "; ".join(missing))
    services = await svc.services_of(s, shop.id)
    lines.append("Services: " + ("; ".join(f"[service {x.id}] {x.name} {money(x.price_uzs)} UZS {x.duration_min} min" for x in services) or "none"))
    slots = await svc.free_slots(s, shop.id, limit=40)
    lines.append("Free slots: " + (", ".join(f"[slot {x.id}] {fmt_iso(x.start_at)}" for x in slots) or "none"))
    bookings = await s.scalars(
        select(Booking)
        .where(Booking.shop_id == shop.id, Booking.status.in_(("pending_owner", "confirmed")))
        .order_by(Booking.start_at)
    )
    now = utcnow()
    for b in bookings:
        svc_name = (await s.get(Service, b.service_id)).name if b.service_id else ""
        desc = f"booking {b.id}: {b.client_name} {b.client_phone or ''}, {svc_name}, {fmt_iso(b.start_at)}"
        if b.status == "pending_owner":
            lines.append(f"WAITING FOR OWNER TO ACCEPT: {desc}")
        elif b.start_at <= now:
            lines.append(f"WAITING FOR OWNER TO SAY IF CLIENT CAME: {desc}")
        else:
            lines.append(f"Upcoming confirmed: {desc}")
    for fee in await svc.open_fees(s, shop.id):
        lines.append(f"FEE {fee.id} for booking {fee.booking_id}: {money(fee.amount_uzs)} UZS, status {fee.status}")
    from .db import Reel

    reels = list(await s.scalars(select(Reel).where(Reel.shop_id == shop.id).order_by(Reel.id)))
    if reels:
        lines.append("Reels: " + ", ".join(f"reel {r.id} {r.status} {r.permalink or ''}".strip() for r in reels))
    uploads = await s.scalars(
        select(Media).where(Media.owner_tg_id == shop.owner_tg_id).order_by(Media.id.desc()).limit(5)
    )
    ups = [f"upload {m.id} ({m.kind}, {m.purpose})" for m in uploads]
    if ups:
        lines.append("Recent uploads: " + ", ".join(ups))
    return "\n".join(lines)


async def _client_context(s: AsyncSession, user: User) -> str:
    lines = []
    bookings = await svc.client_bookings(s, user.tg_id)
    for b in bookings:
        shop = await s.get(Shop, b.shop_id)
        state = "waiting for the master to confirm" if b.status == "pending_owner" else "confirmed"
        lines.append(f"Client booking {b.id}: «{shop.name}», {fmt_iso(b.start_at)}, {state}")
    if user.name:
        lines.append(f"Client name: {user.name}" + (f", phone {user.phone}" if user.phone else ""))
    if user.current_shop_id:
        shop = await s.get(Shop, user.current_shop_id)
        lines.append(
            f"CURRENT SHOP #{shop.id} «{shop.name}» ({shop.category or ''}), status {shop.status}\n"
            f"  address: {shop.address or '-'}\n  about: {shop.description or '-'}\n  offer: {shop.offer or '-'}"
        )
        services = await svc.services_of(s, shop.id)
        lines.append("Services: " + ("; ".join(f"[service {x.id}] {x.name} {money(x.price_uzs)} UZS" for x in services) or "none"))
        slots = await svc.free_slots(s, shop.id, limit=30)
        lines.append(
            "Free slots: "
            + (", ".join(f"[slot {x.id}] {fmt_iso(x.start_at)}" + (f" (service {x.service_id} only)" if x.service_id else "") for x in slots) or "none right now")
        )
    else:
        lines.append("No shop chosen yet.")
    return "\n".join(lines)


async def build_system(s: AsyncSession, user: User, bot_username: str = "bot") -> tuple[str, list[dict]]:
    if user.role == "owner":
        shop = await svc.owner_shop(s, user.tg_id) or await svc.make_owner(s, user)
        rules = OWNER_RULES.format(fee_percent=settings.fee_percent, fee_min=money(settings.fee_min_uzs))
        ctx, tools = await _owner_context(s, shop), OWNER_TOOLS
    elif user.role == "client":
        rules, ctx, tools = CLIENT_RULES, await _client_context(s, user), CLIENT_TOOLS
    else:
        rules, ctx, tools = NEW_RULES + "\n\n" + CLIENT_RULES, await _client_context(s, user), NEW_TOOLS
    if user.channel == "ig":
        rules += "\n\n" + IG_RULES.format(link=await svc.telegram_link_for(s, user, bot_username))
        tools = [x for x in tools if x["function"]["name"] != "become_owner"]
    system = f"{COMMON_RULES}\n\n{rules}\n\n{_now_line()}\nDATA:\n{ctx}"
    return system, tools


class Agent:
    def __init__(self, client: Any | None = None, model: str | None = None, bot_username: str = "bot"):
        self.client = client or AsyncOpenAI(api_key=settings.openai_api_key)
        self.model = model or settings.openai_model
        self.bot_username = bot_username

    async def run(self, s: AsyncSession, user: User, text: str) -> TurnResult:
        """One turn: the person's message in, the agent's reply out. Caller commits."""
        result = TurnResult(reply="")
        await svc.add_history(s, user.tg_id, "user", text)
        await s.flush()
        past = await svc.history(s, user.tg_id, settings.history_limit)
        convo: list[dict] = [{"role": m.role, "content": m.content} for m in past]

        for _ in range(MAX_TOOL_ROUNDS):
            # Rebuild the system prompt each round so tool results show up in DATA.
            system, tools = await build_system(s, user, self.bot_username)
            response = await self.client.chat.completions.create(
                model=self.model, messages=[{"role": "system", "content": system}, *convo], tools=tools
            )
            msg = response.choices[0].message
            if not msg.tool_calls:
                result.reply = (msg.content or "").strip()
                break
            convo.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                        for c in msg.tool_calls
                    ],
                }
            )
            for call in msg.tool_calls:
                output = await self._call_tool(s, user, call.function.name, call.function.arguments, result)
                convo.append({"role": "tool", "tool_call_id": call.id, "content": output})
        if result.reply:
            await svc.add_history(s, user.tg_id, "assistant", result.reply)
        return result

    async def _call_tool(self, s: AsyncSession, user: User, name: str, raw_args: str, result: TurnResult) -> str:
        try:
            args = json.loads(raw_args or "{}")
            out = await self._dispatch(s, user, name, args, result)
            log.info("tool %s(%s) -> %s", name, args, out)
            return json.dumps(out, ensure_ascii=False)
        except svc.ServiceError as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False)
        except (ValueError, KeyError, TypeError) as e:
            return json.dumps({"error": f"bad arguments: {e}"}, ensure_ascii=False)

    async def _dispatch(self, s: AsyncSession, user: User, name: str, a: dict, result: TurnResult) -> Any:
        if name == "set_language":
            user.lang = "uz" if a["lang"] == "uz" else "ru"
            return {"ok": True}

        if name in ("list_shops", "choose_shop", "book_slot", "cancel_booking", "become_owner"):
            return await self._client_tool(s, user, name, a, result)

        if user.role != "owner":
            raise svc.ServiceError("this action is only for shop owners")
        shop = await svc.owner_shop(s, user.tg_id) or await svc.make_owner(s, user)
        if name == "update_shop_profile":
            missing = await svc.update_shop(s, shop, **a)
            return {"ok": True, "status": shop.status, "missing": missing}
        if name == "add_service":
            service = await svc.add_service(s, shop, a["name"], int(a["price_uzs"]), int(a.get("duration_min") or 60))
            missing = await svc.try_activate(s, shop)
            return {"ok": True, "service_id": service.id, "status": shop.status, "missing": missing}
        if name == "remove_service":
            await svc.remove_service(s, shop, int(a["service_id"]))
            return {"ok": True}
        if name == "add_slots":
            starts = [parse_local(x) for x in a["times"]]
            added, skipped = await svc.add_slots(s, shop, starts, a.get("service_id"))
            missing = await svc.missing_for_activation(s, shop)
            return {"added": [fmt(x.start_at) for x in added], "skipped": skipped, "status": shop.status, "missing": missing}
        if name == "remove_slot":
            await svc.remove_slot(s, shop, int(a["slot_id"]))
            return {"ok": True}
        if name == "agree_to_fee":
            missing = await svc.agree_fee(s, shop)
            return {"ok": True, "status": shop.status, "missing": missing}
        if name == "answer_booking":
            result.notices += await svc.answer_booking(s, shop, int(a["booking_id"]), bool(a["accept"]))
            return {"ok": True, "client_notified": True}
        if name == "report_visit":
            notices = await svc.report_visit(s, shop, int(a["booking_id"]), bool(a["came"]))
            result.notices += notices
            if notices:
                return {"ok": True, "fee_request": "sent to the owner right after your reply, with card and amount; just thank them briefly"}
            return {"ok": True, "fee": "none, client did not come"}
        if name == "attach_payment_screenshot":
            result.notices += await svc.attach_payment_screenshot(s, shop, int(a["fee_id"]), int(a["upload_id"]))
            return {"ok": True, "team_will_check": True}
        if name == "request_reel_removal":
            from .reels import request_removal

            result.notices += await request_removal(s, shop, a.get("reason") or "")
            return {"ok": True, "team_notified": True}
        if name == "get_bot_link":
            campaign = await svc.create_campaign(s, shop, kind="manual", note=a.get("note"))
            return {"link": svc.bot_link(self.bot_username, campaign.code)}
        raise svc.ServiceError(f"unknown tool {name}")

    async def _client_tool(self, s: AsyncSession, user: User, name: str, a: dict, result: TurnResult) -> Any:
        if name == "become_owner":
            if user.role == "client" and await svc.client_bookings(s, user.tg_id):
                raise svc.ServiceError("this person has active client bookings")
            shop = await svc.make_owner(s, user)
            return {"ok": True, "shop_id": shop.id, "now": "start onboarding"}
        if user.role == "owner":
            raise svc.ServiceError("owners cannot book from this chat")
        if name == "list_shops":
            shops = await s.scalars(select(Shop).where(Shop.status == "active").order_by(Shop.id))
            return [{"shop_id": x.id, "name": x.name, "category": x.category, "address": x.address, "offer": x.offer} for x in shops]
        if name == "choose_shop":
            shop = await s.get(Shop, int(a["shop_id"]))
            if not shop or shop.status != "active":
                raise svc.ServiceError("no such active shop")
            user.current_shop_id = shop.id
            user.current_campaign_id = None
            user.role = "client"
            return {"ok": True}
        if name == "book_slot":
            user.role = "client"
            booking, notices = await svc.book(
                s, user, int(a["slot_id"]), a["client_name"], a.get("client_phone"), a.get("service_id")
            )
            result.notices += notices
            return {"ok": True, "booking_id": booking.id, "status": "waiting for the master to confirm"}
        if name == "cancel_booking":
            result.notices += await svc.cancel_by_client(s, user, int(a["booking_id"]))
            return {"ok": True}
        raise svc.ServiceError(f"unknown tool {name}")
