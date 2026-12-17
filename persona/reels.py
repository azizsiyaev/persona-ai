"""Reel pipeline: pick a shop, render a template reel, write a caption, post it (or hand it to the team)."""
import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import services as svc
from .config import settings
from .db import Media, Reel, Shop
from .instagram import InstagramClient, PublishError, upload_public
from .render import MediaItem, ReelText, RenderError, render_reel
from .texts import money
from .timeutil import utcnow

log = logging.getLogger(__name__)

# fetch(file_id, destination) downloads a Telegram file.
Fetcher = Callable[[str, Path], Awaitable[None]]

CAPTION_PROMPT = """Write an Instagram Reels caption in Russian for a barbershop or beauty salon in Tashkent, then the same in Uzbek (Latin).
Use ONLY these facts, never invent prices, discounts or claims:
{facts}
Style: catchy first line, 2-4 short lines per language, at most 3 emoji. End with the booking line exactly as given and 5-8 hashtags (Tashkent, the category, the district if known).
Booking line: {cta}
Return only the caption text."""


async def queue_reel(s: AsyncSession, shop: Shop) -> Reel:
    if shop.status != "active":
        raise svc.ServiceError("the shop is not active yet")
    reel = Reel(shop_id=shop.id)
    s.add(reel)
    await s.flush()
    return reel


async def queue_first_reels(s: AsyncSession) -> list[Reel]:
    """Every active shop with at least one photo or video gets its first reel automatically."""
    if not settings.auto_first_reel:
        return []
    out = []
    shops = await s.scalars(select(Shop).where(Shop.status == "active"))
    for shop in shops:
        has_reel = await s.scalar(select(Reel.id).where(Reel.shop_id == shop.id).limit(1))
        has_media = await s.scalar(
            select(Media.id).where(Media.shop_id == shop.id, Media.purpose == "shop", Media.kind.in_(("photo", "video"))).limit(1)
        )
        if not has_reel and has_media:
            out.append(await queue_reel(s, shop))
    return out


async def reel_facts(s: AsyncSession, shop: Shop) -> tuple[ReelText, str]:
    services = await svc.services_of(s, shop.id)
    main = min(services, key=lambda x: x.price_uzs) if services else None
    price = f"{main.name} {money(main.price_uzs)} сум" if main else ""
    hook = shop.offer or shop.description or shop.category or ""
    facts = [f"Name: {shop.name}", f"Category: {shop.category or '-'}", f"Address: {shop.address or '-'}"]
    if shop.description:
        facts.append(f"About: {shop.description}")
    if shop.offer:
        facts.append(f"Offer: {shop.offer}")
    facts += [f"Service: {x.name}, {money(x.price_uzs)} UZS" for x in services]
    slots = await svc.free_slots(s, shop.id, limit=3)
    if slots:
        facts.append("Has free slots in the next days")
    return ReelText(title=shop.name or "", hook=hook, price=price, cta=""), "\n".join(facts)


async def write_caption(llm: AsyncOpenAI | None, facts: str, cta: str) -> str:
    fallback = f"{facts.splitlines()[0].removeprefix('Name: ')}\n\n{cta}\n#ташкент #tashkent #barber #beauty"
    if llm is None:
        return fallback
    try:
        r = await llm.chat.completions.create(
            model=settings.openai_model,
            messages=[{"role": "user", "content": CAPTION_PROMPT.format(facts=facts, cta=cta)}],
        )
        text = (r.choices[0].message.content or "").strip()
        if cta not in text:
            text += f"\n\n{cta}"
        return text[:2100]  # Instagram caption limit is 2200
    except Exception:
        log.exception("caption generation failed, using fallback")
        return fallback


class ReelMaker:
    def __init__(
        self,
        fetch: Fetcher,
        bot_username: str,
        llm: AsyncOpenAI | None = None,
        instagram: InstagramClient | None = None,
    ):
        self.fetch = fetch
        self.bot_username = bot_username
        self.llm = llm
        self.instagram = instagram

    async def process(self, s: AsyncSession, reel: Reel) -> list[svc.Notice]:
        """Render and post one queued reel. Caller commits."""
        shop = await s.get(Shop, reel.shop_id)
        try:
            campaign = await svc.create_campaign(s, shop, kind="organic", note=f"reel {reel.id}")
        except svc.ServiceError as e:
            reel.status, reel.error = "failed", str(e)
            return self._team(f"Рилс №{reel.id} для «{shop.name}» не сделан: {e}")
        reel.campaign_id = campaign.id
        link = svc.bot_link(self.bot_username, campaign.code)
        text, facts = await reel_facts(s, shop)
        text.cta = f"Запись в Telegram: @{self.bot_username}"
        cta_line = f"Записаться / Yozilish: {link}"

        folder = Path(settings.media_dir) / f"shop{shop.id}"
        folder.mkdir(parents=True, exist_ok=True)
        rows = await s.scalars(
            select(Media)
            .where(Media.shop_id == shop.id, Media.purpose == "shop", Media.kind.in_(("photo", "video")))
            .order_by(Media.id.desc())
            .limit(6)
        )
        items = []
        for m in reversed(list(rows)):
            dest = folder / f"{m.id}.{'jpg' if m.kind == 'photo' else 'mp4'}"
            if not dest.exists():
                try:
                    await self.fetch(m.file_id, dest)
                except Exception:
                    log.exception("could not download media %s", m.id)
                    continue
            items.append(MediaItem(dest, m.kind))

        out = folder / f"reel{reel.id}.mp4"
        try:
            await asyncio.to_thread(render_reel, items, text, out, settings.reel_font, settings.reel_music_dir, reel.id)
        except RenderError as e:
            reel.status, reel.error = "failed", str(e)[:1000]
            return self._team(f"Рилс №{reel.id} для «{shop.name}»: ошибка рендера.\n{str(e)[:300]}")
        reel.video_path = str(out)
        reel.caption = await write_caption(self.llm, facts, cta_line)
        reel.status = "rendered"

        if not (settings.instagram_ready and self.instagram):
            reel.status = "manual"
            return [
                svc.Notice(
                    admin, f"Рилс №{reel.id} для «{shop.name}» готов. Instagram API не настроен, опубликуйте вручную, "
                    f"потом отправьте /posted {reel.id} <ссылка>.\n\n{reel.caption}"[:4000],
                    video_path=str(out), record=False,
                )
                for admin in settings.admin_ids
            ]
        try:
            url = await upload_public(out, f"reels/shop{shop.id}/reel{reel.id}.mp4")
            reel.ig_media_id, reel.permalink = await self.instagram.publish_reel(url, reel.caption)
        except (PublishError, Exception) as e:  # storage or Meta errors: hand over to the team
            log.exception("publishing reel %s failed", reel.id)
            reel.status, reel.error = "manual", str(e)[:1000]
            return [
                svc.Notice(admin, f"Рилс №{reel.id} не опубликован автоматически ({str(e)[:200]}). Опубликуйте вручную и отправьте /posted {reel.id} <ссылка>.\n\n{reel.caption}"[:4000], video_path=str(out), record=False)
                for admin in settings.admin_ids
            ]
        return await mark_published(s, reel, reel.permalink)

    def _team(self, text: str) -> list[svc.Notice]:
        return [svc.Notice(admin, text, record=False) for admin in settings.admin_ids]


async def mark_published(s: AsyncSession, reel: Reel, permalink: str | None) -> list[svc.Notice]:
    shop = await s.get(Shop, reel.shop_id)
    reel.status = "published"
    reel.permalink = permalink or reel.permalink
    reel.published_at = utcnow()
    lang = await svc.lang_of(s, shop.owner_tg_id)
    link = reel.permalink or ""
    text = (
        f"Сделали и опубликовали рилс про «{shop.name}» в нашем Instagram. Клиенты будут приходить сюда, и я сразу напишу вам о каждой записи. {link}"
        if lang == "ru"
        else f"«{shop.name}» haqida rils tayyorlab, Instagram sahifamizga joyladik. Mijozlar shu yerga keladi, har bir yozilish haqida darhol xabar beraman. {link}"
    )
    team = [svc.Notice(a, f"Рилс №{reel.id} опубликован: {link}", record=False) for a in settings.admin_ids]
    return [svc.Notice(shop.owner_tg_id, text.strip()), *team]


async def next_queued(s: AsyncSession) -> Reel | None:
    return await s.scalar(select(Reel).where(Reel.status == "queued").order_by(Reel.id).limit(1))


async def request_removal(s: AsyncSession, shop: Shop, reason: str) -> list[svc.Notice]:
    reels = list(await s.scalars(select(Reel).where(Reel.shop_id == shop.id, Reel.status == "published")))
    links = ", ".join(r.permalink or f"№{r.id}" for r in reels) or "нет опубликованных"
    return [
        svc.Notice(a, f"Владелец «{shop.name}» просит убрать рилс(ы): {links}\nПричина: {reason}\nПосле удаления: /removed <номер рилса>", record=False)
        for a in settings.admin_ids
    ]
