"""End-to-end money path without Telegram or OpenAI."""
from datetime import timedelta

import pytest

from persona import services as svc
from persona.db import Booking, Fee, Slot
from persona.timeutil import utcnow

OWNER, CLIENT, ADMIN = 1, 2, 999


async def active_shop(s, hours_ahead=48):
    owner = await svc.get_or_create_user(s, OWNER)
    await svc.handle_start(s, owner, "owner")
    shop = await svc.owner_shop(s, OWNER)
    missing = await svc.update_shop(s, shop, name="Barber X", address="Chilonzor 5")
    assert "agreement to the per-visit fee" in missing
    service = await svc.add_service(s, shop, "Стрижка", 100_000, 45)
    start = (utcnow() + timedelta(hours=hours_ahead)).replace(second=0, microsecond=0)
    added, _ = await svc.add_slots(s, shop, [start, start - timedelta(days=10)])
    assert len(added) == 1
    assert await svc.agree_fee(s, shop) == []
    assert shop.status == "active"
    return shop, service, added[0]


async def test_full_money_path(session):
    s = session
    shop, service, slot = await active_shop(s)
    campaign = await svc.create_campaign(s, shop)
    client = await svc.get_or_create_user(s, CLIENT)
    note = await svc.handle_start(s, client, campaign.code)
    assert "Barber X" in note and client.role == "client"

    booking, notices = await svc.book(s, client, slot.id, "Ali", "+998901234567")
    assert booking.campaign_id == campaign.id
    assert notices[0].tg_id == OWNER and "Ali" in notices[0].text
    assert (await s.get(Slot, slot.id)).status == "held"
    with pytest.raises(svc.ServiceError):
        await svc.book(s, client, slot.id, "Ali")

    notices = await svc.answer_booking(s, shop, booking.id, accept=True)
    assert notices[0].tg_id == CLIENT and "Chilonzor" in notices[0].text

    # Reminders: day before, then two hours before.
    out = await svc.tick(s, now=booking.start_at - timedelta(hours=20))
    assert [n.tg_id for n in out] == [CLIENT]
    out = await svc.tick(s, now=booking.start_at - timedelta(hours=1))
    assert [n.tg_id for n in out] == [CLIENT]
    assert await svc.tick(s, now=booking.start_at - timedelta(minutes=30)) == []

    # Visit question to the owner at the end, then once more 2h later, then never.
    out = await svc.tick(s, now=booking.end_at + timedelta(minutes=1))
    assert out[0].tg_id == OWNER and str(booking.id) in out[0].text
    assert await svc.tick(s, now=booking.end_at + timedelta(minutes=30)) == []
    assert len(await svc.tick(s, now=booking.end_at + timedelta(hours=2, minutes=2))) == 1
    assert await svc.tick(s, now=booking.end_at + timedelta(hours=6)) == []

    # Can't report a visit that has not happened: simulate time by moving booking back.
    booking.start_at -= timedelta(days=3)
    booking.end_at -= timedelta(days=3)
    notices = await svc.report_visit(s, shop, booking.id, came=True)
    assert "30 000" in notices[0].text and "8600" in notices[0].text
    fee = (await svc.open_fees(s, shop.id))[0]
    assert fee.amount_uzs == 30_000  # 25% of 100k = 25k, floor is 30k
    assert await svc.campaign_blockers(s, shop) == ["1 unpaid fee(s)"]

    media = await svc.add_media(s, OWNER, "file123", "photo", shop.id)
    notices = await svc.attach_payment_screenshot(s, shop, fee.id, media.id)
    assert notices[0].tg_id == ADMIN and notices[0].photo_file_id == "file123"
    notices = await svc.mark_fee(s, fee.id, paid=True)
    assert notices[0].tg_id == OWNER
    assert (await s.get(Fee, fee.id)).status == "paid"
    assert await svc.campaign_blockers(s, shop) == []
    assert "визиты 1" in (await svc.stats(s))[0]


async def test_no_show_has_no_fee(session):
    s = session
    shop, _, slot = await active_shop(s)
    client = await svc.get_or_create_user(s, CLIENT, name="Ali")
    booking, _ = await svc.book(s, client, slot.id, "Ali")
    await svc.answer_booking(s, shop, booking.id, accept=True)
    booking.start_at -= timedelta(days=3)
    assert await svc.report_visit(s, shop, booking.id, came=False) == []
    assert (await s.get(Booking, booking.id)).status == "no_show"
    assert await svc.open_fees(s, shop.id) == []


async def test_owner_silence_expires_booking(session):
    s = session
    shop, _, slot = await active_shop(s)
    client = await svc.get_or_create_user(s, CLIENT)
    booking, _ = await svc.book(s, client, slot.id, "Ali")
    out = await svc.tick(s, now=booking.created_at + timedelta(minutes=31))
    assert [n.tg_id for n in out] == [OWNER]
    out = await svc.tick(s, now=booking.created_at + timedelta(hours=3, minutes=1))
    assert sorted(n.tg_id for n in out) == [OWNER, CLIENT]
    assert booking.status == "expired"
    assert (await s.get(Slot, slot.id)).status == "free"


async def test_decline_and_cancel_free_the_slot(session):
    s = session
    shop, _, slot = await active_shop(s)
    client = await svc.get_or_create_user(s, CLIENT)
    booking, _ = await svc.book(s, client, slot.id, "Ali")
    await svc.answer_booking(s, shop, booking.id, accept=False)
    assert (await s.get(Slot, slot.id)).status == "free"
    booking2, _ = await svc.book(s, client, slot.id, "Ali")
    await svc.answer_booking(s, shop, booking2.id, accept=True)
    notices = await svc.cancel_by_client(s, client, booking2.id)
    assert notices[0].tg_id == OWNER
    assert (await s.get(Slot, slot.id)).status == "free"


def test_fee_rounding():
    assert svc.fee_for(100_000) == 30_000
    assert svc.fee_for(200_000) == 50_000
    assert svc.fee_for(155_000) == 39_000


async def test_same_cyrillic_service_is_updated_not_duplicated(session):
    s = session
    shop, service, _ = await active_shop(s)
    again = await svc.add_service(s, shop, "стрижка ", 120_000, 60)
    assert again.id == service.id and again.price_uzs == 120_000
