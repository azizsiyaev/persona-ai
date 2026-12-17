"""Database models. SQLite for local runs; set DATABASE_URL for Postgres."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import settings
from .timeutil import utcnow


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    role: Mapped[str] = mapped_column(String(16), default="new")  # new | owner | client
    lang: Mapped[str] = mapped_column(String(4), default="ru")  # ru | uz
    name: Mapped[str | None] = mapped_column(String(128))
    phone: Mapped[str | None] = mapped_column(String(32))
    username: Mapped[str | None] = mapped_column(String(64))
    # Telegram users keep their Telegram id as tg_id. Instagram Direct users get tg_id = -IGSID.
    channel: Mapped[str] = mapped_column(String(4), default="tg")  # tg | ig
    ig_id: Mapped[str | None] = mapped_column(String(64))
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime)
    # An Instagram user opens t.me/<bot>?start=igl_<token> to move their booking to Telegram.
    link_token: Mapped[str | None] = mapped_column(String(32), unique=True)
    # For clients: the shop and link they came through most recently.
    current_shop_id: Mapped[int | None] = mapped_column(ForeignKey("shops.id"))
    current_campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    name: Mapped[str | None] = mapped_column(String(128))
    category: Mapped[str | None] = mapped_column(String(64))
    address: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    offer: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(String(32))
    fee_agreed: Mapped[bool] = mapped_column(Boolean, default=False)
    # draft -> active (after profile, a service, a slot and fee agreement) ; paused by admin
    status: Mapped[str] = mapped_column(String(16), default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Service(Base):
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    price_uzs: Mapped[int] = mapped_column(Integer)
    duration_min: Mapped[int] = mapped_column(Integer, default=60)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Slot(Base):
    __tablename__ = "slots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"), index=True)
    service_id: Mapped[int | None] = mapped_column(ForeignKey("services.id"))
    start_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    status: Mapped[str] = mapped_column(String(16), default="free")  # free | held | booked | removed


class Media(Base):
    __tablename__ = "media"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    shop_id: Mapped[int | None] = mapped_column(ForeignKey("shops.id"))
    file_id: Mapped[str] = mapped_column(String(256))
    kind: Mapped[str] = mapped_column(String(16))  # photo | video | document
    purpose: Mapped[str] = mapped_column(String(16), default="shop")  # shop | payment
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Campaign(Base):
    """One tracking link (t.me/<bot>?start=<code>) per reel or ad."""

    __tablename__ = "campaigns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"), index=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default="organic")  # organic | ad | manual
    note: Mapped[str | None] = mapped_column(Text)
    ad_spend_uzs: Mapped[int] = mapped_column(Integer, default=0)
    # Paid ads only (kind == "ad")
    reel_id: Mapped[int | None] = mapped_column(ForeignKey("reels.id"))
    ad_status: Mapped[str | None] = mapped_column(String(16))  # active | paused | done | failed
    ad_cap_cents: Mapped[int] = mapped_column(Integer, default=0)
    ad_spend_cents: Mapped[int] = mapped_column(Integer, default=0)
    meta_campaign_id: Mapped[str | None] = mapped_column(String(64))
    meta_adset_id: Mapped[str | None] = mapped_column(String(64))
    meta_ad_id: Mapped[str | None] = mapped_column(String(64))
    ad_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Visit(Base):
    """A click on a campaign link (a /start with a code)."""

    __tablename__ = "visits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    tg_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Booking(Base):
    __tablename__ = "bookings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"), index=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id"))
    service_id: Mapped[int | None] = mapped_column(ForeignKey("services.id"))
    client_tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"))
    client_name: Mapped[str] = mapped_column(String(128))
    client_phone: Mapped[str | None] = mapped_column(String(32))
    price_uzs: Mapped[int] = mapped_column(Integer, default=0)
    # pending_owner -> confirmed -> visited | no_show ; or declined | cancelled | expired
    status: Mapped[str] = mapped_column(String(16), default="pending_owner")
    start_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    owner_nudged: Mapped[bool] = mapped_column(Boolean, default=False)
    reminded_day: Mapped[bool] = mapped_column(Boolean, default=False)
    reminded_hours: Mapped[bool] = mapped_column(Boolean, default=False)
    visit_asks: Mapped[int] = mapped_column(Integer, default=0)
    visit_asked_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Fee(Base):
    __tablename__ = "fees"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), unique=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"), index=True)
    amount_uzs: Mapped[int] = mapped_column(Integer)
    # unpaid -> screenshot (owner sent proof) -> paid (team saw money arrive)
    status: Mapped[str] = mapped_column(String(16), default="unpaid")
    screenshot_media_id: Mapped[int | None] = mapped_column(ForeignKey("media.id"))
    reminded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)


class Reel(Base):
    """A reel made for a shop and (if Instagram is configured) posted on Persona AI's account."""

    __tablename__ = "reels"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id"), index=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"))
    # queued -> rendered -> published | manual (sent to the team to post by hand) | failed | removed
    status: Mapped[str] = mapped_column(String(16), default="queued")
    video_path: Mapped[str | None] = mapped_column(Text)
    caption: Mapped[str | None] = mapped_column(Text)
    ig_media_id: Mapped[str | None] = mapped_column(String(64))
    permalink: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    ad_suggested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)


class Message(Base):
    """Plain-text chat history that the agent sees (user and assistant turns)."""

    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, index=True)
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


engine = create_async_engine(settings.database_url)
Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


def configure(url: str) -> None:
    """Point the app at another database (used by tests)."""
    global engine
    engine = create_async_engine(url)
    Session.configure(bind=engine)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
