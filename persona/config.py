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
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-5-mini"))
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
    history_limit: int = field(default_factory=lambda: int(os.getenv("HISTORY_LIMIT", "30")))


settings = Settings()
