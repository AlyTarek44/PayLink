# Pattern note: Observer (Payment events to Notifications)

- **Module:** notifications (`app/modules/notifications/publisher.py`, `app/modules/notifications/service.py`, `app/modules/notifications/providers.py`)
- **Owner:** Person D (Mohamed)
- **Tests:** `tests/notifications/test_notifications.py` (9 tests), `tests/test_payment_notifications_integration.py` (2 tests, real `PaymentService` wiring), `tests/broker/test_event_bus.py` (10 tests, the same events through Redis Streams)

## 1. Problem

When a payment changes state the customer must be told (SMS and push), and later other parts
may also want the event (reconciliation, an audit feed). Payment Processing must not know who
listens, and a broken listener must never undo a payment. The worst case is hard case 5: the
SMS provider is down when the payment completes. The payment must still complete, and the SMS
is retried 3 times and then marked `UNDELIVERED`.

## 2. Code before

This pattern was built with TDD (the failing-test commit `test(notifications): ...` comes
before the `feat(notifications): ...` commit in the git history), so there is no earlier
working version of it. This is the alternative that the pattern replaces, shown only to
explain the choice: Payment Processing calling the SMS provider itself.

```python
# NOT in the repository: the design we did not choose
class PaymentService:
    def _finish(self, payment):
        self._repository.save(payment)
        try:
            self._sms_provider.send(payment.phone, f"Payment {payment.reference} done")
            self._push_provider.send(payment.customer_id, "Payment done")
        except Exception:
            pass  # silently lost: no retry, no record that the SMS failed
```

Problems: Payments knows about SMS, push and phone numbers; adding email or a second
listener means editing the payment code; a provider failure is either swallowed (message
lost) or raised (payment looks failed after the money moved); and there is no place to retry.

## 3. AI refactor prompt and answer

- Tool: Claude Sonnet 5.5
- Prompt (reconstructed from the task given to the AI; the log row is in `docs/prompt-log.md`):

  > Write failing pytest tests first for Notifications: Observer publisher, SMS and push on
  > completion, failure reason in the SMS, dedupe by event_id, and hard case 5 (SMS provider
  > down: payment completes, 3 retries, then UNDELIVERED). Then implement the minimum to pass.

- Answer: `NotificationPublisher` (the subject: `subscribe` and `publish`), `NotificationService`
  (an observer with `on_event` and `process_retries`), and a provider interface. All tests
  passed on the first run.
- Logged in `docs/prompt-log.md`. The AI missed that the `notification` table had no
  `event_id`, so redelivered events could not be deduplicated; this was fixed in migration 0002.

## 4. Critique

Good:
- Payments only calls `NotificationPort.publish(event_name, payload)`; it imports nothing from
  Notifications. Subscribing a second observer needs no change to Payments.
- `NotificationPublisher.publish` catches every observer exception, so one failing observer
  does not stop the others and never reaches the payment (tested with a broken observer).
- Delivery rules are in one place: PROCESSING sends push; COMPLETED and FAILED send SMS and
  push; a failed channel stays `PENDING`, each `process_retries` round counts one retry, and
  after the 3rd failed retry the row becomes `UNDELIVERED`. A delivered channel is never sent
  again.
- At-least-once delivery is safe: events are deduplicated by `event_id` through a unique
  `(event_id, channel)` constraint.
- The same publish signature is implemented by `RedisEventBus` (ADR-4), so moving the
  observers into separate worker processes did not change Payments.

Weak points:
- In the default in-process mode the first delivery attempt happens inside the payment
  request. A slow provider slows that request (the Redis mode avoids this).
- `NotificationService.on_event` commits its own session. That is safe only because events
  are published after the payment is saved; a caller that publishes mid-transaction would
  commit it early.
- Retries run only when `process_retries` is called (by the worker). In-process mode has no
  scheduler, so retries wait for the worker or the next call.
- There is no outbox: if the API process dies between the payment commit and the publish, the
  event is lost.
- `publish` catches `Exception` broadly. This is intended (isolation), but it can hide real
  bugs unless the log is read.

## 5. Final code

See `app/modules/notifications/publisher.py` (`NotificationPublisher`, `EventObserver`),
`app/modules/notifications/service.py` (`NotificationService.on_event`, `process_retries`,
`MAX_RETRIES = 3`), `app/modules/notifications/providers.py`, and the factory
`app/broker/factory.py` that chooses the in-process publisher or Redis (`EVENT_BUS`).
