"""Reel pipeline: render with ffmpeg, caption, hand-off to the team or publish via a mocked Instagram."""
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from persona import instagram, reels
from persona import services as svc
from persona.config import settings
from persona.db import Reel
from persona.timeutil import utcnow

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    object.__setattr__(settings, "media_dir", str(tmp_path / "media"))
    src = tmp_path / "src.jpg"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=640x480:d=1", "-frames:v", "1", str(src)], check=True)

    async def fetch(file_id, dest):
        shutil.copy(src, dest)

    return fetch


async def shop_with_media(s):
    owner = await svc.get_or_create_user(s, 1)
    await svc.handle_start(s, owner, "owner")
    shop = await svc.owner_shop(s, 1)
    await svc.update_shop(s, shop, name="Barber X", address="Chilonzor", offer="-20% на первую стрижку")
    await svc.add_service(s, shop, "Стрижка", 80000)
    await svc.add_slots(s, shop, [utcnow() + timedelta(days=1)])
    await svc.agree_fee(s, shop)
    await svc.add_media(s, 1, "file-a", "photo", shop.id)
    return shop


async def test_first_reel_goes_to_team_without_instagram(session, media_dir):
    s = session
    shop = await shop_with_media(s)
    queued = await reels.queue_first_reels(s)
    assert len(queued) == 1 and await reels.queue_first_reels(s) == []
    reel = await reels.next_queued(s)
    notices = await reels.ReelMaker(media_dir, "persona_bot").process(s, reel)
    assert reel.status == "manual", reel.error
    assert Path(reel.video_path).exists()
    assert notices[0].tg_id == 999 and notices[0].video_path == reel.video_path
    assert "t.me/persona_bot?start=s" in reel.caption
    # The team posts it by hand; the owner hears about it.
    notices = await reels.mark_published(s, reel, "https://instagram.com/reel/abc")
    assert notices[0].tg_id == 1 and "instagram.com/reel/abc" in notices[0].text
    assert shop.id == reel.shop_id


async def test_publish_through_instagram(session, media_dir, monkeypatch):
    s = session
    await shop_with_media(s)
    for k, v in {"ig_user_id": "17841", "ig_access_token": "tok", "s3_bucket": "b"}.items():
        object.__setattr__(settings, k, v)

    async def fake_upload(path, key, expires=0):
        return f"https://cdn.example/{key}"

    monkeypatch.setattr(reels, "upload_public", fake_upload)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith("/17841/media"):
            assert request.url.params["media_type"] == "REELS"
            return httpx.Response(200, json={"id": "c1"})
        if path.endswith("/c1"):
            done = sum(1 for c in calls if c[1].endswith("/c1")) > 1
            return httpx.Response(200, json={"status_code": "FINISHED" if done else "IN_PROGRESS"})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "m1"})
        if path.endswith("/m1"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/m1/"})
        return httpx.Response(404, json={"error": {"message": "unexpected"}})

    ig = instagram.InstagramClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), poll_every=0)
    try:
        await reels.queue_first_reels(s)
        reel = await reels.next_queued(s)
        notices = await reels.ReelMaker(media_dir, "persona_bot", instagram=ig).process(s, reel)
    finally:
        for k in ("ig_user_id", "ig_access_token", "s3_bucket"):
            object.__setattr__(settings, k, "")
    assert reel.status == "published" and reel.ig_media_id == "m1"
    assert notices[0].tg_id == 1 and "instagram.com/reel/m1" in notices[0].text
    assert (await s.get(Reel, reel.id)).permalink.endswith("/m1/")


async def test_inactive_shop_gets_no_reel(session, media_dir):
    s = session
    owner = await svc.get_or_create_user(s, 1)
    await svc.handle_start(s, owner, "owner")
    shop = await svc.owner_shop(s, 1)
    await svc.add_media(s, 1, "file-a", "photo", shop.id)
    assert await reels.queue_first_reels(s) == []
    with pytest.raises(svc.ServiceError):
        await reels.queue_reel(s, shop)
