"""Settings read from environment variables (or a .env file)."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _ids(value: str) -> set[int]:
    return {int(x) for x in value.replace(" ", "").split(",") if x}


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-5.4-mini"))
    transcribe_model: str = field(
        default_factory=lambda: os.getenv("OPENAI_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
    )
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite+aiosqlite:///persona.db")
    )
    admin_ids: set[int] = field(default_factory=lambda: _ids(os.getenv("ADMIN_TG_IDS", "")))
    timezone: str = field(default_factory=lambda: os.getenv("TIMEZONE", "Asia/Tashkent"))
    # Fee: percent of the service price, with a floor (guesses from the MVP plan).
    fee_percent: int = field(default_factory=lambda: int(os.getenv("FEE_PERCENT", "25")))
    fee_min_uzs: int = field(default_factory=lambda: int(os.getenv("FEE_MIN_UZS", "30000")))
    fee_card: str = field(default_factory=lambda: os.getenv("FEE_CARD", ""))
    fee_card_holder: str = field(default_factory=lambda: os.getenv("FEE_CARD_HOLDER", ""))
    owner_start_code: str = field(default_factory=lambda: os.getenv("OWNER_START_CODE", "owner"))
    # Reels
    media_dir: str = field(default_factory=lambda: os.getenv("MEDIA_DIR", "data/media"))
    reel_font: str = field(
        default_factory=lambda: os.getenv("REEL_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    )
    reel_music_dir: str = field(default_factory=lambda: os.getenv("REEL_MUSIC_DIR", ""))
    auto_first_reel: bool = field(default_factory=lambda: os.getenv("AUTO_FIRST_REEL", "1") == "1")
    # S3-compatible storage (S3, Cloudflare R2) so Meta can fetch the video by URL
    s3_bucket: str = field(default_factory=lambda: os.getenv("S3_BUCKET", ""))
    s3_endpoint_url: str = field(default_factory=lambda: os.getenv("S3_ENDPOINT_URL", ""))
    s3_access_key: str = field(default_factory=lambda: os.getenv("S3_ACCESS_KEY", ""))
    s3_secret_key: str = field(default_factory=lambda: os.getenv("S3_SECRET_KEY", ""))
    s3_region: str = field(default_factory=lambda: os.getenv("S3_REGION", "auto"))
    # Instagram (Persona AI's own Business account)
    ig_user_id: str = field(default_factory=lambda: os.getenv("IG_USER_ID", ""))
    ig_access_token: str = field(default_factory=lambda: os.getenv("IG_ACCESS_TOKEN", ""))
    ig_graph_base: str = field(default_factory=lambda: os.getenv("IG_GRAPH_BASE", "https://graph.instagram.com"))
    # Instagram Direct webhook (served on WEBHOOK_PORT at /ig/webhook)
    ig_verify_token: str = field(default_factory=lambda: os.getenv("IG_VERIFY_TOKEN", ""))
    meta_app_secret: str = field(default_factory=lambda: os.getenv("META_APP_SECRET", ""))
    webhook_port: int = field(default_factory=lambda: int(os.getenv("WEBHOOK_PORT", "8080")))
    # Paid ads (Meta Marketing API). Empty token = the bot only suggests ads to the team.
    meta_access_token: str = field(default_factory=lambda: os.getenv("META_ACCESS_TOKEN", ""))
    meta_ad_account_id: str = field(default_factory=lambda: os.getenv("META_AD_ACCOUNT_ID", ""))  # act_123...
    meta_page_id: str = field(default_factory=lambda: os.getenv("META_PAGE_ID", ""))
    meta_ig_actor_id: str = field(default_factory=lambda: os.getenv("META_IG_ACTOR_ID", ""))
    meta_graph_base: str = field(
        default_factory=lambda: os.getenv("META_GRAPH_BASE", "https://graph.facebook.com/v26.0")
    )
    ad_cap_cents: int = field(default_factory=lambda: int(os.getenv("AD_CAP_CENTS", "2000")))  # $20 per campaign
    ad_total_budget_cents: int = field(default_factory=lambda: int(os.getenv("AD_TOTAL_BUDGET_CENTS", "20000")))
    ad_after_days: int = field(default_factory=lambda: int(os.getenv("AD_AFTER_DAYS", "3")))
    ad_days: int = field(default_factory=lambda: int(os.getenv("AD_DAYS", "5")))
    ad_max_cost_per_booking_cents: int = field(
        default_factory=lambda: int(os.getenv("AD_MAX_COST_PER_BOOKING_CENTS", "400"))
    )
    usd_uzs: int = field(default_factory=lambda: int(os.getenv("USD_UZS", "12500")))
    history_limit: int = field(default_factory=lambda: int(os.getenv("HISTORY_LIMIT", "30")))


    @property
    def instagram_ready(self) -> bool:
        return bool(self.ig_user_id and self.ig_access_token and self.s3_bucket)


    @property
    def ads_ready(self) -> bool:
        return bool(self.meta_access_token and self.meta_ad_account_id and self.meta_page_id)


settings = Settings()
