"""The container start-up step: migrations plus seed data, safe to run repeatedly."""

from decimal import Decimal

from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import Session

from app.modules.accounts.models import LimitPolicy, VelocityPolicy
from app.modules.fees.models import CommissionRule, FeeRule
from scripts.bootstrap import main


def test_bootstrap_builds_schema_and_seeds_configuration(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'boot.db'}"

    main(url)

    engine = create_engine(url)
    assert len(set(inspect(engine).get_table_names()) - {"alembic_version"}) == 31
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(LimitPolicy)) == 2
        assert session.scalar(select(func.count()).select_from(VelocityPolicy)) == 1
        assert session.scalar(select(func.count()).select_from(FeeRule)) == 4
        assert session.scalar(select(CommissionRule.rate)) == Decimal("0.4000")
    engine.dispose()


def test_bootstrap_can_run_twice_without_duplicating_data(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'twice.db'}"

    main(url)
    main(url)

    engine = create_engine(url)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(CommissionRule)) == 1
        assert session.scalar(select(func.count()).select_from(FeeRule)) == 4
    engine.dispose()
