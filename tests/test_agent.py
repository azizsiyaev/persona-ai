"""Agent loop with a scripted fake OpenAI client."""
import json
from types import SimpleNamespace as NS

from persona import services as svc
from persona.agent import Agent
from persona.db import Shop


def tool_call(i, name, args):
    return NS(id=f"c{i}", function=NS(name=name, arguments=json.dumps(args)))


def reply(content=None, calls=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=calls))])


class FakeLLM:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.chat = NS(completions=NS(create=self.create))

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.script.pop(0)


async def test_owner_onboarding_turn(session):
    s = session
    user = await svc.get_or_create_user(s, 10)
    await svc.handle_start(s, user, "owner")
    llm = FakeLLM(
        [
            reply(
                calls=[
                    tool_call(1, "set_language", {"lang": "ru"}),
                    tool_call(2, "update_shop_profile", {"name": "Barber X", "address": "Юнусабад"}),
                    tool_call(3, "add_service", {"name": "Стрижка", "price_uzs": 80000}),
                    tool_call(4, "add_slots", {"times": ["2099-01-01 10:00", "2099-01-01 11:00"]}),
                    tool_call(5, "answer_booking", {"booking_id": 777, "accept": True}),
                ]
            ),
            reply("Записал! Согласны с комиссией за визит?"),
        ]
    )
    result = await Agent(client=llm).run(s, user, "Барбершоп Barber X на Юнусабаде, стрижка 80 тысяч")
    assert result.reply.startswith("Записал")
    shop = await svc.owner_shop(s, 10)
    assert shop.name == "Barber X" and len(await svc.free_slots(s, shop.id)) == 2
    # The second request sees tool results and the refreshed DATA block.
    second = llm.requests[1]["messages"]
    assert "Стрижка" in second[0]["content"]
    errors = [m for m in second if m["role"] == "tool" and "error" in m["content"]]
    assert len(errors) == 1  # booking 777 does not exist
    history = await svc.history(s, 10, 10)
    assert [m.role for m in history] == ["user", "assistant"]


async def test_client_books_and_owner_is_notified(session):
    s = session
    owner = await svc.get_or_create_user(s, 10)
    await svc.handle_start(s, owner, "owner")
    shop = await svc.owner_shop(s, 10)
    await svc.update_shop(s, shop, name="Barber X", address="Юнусабад")
    await svc.add_service(s, shop, "Стрижка", 80000)
    from datetime import timedelta

    from persona.timeutil import utcnow

    added, _ = await svc.add_slots(s, shop, [utcnow() + timedelta(days=2)])
    await svc.agree_fee(s, shop)
    campaign = await svc.create_campaign(s, shop)
    client = await svc.get_or_create_user(s, 20)
    await svc.handle_start(s, client, campaign.code)
    llm = FakeLLM(
        [
            reply(calls=[tool_call(1, "book_slot", {"slot_id": added[0].id, "client_name": "Ali"})]),
            reply("Отлично, Али! Жду подтверждения от мастера."),
        ]
    )
    result = await Agent(client=llm).run(s, client, "Запишите меня, я Али")
    assert result.notices[0].tg_id == 10
    assert "slot" in llm.requests[0]["messages"][0]["content"]
    # Owner-only tools are refused for clients.
    llm2 = FakeLLM([reply(calls=[tool_call(1, "agree_to_fee", {})]), reply("ok")])
    await Agent(client=llm2).run(s, client, "hi")
    assert "only for shop owners" in llm2.requests[1]["messages"][-1]["content"]
    assert (await s.get(Shop, shop.id)).status == "active"


async def test_voice_transcription(monkeypatch):
    import io

    from persona import bot

    class FakeBot:
        async def download(self, file_id):
            return io.BytesIO(b"OggS...")

    async def create(**kwargs):
        assert kwargs["file"][0] == "voice.ogg"
        return NS(text=" Хочу записаться на завтра ")

    llm = NS(audio=NS(transcriptions=NS(create=create)))
    monkeypatch.setattr(bot, "_agent", NS(client=llm))
    assert await bot.transcribe(FakeBot(), "f1", "voice.ogg") == "Хочу записаться на завтра"

    async def broken(**kwargs):
        raise RuntimeError("down")

    llm.audio.transcriptions.create = broken
    assert await bot.transcribe(FakeBot(), "f1", "voice.ogg") is None
