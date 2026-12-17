"""All datetimes are stored as naive UTC; owners and clients see local time."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .config import settings

TZ = ZoneInfo(settings.timezone)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc).astimezone(TZ).replace(tzinfo=None)


def from_local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


def parse_local(text: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' in local time and return naive UTC."""
    return from_local(datetime.strptime(text.strip().replace("T", " ")[:16], "%Y-%m-%d %H:%M"))


def fmt(dt: datetime) -> str:
    return to_local(dt).strftime("%d.%m.%Y %H:%M")


def fmt_iso(dt: datetime) -> str:
    return to_local(dt).strftime("%Y-%m-%d %H:%M")
