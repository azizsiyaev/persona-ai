"""Instagram Direct: webhook in, Send API out. Same agent as Telegram.

Webhooks: https://developers.facebook.com/documentation/business-messaging/instagram-messaging/webhooks
Needs instagram_manage_messages (App Review) before strangers' messages reach the webhook.
Replies are allowed only within 24 hours of the person's last message, so the agent moves bookings to Telegram.
"""
import asyncio
import hashlib
import hmac
import json
import logging
from collections import defaultdict
from datetime import timedelta

import httpx
from aiohttp import web

from . import db
from . import services as svc
from .config import settings
from .db import User
from .texts import t
from .timeutil import utcnow

log = logging.getLogger(__name__)
WINDOW = timedelta(hours=24)
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class IgSender:
    def __init__(self, http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(timeout=30)

    async def send_text(self, igsid: str, text: str) -> None:
        r = await self.http.post(
            f"{settings.ig_graph_base.rstrip('/')}/{settings.ig_user_id}/messages",
            params={"access_token": settings.ig_access_token},
            json={"recipient": {"id": igsid}, "message": {"text": text[:1000]}},
        )
        if r.status_code >= 400:
            raise RuntimeError(f"Instagram send failed: {r.text[:300]}")


sender: IgSender | None = None


async def send_to_ig_user(user_id: int, text: str) -> bool:
    """Send to an Instagram user if the 24h window is open. Returns False if it could not be sent."""
    if sender is None:
        return False
    async with db.Session() as s:
        user = await s.get(User, user_id)
    if not user or not user.ig_id:
        return False
    if not user.last_inbound_at or utcnow() - user.last_inbound_at > WINDOW:
        log.info("24h window closed for ig user %s, message dropped", user_id)
        return False
    await sender.send_text(user.ig_id, text)
    return True


def verify_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not secret:
        return True  # signature check off (local testing)
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def parse_events(payload: dict) -> list[dict]:
    """Flatten a webhook payload to [{sender, text, ad_id, ref}] for incoming, non-echo messages."""
    events = []
    for entry in payload.get("entry", []):
        for m in entry.get("messaging", []):
            msg = m.get("message") or {}
            if msg.get("is_echo") or str(m.get("sender", {}).get("id")) == settings.ig_user_id:
                continue
            referral = msg.get("referral") or m.get("referral") or {}
            text = msg.get("text")
            if not text and msg.get("attachments"):
                text = "[sent a photo or other attachment you cannot see]"
            if not text and not referral:
                continue
            events.append(
                {
                    "sender": str(m["sender"]["id"]),
                    "text": text or "[opened the chat from an ad]",
                    "ad_id": referral.get("ad_id"),
                    "ref": referral.get("ref"),
                }
            )
    return events


async def handle_event(event: dict, agent, deliver) -> None:
    igsid = event["sender"]
    async with _locks[igsid]:
        lang = "ru"
        try:
            async with db.Session() as s:
                user = await svc.get_or_create_ig_user(s, igsid)
                lang = user.lang
                text = event["text"]
                if event.get("ad_id") or event.get("ref"):
                    note = await svc.attribute_ig_entry(s, user, event.get("ad_id"), event.get("ref"))
                    if note:
                        text = f"(system note: {note})\n{text}"
                result = await agent.run(s, user, text)
                await s.commit()
        except Exception:
            log.exception("instagram turn failed for %s", igsid)
            if sender:
                await sender.send_text(igsid, t("error", lang))
            return
        if result.reply and sender:
            await sender.send_text(igsid, result.reply)
        await deliver(result.notices)


def make_app(agent, deliver) -> web.Application:
    async def verify(request: web.Request) -> web.Response:
        q = request.query
        if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == settings.ig_verify_token:
            return web.Response(text=q.get("hub.challenge", ""))
        return web.Response(status=403)

    async def receive(request: web.Request) -> web.Response:
        body = await request.read()
        if not verify_signature(body, request.headers.get("X-Hub-Signature-256"), settings.meta_app_secret):
            return web.Response(status=403)
        for event in parse_events(json.loads(body or b"{}")):
            asyncio.create_task(handle_event(event, agent, deliver))
        return web.Response(text="ok")  # answer fast; Meta retries slow webhooks

    app = web.Application()
    app.router.add_get("/ig/webhook", verify)
    app.router.add_post("/ig/webhook", receive)
    app.router.add_get("/health", lambda r: web.Response(text="ok"))
    return app
