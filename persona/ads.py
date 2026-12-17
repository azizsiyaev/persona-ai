"""Paid ads: only for reels that brought no bookings organically, capped at about $20 each.

Rules from the MVP plan:
- organic first; an ad runs only when a published reel brought no bookings after AD_AFTER_DAYS;
- at most AD_CAP_CENTS per campaign and AD_TOTAL_BUDGET_CENTS across the pilot;
- only for shops with free slots at least 3 days out (ad review can take a while);
- no new ads and pause running ones while a shop has unpaid fees or unanswered visit questions;
- pause when the cost per booking passes AD_MAX_COST_PER_BOOKING_CENTS.

Meta objects: a traffic campaign -> ad set with a lifetime budget, Instagram placements around Tashkent ->
an ad whose creative reuses the published reel and links to the bot with the campaign's own start code.
"""
import json
import logging
from datetime import timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import services as svc
from .config import settings
from .db import Booking, Campaign, Reel, Shop, Slot
from .timeutil import utcnow

log = logging.getLogger(__name__)

TASHKENT = {"latitude": 41.3111, "longitude": 69.2797, "radius": 25, "distance_unit": "kilometer"}
MIN_SLOT_LEAD = timedelta(days=3)


class AdsError(Exception):
    pass


# ---------- Meta Marketing API ----------


class MetaAdsClient:
    def __init__(self, http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(timeout=60)
        self.base = settings.meta_graph_base.rstrip("/")

    async def _call(self, method: str, path: str, **params) -> dict:
        data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
        data["access_token"] = settings.meta_access_token
        if method == "GET":
            r = await self.http.get(f"{self.base}/{path}", params=data)
        else:
            r = await self.http.post(f"{self.base}/{path}", data=data)
        body = r.json()
        if r.status_code >= 400 or "error" in body:
            raise AdsError(str(body.get("error", body))[:500])
        return body

    async def launch(self, name: str, ig_media_id: str, link: str, cap_cents: int, days: int) -> dict[str, str]:
        act = settings.meta_ad_account_id
        campaign = await self._call(
            "POST", f"{act}/campaigns", name=name, objective="OUTCOME_TRAFFIC", status="PAUSED",
            special_ad_categories=[], is_adset_budget_sharing_enabled="false",
        )
        end = utcnow() + timedelta(days=days)
        adset = await self._call(
            "POST", f"{act}/adsets", name=name, campaign_id=campaign["id"], status="ACTIVE",
            lifetime_budget=cap_cents, end_time=end.strftime("%Y-%m-%dT%H:%M:%S+0000"),
            billing_event="IMPRESSIONS", optimization_goal="LINK_CLICKS", bid_strategy="LOWEST_COST_WITHOUT_CAP",
            destination_type="WEBSITE",
            targeting={
                "geo_locations": {"custom_locations": [TASHKENT]},
                "age_min": 18, "age_max": 55,
                "publisher_platforms": ["instagram"],
                "instagram_positions": ["reels", "stream", "story"],
            },
        )
        spec = {
            "object_id": settings.meta_page_id,
            "source_instagram_media_id": ig_media_id,
            "call_to_action": {"type": "BOOK_NOW", "value": {"link": link}},
        }
        if settings.meta_ig_actor_id:
            spec["instagram_user_id"] = settings.meta_ig_actor_id
        creative = await self._call("POST", f"{act}/adcreatives", name=name, **spec)
        ad = await self._call(
            "POST", f"{act}/ads", name=name, adset_id=adset["id"], status="ACTIVE",
            creative={"creative_id": creative["id"]},
        )
        await self._call("POST", campaign["id"], status="ACTIVE")
        return {"campaign": campaign["id"], "adset": adset["id"], "ad": ad["id"]}

    async def spend_cents(self, campaign_id: str) -> int:
        body = await self._call("GET", f"{campaign_id}/insights", fields="spend", date_preset="maximum")
        rows = body.get("data") or []
        return int(round(float(rows[0].get("spend", 0)) * 100)) if rows else 0

    async def pause(self, campaign_id: str) -> None:
        await self._call("POST", campaign_id, status="PAUSED")


# ---------- decisions ----------


async def bookings_from(s: AsyncSession, campaign_id: int) -> int:
    return await s.scalar(
        select(func.count()).select_from(Booking).where(
            Booking.campaign_id == campaign_id, Booking.status.in_(("pending_owner", "confirmed", "visited"))
        )
    )


async def total_ad_cents(s: AsyncSession) -> int:
    """Committed pilot budget: spend so far plus what running campaigns may still spend."""
    rows = await s.scalars(select(Campaign).where(Campaign.kind == "ad"))
    total = 0
    for c in rows:
        total += c.ad_cap_cents if c.ad_status == "active" else c.ad_spend_cents
    return total


async def ad_candidates(s: AsyncSession, now=None) -> list[tuple[Reel, list[str]]]:
    """Published reels old enough with no bookings. Returns (reel, reasons it can't run now)."""
    now = now or utcnow()
    out = []
    reels = await s.scalars(
        select(Reel).where(Reel.status == "published", Reel.published_at <= now - timedelta(days=settings.ad_after_days))
    )
    for reel in reels:
        if reel.campaign_id is None or await bookings_from(s, reel.campaign_id):
            continue
        if await s.scalar(select(Campaign.id).where(Campaign.reel_id == reel.id, Campaign.kind == "ad")):
            continue
        shop = await s.get(Shop, reel.shop_id)
        reasons = []
        if shop.status != "active":
            reasons.append("shop not active")
        reasons += await svc.campaign_blockers(s, shop)
        far_slot = await s.scalar(
            select(Slot.id).where(Slot.shop_id == shop.id, Slot.status == "free", Slot.start_at >= now + MIN_SLOT_LEAD).limit(1)
        )
        if not far_slot:
            reasons.append("no free slots 3+ days out")
        if await total_ad_cents(s) + settings.ad_cap_cents > settings.ad_total_budget_cents:
            reasons.append("pilot ad budget used up")
        if not reel.ig_media_id:
            reasons.append("reel was posted by hand (no Instagram media id); boost it in the Instagram app")
        out.append((reel, reasons))
    return out


def _team(text: str) -> list[svc.Notice]:
    return [svc.Notice(a, text, record=False) for a in settings.admin_ids]


async def plan_and_launch(s: AsyncSession, client: MetaAdsClient | None, bot_username: str) -> list[svc.Notice]:
    notices: list[svc.Notice] = []
    for reel, reasons in await ad_candidates(s):
        shop = await s.get(Shop, reel.shop_id)
        if reasons or client is None or not settings.ads_ready:
            if not reel.ad_suggested:
                reel.ad_suggested = True
                why = "; ".join(reasons) if reasons else "Meta Ads API не настроен"
                notices += _team(
                    f"Рилс №{reel.id} («{shop.name}») {settings.ad_after_days} дн. без записей. "
                    f"Нужна реклама до ${settings.ad_cap_cents / 100:.0f}, но автоматически не запускаю: {why}. "
                    f"Ссылка для рекламы: /newlink {shop.id} ad"
                )
            continue
        campaign = await svc.create_campaign(s, shop, kind="ad", note=f"ad for reel {reel.id}")
        campaign.reel_id = reel.id
        campaign.ad_cap_cents = settings.ad_cap_cents
        link = svc.bot_link(bot_username, campaign.code)
        try:
            ids = await client.launch(f"Persona {shop.name} reel {reel.id}", reel.ig_media_id, link, settings.ad_cap_cents, settings.ad_days)
        except AdsError as e:
            campaign.ad_status, campaign.ad_note = "failed", str(e)
            reel.ad_suggested = True
            notices += _team(f"Реклама для рилса №{reel.id} («{shop.name}») не запустилась: {e}")
            continue
        campaign.ad_status = "active"
        campaign.meta_campaign_id, campaign.meta_adset_id, campaign.meta_ad_id = ids["campaign"], ids["adset"], ids["ad"]
        notices += _team(
            f"Запустил рекламу для рилса №{reel.id} («{shop.name}»): лимит ${settings.ad_cap_cents / 100:.0f}, "
            f"{settings.ad_days} дн. Объявление пройдёт проверку Meta."
        )
    return notices


async def monitor(s: AsyncSession, client: MetaAdsClient | None) -> list[svc.Notice]:
    """Update spend; pause on cost per booking, unpaid fees or open visit questions; close at the cap."""
    if client is None:
        return []
    notices = []
    running = await s.scalars(select(Campaign).where(Campaign.kind == "ad", Campaign.ad_status == "active"))
    for c in running:
        shop = await s.get(Shop, c.shop_id)
        try:
            c.ad_spend_cents = await client.spend_cents(c.meta_campaign_id)
        except AdsError as e:
            log.warning("insights failed for %s: %s", c.id, e)
            continue
        c.ad_spend_uzs = c.ad_spend_cents * settings.usd_uzs // 100
        bookings = await bookings_from(s, c.id)
        reason = None
        if c.ad_spend_cents >= c.ad_cap_cents:
            c.ad_status = "done"
            notices += _team(f"Реклама #{c.id} («{shop.name}») потратила лимит ${c.ad_spend_cents / 100:.2f}, записей: {bookings}.")
            continue
        if c.ad_spend_cents > settings.ad_max_cost_per_booking_cents * (bookings + 1):
            reason = f"дорогие записи: ${c.ad_spend_cents / 100:.2f} потрачено, записей {bookings}"
        blockers = await svc.campaign_blockers(s, shop)
        if blockers:
            reason = ", ".join(blockers)
        if reason:
            try:
                await client.pause(c.meta_campaign_id)
            except AdsError as e:
                notices += _team(f"Не смог поставить на паузу рекламу #{c.id}: {e}")
                continue
            c.ad_status, c.ad_note = "paused", reason
            notices += _team(f"Реклама #{c.id} («{shop.name}») на паузе: {reason}.")
    return notices
