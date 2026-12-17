"""Telegram layer: plain text in, plain text out. No buttons anywhere."""
import asyncio
import logging
from collections import defaultdict

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatAction, ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import FSInputFile, Message

from . import db
from . import services as svc
from . import ads, igdm, reels
from .agent import Agent
from .instagram import InstagramClient
from .config import settings
from .db import Campaign, Fee, Shop
from .texts import money, t

log = logging.getLogger(__name__)
router = Router()
router.message.filter(F.chat.type == ChatType.PRIVATE)
_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_agent: Agent | None = None


def get_agent() -> Agent:
    assert _agent is not None, "call setup() first"
    return _agent


async def deliver(bot: Bot, notices: list[svc.Notice]) -> None:
    """Send notices and add them to each receiver's history so their agent knows."""
    for n in notices:
        try:
            if n.tg_id < 0:  # Instagram Direct user
                if not await igdm.send_to_ig_user(n.tg_id, n.text):
                    continue
            elif n.video_path:
                await bot.send_video(n.tg_id, FSInputFile(n.video_path), caption=n.text[:1024])
                if len(n.text) > 1024:
                    await bot.send_message(n.tg_id, n.text[:4096])
            elif n.photo_file_id:
                await bot.send_photo(n.tg_id, n.photo_file_id, caption=n.text[:1024])
            else:
                await bot.send_message(n.tg_id, n.text[:4096])
        except Exception:  # user blocked the bot, etc.
            log.exception("could not send to %s", n.tg_id)
            continue
        if n.record:
            async with db.Session() as s:
                await svc.add_history(s, n.tg_id, "assistant", n.text)
                await s.commit()


async def converse(message: Message, text: str, start_code: str | None = None, is_start: bool = False) -> None:
    tg = message.from_user
    async with _locks[tg.id]:
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
        lang = "ru"
        try:
            async with db.Session() as s:
                user = await svc.get_or_create_user(s, tg.id, tg.username, tg.full_name)
                lang = user.lang
                if is_start:
                    note = await svc.handle_start(s, user, start_code)
                    text = f"(system note: {note})\n{text}"
                result = await get_agent().run(s, user, text)
                await s.commit()
        except Exception:
            log.exception("agent turn failed for %s", tg.id)
            await message.answer(t("error", lang))
            return
        if result.reply:
            await message.answer(result.reply[:4096])
        await deliver(message.bot, result.notices)


# ---------- team commands (ADMIN_TG_IDS only) ----------


def _is_admin(message: Message) -> bool:
    return message.from_user.id in settings.admin_ids


@router.message(Command("paid", "unpaid"), F.func(_is_admin))
async def cmd_paid(message: Message, command: CommandObject) -> None:
    if not (command.args or "").strip().isdigit():
        await message.answer(f"Формат: /{command.command} <номер комиссии>")
        return
    async with db.Session() as s:
        try:
            notices = await svc.mark_fee(s, int(command.args), paid=command.command == "paid")
        except svc.ServiceError as e:
            await message.answer(str(e))
            return
        await s.commit()
    await message.answer("Готово, владелец уведомлён.")
    await deliver(message.bot, notices)


@router.message(Command("stats"), F.func(_is_admin))
async def cmd_stats(message: Message) -> None:
    async with db.Session() as s:
        lines = await svc.stats(s)
    await message.answer("\n".join(lines)[:4096])


@router.message(Command("fees"), F.func(_is_admin))
async def cmd_fees(message: Message) -> None:
    from sqlalchemy import select

    async with db.Session() as s:
        fees = list(await s.scalars(select(Fee).where(Fee.status != "paid").order_by(Fee.id)))
        lines = []
        for fee in fees:
            shop = await s.get(Shop, fee.shop_id)
            lines.append(f"№{fee.id} «{shop.name}» визит №{fee.booking_id}: {money(fee.amount_uzs)} сум, {fee.status}")
    await message.answer("\n".join(lines) or "Неоплаченных комиссий нет.")


@router.message(Command("newlink"), F.func(_is_admin))
async def cmd_newlink(message: Message, command: CommandObject) -> None:
    """/newlink <shop_id> [organic|ad] [note] : tracking link for a reel or ad."""
    parts = (command.args or "").split(maxsplit=2)
    if not parts or not parts[0].isdigit():
        await message.answer("Формат: /newlink <id магазина> [organic|ad] [заметка]")
        return
    kind = parts[1] if len(parts) > 1 and parts[1] in ("organic", "ad") else "organic"
    note = parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 and parts[1] not in ("organic", "ad") else None)
    async with db.Session() as s:
        shop = await s.get(Shop, int(parts[0]))
        if not shop:
            await message.answer("Нет такого магазина.")
            return
        try:
            campaign = await svc.create_campaign(s, shop, kind=kind, note=note)
        except svc.ServiceError as e:
            await message.answer(str(e))
            return
        blockers = await svc.campaign_blockers(s, shop)
        await s.commit()
    me = await message.bot.me()
    text = svc.bot_link(me.username, campaign.code)
    if blockers:
        text += "\nВнимание, рекламу лучше подождать: " + ", ".join(blockers)
    await message.answer(text)


@router.message(Command("ownerlink"), F.func(_is_admin))
async def cmd_ownerlink(message: Message) -> None:
    me = await message.bot.me()
    await message.answer(svc.bot_link(me.username, settings.owner_start_code))


@router.message(Command("links"), F.func(_is_admin))
async def cmd_links(message: Message) -> None:
    from sqlalchemy import func, select

    from .db import Visit

    me = await message.bot.me()
    async with db.Session() as s:
        rows = await s.execute(
            select(Campaign, func.count(Visit.id)).outerjoin(Visit).group_by(Campaign.id).order_by(Campaign.id)
        )
        lines = [
            f"#{c.id} магазин {c.shop_id} {c.kind} {c.note or ''}: {n} переходов\n{svc.bot_link(me.username, c.code)}"
            for c, n in rows
        ]
    await message.answer("\n".join(lines)[:4096] or "Ссылок пока нет.")


@router.message(Command("reel"), F.func(_is_admin))
async def cmd_reel(message: Message, command: CommandObject) -> None:
    """/reel <shop id>: make a new reel for the shop now."""
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer("Формат: /reel <id магазина>")
        return
    async with db.Session() as s:
        shop = await s.get(Shop, int(arg))
        if not shop:
            await message.answer("Нет такого магазина.")
            return
        try:
            reel = await reels.queue_reel(s, shop)
        except svc.ServiceError as e:
            await message.answer(str(e))
            return
        await s.commit()
    await message.answer(f"Рилс №{reel.id} в очереди, пришлю, когда будет готов.")


@router.message(Command("reels"), F.func(_is_admin))
async def cmd_reels(message: Message) -> None:
    from sqlalchemy import select

    from .db import Reel

    async with db.Session() as s:
        rows = list(await s.scalars(select(Reel).order_by(Reel.id.desc()).limit(30)))
        lines = [f"№{r.id} магазин {r.shop_id}: {r.status} {r.permalink or ''} {('(' + r.error[:80] + ')') if r.error and r.status != 'published' else ''}" for r in rows]
    await message.answer("\n".join(lines) or "Рилсов пока нет.")


@router.message(Command("posted", "removed"), F.func(_is_admin))
async def cmd_posted(message: Message, command: CommandObject) -> None:
    """/posted <reel id> <url> after posting by hand; /removed <reel id> after deleting it."""
    from .db import Reel

    parts = (command.args or "").split()
    if not parts or not parts[0].isdigit():
        await message.answer(f"Формат: /{command.command} <номер рилса>" + (" <ссылка>" if command.command == "posted" else ""))
        return
    async with db.Session() as s:
        reel = await s.get(Reel, int(parts[0]))
        if not reel:
            await message.answer("Нет такого рилса.")
            return
        if command.command == "removed":
            reel.status = "removed"
            notices = []
        else:
            notices = await reels.mark_published(s, reel, parts[1] if len(parts) > 1 else None)
        await s.commit()
    await message.answer("Готово.")
    await deliver(message.bot, notices)


@router.message(Command("ads"), F.func(_is_admin))
async def cmd_ads(message: Message) -> None:
    from sqlalchemy import select

    async with db.Session() as s:
        rows = list(await s.scalars(select(Campaign).where(Campaign.kind == "ad").order_by(Campaign.id.desc()).limit(30)))
        lines = []
        for c in rows:
            n = await ads.bookings_from(s, c.id)
            lines.append(
                f"#{c.id} магазин {c.shop_id} рилс {c.reel_id or '-'}: {c.ad_status or 'вручную'}, "
                f"${c.ad_spend_cents / 100:.2f} из ${c.ad_cap_cents / 100:.0f}, записей {n} {c.ad_note or ''}"
            )
        committed = await ads.total_ad_cents(s)
    lines.append(f"Бюджет пилота: ${committed / 100:.2f} из ${settings.ad_total_budget_cents / 100:.0f}")
    await message.answer("\n".join(lines)[:4096])


@router.message(Command("adpause"), F.func(_is_admin))
async def cmd_adpause(message: Message, command: CommandObject) -> None:
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer("Формат: /adpause <номер рекламы из /ads>")
        return
    async with db.Session() as s:
        c = await s.get(Campaign, int(arg))
        if not c or c.kind != "ad" or c.ad_status != "active":
            await message.answer("Нет активной рекламы с таким номером.")
            return
        try:
            await ads.MetaAdsClient().pause(c.meta_campaign_id)
        except ads.AdsError as e:
            await message.answer(f"Meta ответила ошибкой: {e}")
            return
        c.ad_status, c.ad_note = "paused", "вручную"
        await s.commit()
    await message.answer("Поставил на паузу.")


# ---------- everyone ----------


@router.message(CommandStart())
async def on_start(message: Message, command: CommandObject) -> None:
    await converse(message, "/start", start_code=command.args, is_start=True)


@router.message(F.text)
async def on_text(message: Message) -> None:
    await converse(message, message.text)


@router.message(F.photo | F.video | F.document | F.video_note)
async def on_media(message: Message) -> None:
    if message.photo:
        kind, file_id = "photo", message.photo[-1].file_id
    elif message.video:
        kind, file_id = "video", message.video.file_id
    elif message.video_note:
        kind, file_id = "video", message.video_note.file_id
    else:
        kind, file_id = "document", message.document.file_id
    async with db.Session() as s:
        shop = await svc.owner_shop(s, message.from_user.id)
        media = await svc.add_media(s, message.from_user.id, file_id, kind, shop.id if shop else None)
        await s.commit()
    note = f"[sent a {kind}, saved as upload {media.id}]"
    if message.caption:
        note += f" {message.caption}"
    await converse(message, note)


async def transcribe(bot: Bot, file_id: str, filename: str) -> str | None:
    """Speech to text with OpenAI. Returns None if it fails."""
    try:
        buf = await bot.download(file_id)
        r = await get_agent().client.audio.transcriptions.create(
            model=settings.transcribe_model, file=(filename, buf.read()),
            prompt="Разговор о записи в барбершоп или салон красоты в Ташкенте. Русский или узбекский.",
        )
        return (r.text or "").strip() or None
    except Exception:
        log.exception("transcription failed")
        return None


@router.message(F.voice | F.audio)
async def on_voice(message: Message) -> None:
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    file = message.voice or message.audio
    if file.duration and file.duration > 180:
        text = None
    else:
        text = await transcribe(message.bot, file.file_id, "voice.ogg" if message.voice else "audio.mp3")
    if text:
        await converse(message, f"[voice message, transcribed] {text}")
    else:
        await converse(message, "[sent a voice message that could not be understood; kindly ask them to write it as text]")


@router.message()
async def on_other(message: Message) -> None:
    await converse(message, "[sent a sticker or other content you cannot see]")


# ---------- scheduler ----------


async def scheduler(bot: Bot, every: int = 60) -> None:
    while True:
        try:
            async with db.Session() as s:
                notices = await svc.tick(s)
                await s.commit()
            await deliver(bot, notices)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(every)


async def reel_worker(bot: Bot, maker: reels.ReelMaker, every: int = 30) -> None:
    while True:
        try:
            async with db.Session() as s:
                await reels.queue_first_reels(s)
                reel = await reels.next_queued(s)
                notices = await maker.process(s, reel) if reel else []
                await s.commit()
            await deliver(bot, notices)
        except Exception:
            log.exception("reel worker failed")
        await asyncio.sleep(every)


async def ads_worker(bot: Bot, bot_username: str, every: int = 1800) -> None:
    client = ads.MetaAdsClient() if settings.ads_ready else None
    while True:
        try:
            async with db.Session() as s:
                notices = await ads.monitor(s, client)
                notices += await ads.plan_and_launch(s, client, bot_username)
                await s.commit()
            await deliver(bot, notices)
        except Exception:
            log.exception("ads worker failed")
        await asyncio.sleep(every)


async def run() -> None:
    global _agent
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not settings.bot_token or not settings.openai_api_key:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and OPENAI_API_KEY (see .env.example)")
    await db.init_db()
    bot = Bot(settings.bot_token)
    me = await bot.me()
    _agent = Agent(bot_username=me.username)
    dp = Dispatcher()
    dp.include_router(router)
    log.info("running as @%s; owner invite link: %s", me.username, svc.bot_link(me.username, settings.owner_start_code))
    asyncio.create_task(scheduler(bot))

    async def fetch(file_id: str, dest) -> None:
        await bot.download(file_id, destination=dest)

    maker = reels.ReelMaker(
        fetch, me.username, llm=_agent.client,
        instagram=InstagramClient() if settings.instagram_ready else None,
    )
    asyncio.create_task(reel_worker(bot, maker))
    asyncio.create_task(ads_worker(bot, me.username))
    if settings.ig_verify_token and settings.ig_access_token:
        from aiohttp import web

        igdm.sender = igdm.IgSender()
        app = igdm.make_app(_agent, lambda notices: deliver(bot, notices))
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", settings.webhook_port).start()
        log.info("Instagram webhook on :%s/ig/webhook", settings.webhook_port)
    await dp.start_polling(bot)
