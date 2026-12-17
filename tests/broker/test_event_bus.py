"""Redis Streams event bus and the Notifications / Reconciliation workers (TDD red step)."""

from decimal import Decimal
from pathlib import Path

import fakeredis
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app.broker.bus import STREAM, RedisEventBus
from app.broker.workers import NotificationsWorker, ReconciliationWorker
from app.core.database import create_db_engine, create_session_factory
from app.modules.accounts.accounts_service import AccountsService
from app.modules.catalog.service import CatalogService
from app.modules.notifications.models import Notification
from app.modules.notifications.providers import DeliveryError

ROOT = Path(__file__).resolve().parents[2]


class FakeProvider:
    def __init__(self):
        self.sent, self.calls, self.down = [], 0, False

    def send(self, recipient, message):
        self.calls += 1
        if self.down:
            raise DeliveryError("down")
        self.sent.append((recipient, message))


@pytest.fixture()
def redis():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield client
    client.flushall()


@pytest.fixture()
def bus(redis):
    return RedisEventBus(redis)


@pytest.fixture()
def factory(tmp_path):
    """A fully migrated database, so every table (including payment) exists."""
    url = f"sqlite+pysqlite:///{tmp_path / 'broker.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    engine = create_db_engine(url)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture()
def customer_id(factory):
    with factory() as session:
        customer = AccountsService(session).register_customer(name="Sara", phone="01012345678")
        session.commit()
        return customer.id


def _event(customer_id, event_id="evt-1"):
    return {
        "event_id": event_id,
        "payment_reference": "PAY-2026-000001",
        "customer_id": customer_id,
        "state": "COMPLETED",
        "amount": Decimal("350.00"),
        "fee": Decimal("2.50"),
        "total": Decimal("352.50"),
        "failure_reason": None,
    }


def test_published_event_reaches_a_consumer_with_its_payload(bus):
    bus.publish("PAYMENT_COMPLETED", {"event_id": "e1", "total": Decimal("352.50")})
    seen = []

    bus.consume("g", "c1", lambda name, payload: seen.append((name, payload)))

    assert seen == [("PAYMENT_COMPLETED", {"event_id": "e1", "total": "352.50"})]


def test_message_is_acknowledged_only_after_the_handler_succeeds(bus, redis):
    bus.publish("PAYMENT_COMPLETED", {"event_id": "e1"})

    def broken(name, payload):
        raise RuntimeError("worker crashed")

    bus.consume("g", "c1", broken)
    assert redis.xpending(STREAM, "g")["pending"] == 1

    seen = []
    bus.claim_stale("g", "c2", lambda n, p: seen.append(n), min_idle_ms=0)

    assert seen == ["PAYMENT_COMPLETED"]
    assert redis.xpending(STREAM, "g")["pending"] == 0


def test_two_consumers_in_one_group_share_the_work(bus):
    for i in range(4):
        bus.publish("PAYMENT_COMPLETED", {"event_id": f"e{i}"})
    a, b = [], []

    bus.consume("g", "c1", lambda n, p: a.append(p["event_id"]), count=2)
    bus.consume("g", "c2", lambda n, p: b.append(p["event_id"]), count=2)

    assert sorted(a + b) == ["e0", "e1", "e2", "e3"]
    assert not set(a) & set(b)


def test_different_groups_each_get_every_event(bus):
    bus.publish("PAYMENT_COMPLETED", {"event_id": "e1"})
    notifications, reconciliation = [], []

    bus.consume("notifications", "c", lambda n, p: notifications.append(n))
    bus.consume("reconciliation", "c", lambda n, p: reconciliation.append(n))

    assert notifications == reconciliation == ["PAYMENT_COMPLETED"]


def test_notifications_worker_delivers_events_from_the_broker(bus, factory, customer_id):
    sms, push = FakeProvider(), FakeProvider()
    worker = NotificationsWorker(bus, factory, providers={"SMS": sms, "PUSH": push})

    bus.publish("PAYMENT_COMPLETED", _event(customer_id))
    worker.run_once()

    assert len(sms.sent) == 1 and len(push.sent) == 1
    assert "352.50" in sms.sent[0][1]


def test_redelivered_event_is_not_sent_twice(bus, factory, customer_id):
    sms, push = FakeProvider(), FakeProvider()
    worker = NotificationsWorker(bus, factory, providers={"SMS": sms, "PUSH": push})

    bus.publish("PAYMENT_COMPLETED", _event(customer_id))
    bus.publish("PAYMENT_COMPLETED", _event(customer_id))  # same event_id
    worker.run_once()

    assert len(sms.sent) == 1


def test_sms_outage_through_the_broker_is_retried_then_undelivered(bus, factory, customer_id):
    sms, push = FakeProvider(), FakeProvider()
    sms.down = True
    worker = NotificationsWorker(bus, factory, providers={"SMS": sms, "PUSH": push})

    bus.publish("PAYMENT_COMPLETED", _event(customer_id))
    worker.run_once()
    for _ in range(3):
        worker.retry_round()

    with factory() as session:
        row = session.scalars(select(Notification).where(Notification.channel == "SMS")).one()
    assert (row.status, row.retry_count) == ("UNDELIVERED", 3)
    assert len(push.sent) == 1


def test_reconciliation_worker_processes_settlement_events(bus, factory):
    with factory() as session:
        CatalogService(session).add_biller(
            code="ELECTROCO",
            name="E",
            services=[
                {"name": "B", "category": "ELECTRICITY", "min_amount": "1", "max_amount": "9"}
            ],
        )
        session.commit()
    worker = ReconciliationWorker(bus, factory)
    csv_text = "payment_reference,amount\nPAY-2026-999999,99.00\n"

    bus.publish(
        "SETTLEMENT_FILE_RECEIVED",
        {"biller_code": "ELECTROCO", "business_date": "2026-12-10", "csv": csv_text},
    )
    handled = worker.run_once()

    assert handled == 1
    from app.modules.reconciliation.models import ReconciliationDifference

    with factory() as session:
        difference = session.scalars(select(ReconciliationDifference)).one()
    assert difference.difference_type == "NOT_FOUND_IN_PAYLINK"


def test_workers_ignore_events_that_are_not_theirs(bus, factory, customer_id):
    worker = ReconciliationWorker(bus, factory)

    bus.publish("PAYMENT_COMPLETED", _event(customer_id))

    assert worker.run_once() == 0


def test_factory_returns_in_process_publisher_by_default_and_redis_bus_on_request(
    monkeypatch, factory
):
    from app.broker.factory import build_event_publisher
    from app.modules.notifications.publisher import NotificationPublisher

    with factory() as session:
        monkeypatch.delenv("EVENT_BUS", raising=False)
        assert isinstance(build_event_publisher(session), NotificationPublisher)
        monkeypatch.setenv("EVENT_BUS", "redis")
        assert isinstance(build_event_publisher(session), RedisEventBus)
