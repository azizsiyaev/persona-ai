"""Upload a reel to S3-compatible storage and publish it on Persona AI's Instagram account.

Instagram content publishing: create a REELS container from a public video_url, wait until
its status_code is FINISHED, then media_publish. Docs:
https://developers.facebook.com/docs/instagram-platform/content-publishing/
"""
import asyncio
import logging
from pathlib import Path

import httpx

from .config import settings

log = logging.getLogger(__name__)


class PublishError(Exception):
    pass


def _s3():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url or None,
        aws_access_key_id=settings.s3_access_key or None,
        aws_secret_access_key=settings.s3_secret_key or None,
        region_name=settings.s3_region,
    )


async def upload_public(path: Path, key: str, expires: int = 3 * 3600) -> str:
    """Upload and return a signed URL Meta can fetch for the next few hours."""

    def _do() -> str:
        client = _s3()
        client.upload_file(str(path), settings.s3_bucket, key, ExtraArgs={"ContentType": "video/mp4"})
        return client.generate_presigned_url(
            "get_object", Params={"Bucket": settings.s3_bucket, "Key": key}, ExpiresIn=expires
        )

    return await asyncio.to_thread(_do)


class InstagramClient:
    def __init__(self, http: httpx.AsyncClient | None = None, poll_every: float = 10, max_polls: int = 60):
        self.http = http or httpx.AsyncClient(timeout=60)
        self.base = settings.ig_graph_base.rstrip("/")
        self.poll_every = poll_every
        self.max_polls = max_polls

    async def _call(self, method: str, path: str, **params) -> dict:
        params["access_token"] = settings.ig_access_token
        r = await self.http.request(method, f"{self.base}/{path}", params=params)
        data = r.json()
        if r.status_code >= 400 or "error" in data:
            raise PublishError(str(data.get("error", data))[:500])
        return data

    async def publish_reel(self, video_url: str, caption: str) -> tuple[str, str | None]:
        """Returns (media id, permalink)."""
        user = settings.ig_user_id
        container = await self._call(
            "POST", f"{user}/media", media_type="REELS", video_url=video_url, caption=caption, share_to_feed="true"
        )
        cid = container["id"]
        for _ in range(self.max_polls):
            status = await self._call("GET", cid, fields="status_code,status")
            code = status.get("status_code")
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED"):
                raise PublishError(f"container {cid}: {status.get('status') or code}")
            await asyncio.sleep(self.poll_every)
        else:
            raise PublishError(f"container {cid} not ready in time")
        media = await self._call("POST", f"{user}/media_publish", creation_id=cid)
        try:
            info = await self._call("GET", media["id"], fields="permalink")
            permalink = info.get("permalink")
        except PublishError:
            permalink = None
        return media["id"], permalink
