"""Resolve Unknown payments through PaymentService, the owner of payment state and money.

``apply_biller_result`` captures or releases the wallet hold, credits the fee and writes the
state history. Updating the table directly would leave the customer's money held (found in
review), so Reconciliation never does that.
"""

import logging

from app.core.errors import PayLinkError
from app.modules.billers.types import BillerResponse, BillerResult
from app.modules.payments.service import PaymentService

log = logging.getLogger("paylink.reconciliation")


class PaymentServiceResolver:
    def __init__(self, payments: PaymentService) -> None:
        self._payments = payments

    def resolve_unknown(self, reference: str, completed: bool) -> None:
        if completed:
            response = BillerResponse(
                result=BillerResult.CONFIRMED, biller_txn_id=f"RECON-{reference}"
            )
        else:
            response = BillerResponse(
                result=BillerResult.REFUSED,
                failure_reason="Reconciliation: not in the biller settlement file",
            )
        try:
            self._payments.apply_biller_result(reference, response)
        except KeyError:
            log.warning("Reconciliation could not find payment %s to resolve", reference)
        except PayLinkError:
            # e.g. no hold exists for it: leave it Unknown for support, keep importing the file
            log.exception("Reconciliation could not resolve payment %s", reference)
