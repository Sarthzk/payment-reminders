from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app import config

engine = create_async_engine(config.DATABASE_URL, pool_size=10, max_overflow=20)


async def init_schema() -> None:
    # shortcut: plain SQL file instead of Alembic; adopt migrations before the first schema change in prod
    statements = [s.strip() for s in Path(__file__).parent.parent.joinpath("schema.sql").read_text().split(";") if s.strip()]
    async with engine.begin() as conn:
        for s in statements:
            await conn.execute(text(s))


async def get_conn():
    # Autocommit: every API write is a single statement, so each is atomic on its own.
    async with engine.connect() as conn:
        yield await conn.execution_options(isolation_level="AUTOCOMMIT")
