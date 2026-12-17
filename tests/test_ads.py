"""Ads: launch only for reels without bookings, cap and pause rules, Meta calls mocked."""
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from persona import ads
from persona import services as svc
from persona.config import settings
from persona.db import Campaign, Reel
from persona.timeutil import utcnow


@pytest.fixture
def meta(monkeypatch):
    for k, v in {"meta_access_token": "t", "meta_ad_account_id": "act_1", "meta_page_id": "p1"}.items():
        object.__setattr__(settings, k, v)
    state = {"spend": "0", "calls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else dict(request.url.params)
        state["calls"].append((request.method, path, body))
        if path.endswith("/act_1/campaigns"):
            return httpx.Response(200, json={"id": "C1"})
        if path.endswith("/act_1/adsets"):
            assert body["lifetime_budget"] == "2000"
            assert json.loads(body["targeting"])["publisher_platforms"] == ["instagram"]
            return httpx.Response(200, json={"id": "S1"})
        if path.endswith("/act_1/adcreatives"):
            assert body["source_instagram_media_id"] == "m1"
            assert "start=s" in json.loads(body["call_to_action"])["value"]["link"]
            return httpx.Response(200, json={"id": "CR1"})
        if path.endswith("/act_1/ads"):
            return httpx.Response(200, json={"id": "A1"})
        if path.endswith("/C1/insights"):
            return httpx.Response(200, json={"data": [{"spend": state["spend"]}]})
        if path.endswith("/C1"):
            return httpx.Response(200, json={"success": True})
        return httpx.Response(400, json={"error": {"message": f"unexpected {path}"}})

    client = ads.MetaAdsClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    yield client, state
    for k in ("meta_access_token", "meta_ad_account_id", "meta_page_id"):
        object.__setattr__(settings, k, "")


async def published_reel(s, days_ago=4, ig_media_id="m1"):
    owner = await svc.get_or_create_user(s, 1)
    await svc.handle_start(s, owner, "owner")
    shop = await svc.owner_shop(s, 1)
    await svc.update_shop(s, shop, name="Barber X", address="Chilonzor")
    await svc.add_service(s, shop, "Стрижка", 80000)
    await svc.add_slots(s, shop, [utcnow() + timedelta(days=5)])
    await svc.agree_fee(s, shop)
    campaign = await svc.create_campaign(s, shop, note="reel")
    reel = Reel(shop_id=shop.id, campaign_id=campaign.id, status="published", ig_media_id=ig_media_id,
                published_at=utcnow() - timedelta(days=days_ago))
    s.add(reel)
    await s.flush()
    return shop, reel


async def test_launch_and_pause_on_expensive_bookings(session, meta):
    s = session
    client, state = meta
    shop, reel = await published_reel(s)
    notices = await ads.plan_and_launch(s, client, "persona_bot")
    assert "Запустил рекламу" in notices[0].text
    assert await ads.ad_candidates(s) == []  # the reel now has an ad, no second launch
    c = await s.scalar(select(Campaign).where(Campaign.kind == "ad"))
    assert c.ad_status == "active" and c.meta_campaign_id == "C1" and c.reel_id == reel.id

    state["spend"] = "3.10"
    assert await ads.monitor(s, client) == []
    assert c.ad_spend_cents == 310 and c.ad_spend_uzs == 38750
    state["spend"] = "4.50"  # > $4 per booking with no bookings
    notices = await ads.monitor(s, client)
    assert c.ad_status == "paused" and "на паузе" in notices[0].text
    assert state["calls"][-1][2].get("status") == "PAUSED"


async def test_cap_closes_campaign(session, meta):
    s = session
    client, state = meta
    object.__setattr__(settings, "ad_max_cost_per_booking_cents", 100000)
    try:
        await published_reel(s)
        await ads.plan_and_launch(s, client, "persona_bot")
        state["spend"] = "20.00"
        notices = await ads.monitor(s, client)
    finally:
        object.__setattr__(settings, "ad_max_cost_per_booking_cents", 400)
    assert "лимит" in notices[0].text
    assert await ads.total_ad_cents(s) == 2000


async def test_no_ad_when_reel_brought_bookings_or_too_new(session, meta):
    s = session
    client, _ = meta
    shop, reel = await published_reel(s, days_ago=1)
    assert await ads.ad_candidates(s) == []
    reel.published_at = utcnow() - timedelta(days=5)
    client_user = await svc.get_or_create_user(s, 2)
    await svc.handle_start(s, client_user, (await s.get(Campaign, reel.campaign_id)).code)
    slot = (await svc.free_slots(s, shop.id))[0]
    await svc.book(s, client_user, slot.id, "Ali")
    assert await ads.ad_candidates(s) == []


async def test_without_meta_only_suggests_once(session):
    s = session
    await published_reel(s, ig_media_id=None)
    notices = await ads.plan_and_launch(s, None, "persona_bot")
    assert len(notices) == 1 and "/newlink" in notices[0].text
    assert await ads.plan_and_launch(s, None, "persona_bot") == []
