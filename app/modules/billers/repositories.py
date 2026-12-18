"""SQL repositories for biller callbacks and retry attempts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Table,
    and_,
    func,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.modules.billers.callbacks import CallbackContext
from app.modules.billers.commands.requery_payment import DueRetry
from app.modules.billers.types import BillerResult

_METADATA = MetaData()

_PAYMENT = Table(
    "payment",
    _METADATA,
    Column("id", Integer, primary_key=True),
    Column("reference", String(64), nullable=False),
    Column("amount", Numeric(19, 2), nullable=False),
    Column("state", String(30), nullable=False),
)

_BILLER_REQUEST = Table(
    "biller_request",
    _METADATA,
    Column("id", Integer, primary_key=True),
    Column("payment_id", Integer, nullable=False),
    Column("reference", String(64), nullable=False),
    Column("sent_at", DateTime(timezone=True), nullable=False),
    Column("result", String(30), nullable=True),
    Column("error_code", String(30), nullable=True),
)

_BILLER_CALLBACK = Table(
    "biller_callback",
    _METADATA,
    Column("id", Integer, primary_key=True),
    Column("biller_request_id", Integer, nullable=False),
    Column("result", String(30), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("is_duplicate", Boolean, nullable=False),
)

_RETRY_ATTEMPT = Table(
    "retry_attempt",
    _METADATA,
    Column("id", Integer, primary_key=True),
    Column("biller_request_id", Integer, nullable=False),
    Column("attempt_number", SmallInteger, nullable=False),
    Column("scheduled_at", DateTime(timezone=True), nullable=False),
    Column("result", String(30), nullable=True),
)

_TERMINAL_STATES = frozenset({"COMPLETED", "FAILED", "REJECTED", "REFUNDED"})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _insert_ignore_retry(
    conn: Connection,
    *,
    biller_request_id: int,
    attempt_number: int,
    scheduled_at: datetime,
) -> None:
    values = {
        "biller_request_id": biller_request_id,
        "attempt_number": attempt_number,
        "scheduled_at": scheduled_at,
        "result": None,
    }
    dialect = conn.dialect.name
    if dialect == "postgresql":
        stmt = (
            pg_insert(_RETRY_ATTEMPT)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["biller_request_id", "attempt_number"],
            )
        )
        conn.execute(stmt)
        return
    if dialect == "sqlite":
        stmt = (
            sqlite_insert(_RETRY_ATTEMPT)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["biller_request_id", "attempt_number"],
            )
        )
        conn.execute(stmt)
        return

    existing = conn.execute(
        select(_RETRY_ATTEMPT.c.id).where(
            and_(
                _RETRY_ATTEMPT.c.biller_request_id == biller_request_id,
                _RETRY_ATTEMPT.c.attempt_number == attempt_number,
            )
        )
    ).first()
    if existing is None:
        conn.execute(_RETRY_ATTEMPT.insert().values(**values))


class SqlCallbackRepository:
    """SQLAlchemy-backed CallbackRepository for biller_callback."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_topupnet_request(self, payment_reference: str) -> CallbackContext | None:
        stmt = (
            select(
                _BILLER_REQUEST.c.id,
                _PAYMENT.c.amount,
                _PAYMENT.c.state,
            )
            .select_from(
                _BILLER_REQUEST.join(_PAYMENT, _PAYMENT.c.id == _BILLER_REQUEST.c.payment_id)
            )
            .where(_BILLER_REQUEST.c.reference == payment_reference)
        )
        row = self._session.execute(stmt).first()
        if row is None:
            return None
        amount = row.amount if isinstance(row.amount, Decimal) else Decimal(str(row.amount))
        return CallbackContext(
            biller_request_id=int(row.id),
            amount=amount,
            payment_is_final=str(row.state) in _TERMINAL_STATES,
        )

    def has_first_callback(self, biller_request_id: int) -> bool:
        stmt = (
            select(func.count())
            .select_from(_BILLER_CALLBACK)
            .where(
                and_(
                    _BILLER_CALLBACK.c.biller_request_id == biller_request_id,
                    _BILLER_CALLBACK.c.is_duplicate.is_(False),
                )
            )
        )
        count = self._session.execute(stmt).scalar_one()
        return int(count) > 0

    def save_callback(
        self,
        biller_request_id: int,
        result: BillerResult,
        raw_payload: dict[str, Any],
        is_duplicate: bool,
    ) -> None:
        _ = json.dumps(raw_payload, default=str)  # validates serializability; no raw column in 0002
        self._session.execute(
            _BILLER_CALLBACK.insert().values(
                biller_request_id=biller_request_id,
                result=result.value,
                received_at=_utc_now(),
                is_duplicate=is_duplicate,
            )
        )
        self._session.commit()


class SqlRetryAttemptRepository:
    """SQLAlchemy-backed RetryAttemptRepository for retry_attempt."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _get_biller_request_id(self, payment_reference: str) -> int | None:
        row = self._session.execute(
            select(_BILLER_REQUEST.c.id).where(_BILLER_REQUEST.c.reference == payment_reference)
        ).first()
        return int(row.id) if row is not None else None

    def create_attempts(self, payment_reference: str, scheduled_times: list[datetime]) -> None:
        request_id = self._get_biller_request_id(payment_reference)
        if request_id is None:
            return
        conn = self._session.connection()
        for idx, scheduled_at in enumerate(scheduled_times[:3], start=1):
            _insert_ignore_retry(
                conn,
                biller_request_id=request_id,
                attempt_number=idx,
                scheduled_at=scheduled_at,
            )
        self._session.commit()

    def find_due(self, now: datetime) -> list[DueRetry]:
        stmt = (
            select(
                _RETRY_ATTEMPT.c.id,
                _RETRY_ATTEMPT.c.attempt_number,
                _BILLER_REQUEST.c.reference,
                _PAYMENT.c.state,
            )
            .select_from(
                _RETRY_ATTEMPT.join(
                    _BILLER_REQUEST, _BILLER_REQUEST.c.id == _RETRY_ATTEMPT.c.biller_request_id
                ).join(_PAYMENT, _PAYMENT.c.id == _BILLER_REQUEST.c.payment_id)
            )
            .where(
                and_(
                    _RETRY_ATTEMPT.c.result.is_(None),
                    _RETRY_ATTEMPT.c.scheduled_at <= now,
                    _PAYMENT.c.state.notin_(_TERMINAL_STATES),
                )
            )
            .order_by(_RETRY_ATTEMPT.c.scheduled_at.asc(), _RETRY_ATTEMPT.c.id.asc())
        )
        rows = self._session.execute(stmt).all()
        return [
            DueRetry(
                retry_attempt_id=int(row.id),
                payment_reference=str(row.reference),
                biller_code="TOPUPNET",  # replace if biller_code is joined from catalog/biller
                attempt_number=int(row.attempt_number),
            )
            for row in rows
        ]

    def record_result(self, retry_attempt_id: int, result: BillerResult) -> None:
        self._session.execute(
            update(_RETRY_ATTEMPT)
            .where(_RETRY_ATTEMPT.c.id == retry_attempt_id)
            .values(result=result.value)
        )
        self._session.commit()
