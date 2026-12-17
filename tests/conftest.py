import os

os.environ["ADMIN_TG_IDS"] = "999"
os.environ["FEE_CARD"] = "8600 0000 0000 0000"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

import pytest_asyncio  # noqa: E402

from persona import db  # noqa: E402


@pytest_asyncio.fixture
async def session(tmp_path):
    db.configure(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    await db.init_db()
    async with db.Session() as s:
        yield s
