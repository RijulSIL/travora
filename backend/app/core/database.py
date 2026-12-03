from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


class Base(DeclarativeBase):
    pass


# Every connection runs on IST (session time_zone), so what the database stamps itself — the
# server_default=func.now() columns, NOW() in queries — is IST like now_ist() in Python, even when
# the MySQL server runs on UTC (the Docker image's default). DATETIME values aren't converted, so
# rows already stored read back exactly as before.
SESSION_TIME_ZONE = "+05:30"
engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    connect_args={"init_command": f"SET time_zone = '{SESSION_TIME_ZONE}'"},
)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
