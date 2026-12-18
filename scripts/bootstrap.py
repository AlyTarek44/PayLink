"""Prepare the database before the API starts: apply migrations, then seed configuration.

Run with ``python -m scripts.bootstrap`` from the project root. Both steps are idempotent,
so restarting a container is always safe.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config

from app.core.database import create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.catalog.seed import seed_catalog

ROOT = Path(__file__).resolve().parent.parent


def migrate(database_url: str | None = None) -> None:
    """Upgrade the schema to the latest revision."""
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    if database_url:
        config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(config, "head")


def seed(database_url: str | None = None) -> None:
    """Insert default limits, fee rules, commission rate, staff accounts and the biller catalog."""
    engine = create_db_engine(database_url)
    session = create_session_factory(engine)()
    try:
        seed_money_config(session)
        seed_catalog(session)
        session.commit()
    finally:
        session.close()
        engine.dispose()


def main(database_url: str | None = None) -> None:
    """Migrate and seed the configured database."""
    migrate(database_url)
    seed(database_url)


if __name__ == "__main__":
    main()
