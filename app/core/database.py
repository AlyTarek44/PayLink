"""SQLAlchemy 2.0 database engine, declarative base, and session dependency."""

from collections.abc import Generator
from datetime import datetime, timezone

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import load_app_settings


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base for all PayLink modules."""


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy engine for PostgreSQL or SQLite."""
    url = database_url or load_app_settings().database_url
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
        if url.endswith(":memory:") or ":memory:" in url:
            return create_engine(
                url,
                connect_args=connect_args,
                poolclass=StaticPool,
                future=True,
            )
        return create_engine(url, connect_args=connect_args, future=True)
    return create_engine(url, pool_pre_ping=True, future=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


_default_engine: Engine | None = None
_default_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Return the process-wide default SQLAlchemy engine."""
    global _default_engine
    if _default_engine is None:
        _default_engine = create_db_engine()
    return _default_engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the process-wide default session factory."""
    global _default_session_factory
    if _default_session_factory is None:
        _default_session_factory = create_session_factory(get_engine())
    return _default_session_factory


def reset_database_state(engine: Engine | None = None) -> None:
    """Replace the default engine and session factory (used in tests and startup)."""
    global _default_engine, _default_session_factory
    _default_engine = engine
    _default_session_factory = create_session_factory(engine) if engine is not None else None


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a request-scoped database session."""
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
