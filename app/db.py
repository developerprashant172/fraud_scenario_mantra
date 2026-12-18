import os
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

load_dotenv()

logger = logging.getLogger(__name__)

_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _normalize_async_database_url(raw_url: str) -> Tuple[str, dict]:
    """
    Normalizes postgres:// or postgresql:// URLs to postgresql+asyncpg://
    and translates libpq-style sslmode query params into asyncpg connect_args.
    """
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]

    parsed = urlparse(url)
    query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
    connect_args: dict = {}

    sslmode = query_items.pop("sslmode", None)
    if sslmode:
        sslmode_lower = sslmode.lower()
        if sslmode_lower in {"require", "verify-ca", "verify-full"}:
            connect_args["ssl"] = "require"
        elif sslmode_lower == "disable":
            connect_args["ssl"] = False
    elif os.getenv("DB_SSL_REQUIRE", "false").lower() in {"1", "true", "yes"}:
        connect_args["ssl"] = "require"

    # Drop channel_binding if copied from cloud DSNs (asyncpg does not accept it as kwarg)
    query_items.pop("channel_binding", None)

    cleaned_url = urlunparse(parsed._replace(query=urlencode(query_items)))
    return cleaned_url, connect_args


def get_raw_database_url() -> Optional[str]:
    val = os.getenv("DATABASE_URL")
    return val.strip() if val and val.strip() else None


def is_db_configured() -> bool:
    return get_raw_database_url() is not None


def is_db_ready() -> bool:
    return _engine is not None and _session_factory is not None


def init_db() -> bool:
    """
    Initializes the global async SQLAlchemy engine and session factory.
    Returns True if initialized successfully, False if unconfigured or driver missing.
    """
    global _engine, _session_factory

    raw_url = get_raw_database_url()
    if not raw_url:
        logger.warning("DATABASE_URL not set; PostgreSQL features are disabled.")
        return False

    try:
        db_url, connect_args = _normalize_async_database_url(raw_url)
        pool_size = int(os.getenv("DB_POOL_SIZE", "5"))
        max_overflow = int(os.getenv("DB_MAX_OVERFLOW", "10"))
        pool_recycle = int(os.getenv("DB_POOL_RECYCLE", "1800"))
        echo = os.getenv("DB_ECHO", "false").lower() in {"1", "true", "yes"}

        _engine = create_async_engine(
            db_url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            pool_recycle=pool_recycle,
            echo=echo,
            connect_args=connect_args,
        )
        _session_factory = async_sessionmaker(
            bind=_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        logger.info("PostgreSQL async engine initialized.")
        return True
    except ModuleNotFoundError as e:
        logger.error(
            f"Missing database driver ({e}). Install asyncpg: pip install asyncpg"
        )
        _engine = None
        _session_factory = None
        return False
    except Exception as e:
        logger.error(f"Failed to initialize PostgreSQL engine: {e}")
        _engine = None
        _session_factory = None
        return False


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        logger.info("PostgreSQL async engine disposed.")
    _engine = None
    _session_factory = None


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    if _session_factory is None:
        raise RuntimeError("PostgreSQL session factory is not initialized.")
    async with _session_factory() as session:
        yield session


async def check_db_health() -> bool:
    if _engine is None:
        return False
    try:
        async with _engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception as e:
        logger.warning(f"PostgreSQL health check failed: {e}")
        return False
