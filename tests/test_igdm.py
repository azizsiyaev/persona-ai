"""Instagram Direct: webhook parsing, signature, agent turn, moving the booking to Telegram."""
import hashlib
import hmac
from datetime import timedelta

from sqlalchemy import select

from persona import db, igdm
from persona import services as svc
from persona.agent import Agent
from persona.db import Booking, User
from persona.timeutil import utcnow
from tests.test_agent import FakeLLM, reply, tool_call


def test_parse_skips_echo_and_reads_ad_referral():
    payload = {
        "entry": [
            {
                "messaging": [
                    {"sender": {"id": "555"}, "message": {"text": "Салам", "referral": {"ad_id": "A1"}}},
                    {"sender": {"id": "555"}, "message": {"text": "echo", "is_echo": True}},
                    {"sender": {"id": "556"}, "message": {"attachments": [{"type": "image"}]}},
                ]
            }
        ]
    }
    events = igdm.parse_events(payload)
    assert events[0] == {"sender": "555", "text": "Салам", "ad_id": "A1", "ref": None}
    assert len(events) == 2 and "photo" in events[1]["text"]


def test_signature():
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"sec", body, hashlib.sha256).hexdigest()
    assert igdm.verify_signature(body, sig, "sec")
    assert not igdm.verify_signature(body, "sha256=bad", "sec")


class FakeSender:
    def __init__(self):
        self.sent = []

    async def send_text(self, igsid, text):
        self.sent.append((igsid, text))


async def test_ig_client_books_then_moves_to_telegram(session):
    s = session
    owner = await svc.get_or_create_user(s, 10)
    await svc.handle_start(s, owner, "owner")
    shop = await svc.owner_shop(s, 10)
    await svc.update_shop(s, shop, name="Barber X", address="Chilonzor")
    await svc.add_service(s, shop, "Стрижка", 80000)
    added, _ = await svc.add_slots(s, shop, [utcnow() + timedelta(days=2)])
    await svc.agree_fee(s, shop)
    campaign = await svc.create_campaign(s, shop, kind="ad")
    campaign.meta_ad_id = "A1"
    await s.commit()

    llm = FakeLLM(
        [
            reply(calls=[tool_call(1, "book_slot", {"slot_id": added[0].id, "client_name": "Ali"})]),
            reply("Записал! Откройте ссылку в Telegram, туда придут напоминания."),
        ]
    )
    sender, delivered = FakeSender(), []
    igdm.sender = sender

    async def deliver(notices):
        delivered.extend(notices)

    try:
        await igdm.handle_event({"sender": "555", "text": "Хочу на стрижку", "ad_id": "A1", "ref": None},
                                Agent(client=llm, bot_username="persona_bot"), deliver)
        assert sender.sent[0][0] == "555" and "Записал" in sender.sent[0][1]
        assert delivered[0].tg_id == 10  # owner asked on Telegram
        system = llm.requests[0]["messages"][0]["content"]
        assert "Instagram Direct" in system and "start=igl_" in system and "Barber X" in system

        async with db.Session() as s2:
            ig_user = await s2.get(User, -555)
            assert ig_user.current_campaign_id == campaign.id
            # Window open -> can message; closed -> dropped.
            assert await igdm.send_to_ig_user(-555, "hi")
            ig_user.last_inbound_at = utcnow() - timedelta(hours=25)
            await s2.commit()
        assert not await igdm.send_to_ig_user(-555, "late")

        async with db.Session() as s3:
            ig_user = await s3.get(User, -555)
            tg_user = await svc.get_or_create_user(s3, 77)
            note = await svc.handle_start(s3, tg_user, f"igl_{ig_user.link_token}")
            assert "1 booking(s) moved" in note
            booking = await s3.scalar(select(Booking))
            assert booking.client_tg_id == 77 and tg_user.current_shop_id == shop.id
    finally:
        igdm.sender = None
