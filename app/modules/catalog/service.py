"""CatalogService: admin management and lookup of billers and services (FR-6, FR-7).

Implements ``CatalogPort`` for Payments (``get_service``) and ``ServiceLookupPort`` for Fees
(``get_descriptor``). It never commits: the caller (API layer) owns the transaction.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.modules.catalog.models import ACTIVE, DISABLED, Biller, BillerServiceRow, InputField
from app.modules.fees.service import ServiceDescriptor


@dataclass(frozen=True, slots=True)
class BillerService:
    """What Payments needs to know about a service. A superset of payments.types.BillerService."""

    service_id: int
    service_code: str
    biller_id: int
    biller_code: str
    name: str
    category: str
    min_amount: Decimal
    max_amount: Decimal


@dataclass(frozen=True, slots=True)
class InputFieldView:
    name: str
    field_type: str
    required: bool


@dataclass(frozen=True, slots=True)
class ServiceView:
    id: int
    name: str
    category: str
    min_amount: Decimal
    max_amount: Decimal
    input_fields: tuple[InputFieldView, ...]


@dataclass(frozen=True, slots=True)
class BillerView:
    id: int
    code: str
    name: str
    services: tuple[ServiceView, ...]


def _money(value: object, field: str) -> Decimal:
    """Parse an amount given as str/Decimal/int. Floats are rejected on purpose."""
    if isinstance(value, float) or isinstance(value, bool):
        raise ValidationError(f"{field} must be a decimal string, not a float")
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as error:
        raise ValidationError(f"{field} is not a valid amount") from error


class CatalogService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # ---- admin ------------------------------------------------------------------------
    def add_biller(self, *, code: str, name: str, services: list[dict[str, Any]]) -> Biller:
        code = code.strip().upper()
        if not code or not name.strip():
            raise ValidationError("Biller code and name are required")
        biller = Biller(code=code, name=name.strip(), status=ACTIVE)
        for spec in services:
            biller.services.append(self._build_service(spec))
        self._session.add(biller)
        try:
            self._session.flush()
        except IntegrityError as error:
            self._session.rollback()
            raise ConflictError(
                f"Biller {code!r} already exists or a service name repeats"
            ) from error
        return biller

    def update_biller(self, biller_id: int, *, name: str | None = None) -> Biller:
        biller = self._biller(biller_id)
        if name is not None:
            biller.name = name.strip()
        self._session.flush()
        return biller

    def update_service(
        self,
        service_id: int,
        *,
        name: str | None = None,
        min_amount: object | None = None,
        max_amount: object | None = None,
    ) -> BillerServiceRow:
        service = self._service(service_id)
        if name is not None:
            service.name = name.strip()
        low = _money(min_amount, "min_amount") if min_amount is not None else service.min_amount
        high = _money(max_amount, "max_amount") if max_amount is not None else service.max_amount
        self._check_limits(low, high)
        service.min_amount, service.max_amount = low, high
        self._session.flush()
        return service

    def disable_biller(self, biller_id: int) -> Biller:
        biller = self._biller(biller_id)
        biller.status = DISABLED
        self._session.flush()
        return biller

    def disable_service(self, service_id: int) -> BillerServiceRow:
        service = self._service(service_id)
        service.status = DISABLED
        self._session.flush()
        return service

    # ---- customer browsing ------------------------------------------------------------
    def list_active_billers(self) -> list[BillerView]:
        """Active billers with only their active services, as read-only views."""
        billers = self._session.scalars(
            select(Biller)
            .where(Biller.status == ACTIVE)
            .options(selectinload(Biller.services).selectinload(BillerServiceRow.input_fields))
            .order_by(Biller.name)
        ).all()
        views = []
        for biller in billers:
            services = tuple(self._service_view(s) for s in biller.services if s.status == ACTIVE)
            if services:
                views.append(BillerView(biller.id, biller.code, biller.name, services))
        return views

    # ---- ports ------------------------------------------------------------------------
    def get_service(self, service_code: str) -> BillerService:
        """CatalogPort: ``CODE`` (the biller's only/first active service) or ``CODE/Service``."""
        code, _, service_name = service_code.strip().partition("/")
        biller = self._session.scalar(select(Biller).where(Biller.code == code.upper()))
        if biller is None or biller.status != ACTIVE:
            raise NotFoundError(f"Unknown service code {service_code!r}", code="SERVICE_NOT_FOUND")
        for service in biller.services:
            if service.status == ACTIVE and (not service_name or service.name == service_name):
                return self._to_dto(biller, service)
        raise NotFoundError(f"Unknown service code {service_code!r}", code="SERVICE_NOT_FOUND")

    def get_descriptor(self, service_id: int) -> ServiceDescriptor:
        """ServiceLookupPort for Fees."""
        service = self._service(service_id)
        return ServiceDescriptor(
            service_id=service.id, biller_id=service.biller_id, category=service.category
        )

    # ---- helpers ----------------------------------------------------------------------
    def _build_service(self, spec: dict[str, Any]) -> BillerServiceRow:
        low = _money(spec["min_amount"], "min_amount")
        high = _money(spec["max_amount"], "max_amount")
        self._check_limits(low, high)
        service = BillerServiceRow(
            name=str(spec["name"]).strip(),
            category=str(spec["category"]).strip().upper(),
            min_amount=low,
            max_amount=high,
            status=ACTIVE,
        )
        for field in spec.get("input_fields", []):
            service.input_fields.append(
                InputField(
                    name=field["name"],
                    field_type=field["field_type"],
                    required=field.get("required", True),
                )
            )
        return service

    @staticmethod
    def _service_view(service: BillerServiceRow) -> ServiceView:
        fields = tuple(
            InputFieldView(f.name, f.field_type, f.required) for f in service.input_fields
        )
        return ServiceView(
            service.id,
            service.name,
            service.category,
            service.min_amount,
            service.max_amount,
            fields,
        )

    @staticmethod
    def _check_limits(low: Decimal, high: Decimal) -> None:
        if low <= 0 or high < low:
            raise ValidationError("Amounts must satisfy 0 < min_amount <= max_amount")

    @staticmethod
    def _to_dto(biller: Biller, service: BillerServiceRow) -> BillerService:
        return BillerService(
            service_id=service.id,
            service_code=biller.code,
            biller_id=biller.id,
            biller_code=biller.code,
            name=service.name,
            category=service.category,
            min_amount=service.min_amount,
            max_amount=service.max_amount,
        )

    def _biller(self, biller_id: int) -> Biller:
        biller = self._session.get(Biller, biller_id)
        if biller is None:
            raise NotFoundError(f"Biller {biller_id} not found", code="BILLER_NOT_FOUND")
        return biller

    def _service(self, service_id: int) -> BillerServiceRow:
        service = self._session.get(BillerServiceRow, service_id)
        if service is None:
            raise NotFoundError(f"Service {service_id} not found", code="SERVICE_NOT_FOUND")
        return service
