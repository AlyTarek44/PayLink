# PayLink Requirements

## 1. Problem summary

PayLink is an Egyptian bill-payment company, similar to Fawry.
Customers pay different kinds of utility bills (electricity, water, mobile, internet) from a digital wallet, through a mobile app or through agents, who are shops with a PayLink terminal. PayLink earns a small service fee on each payment and pays commission to agents.

Because PayLink holds customers' money, correctness matters most: a payment must never be duplicated, and a customer must never be charged for a payment that failed. Such errors would damage trust and could draw regulators' attention.
A payment goes through verification and limit checks, a bill inquiry, fee calculation and fraud checks. The money is then held, the biller is called, and the hold becomes a final charge on confirmation or is released on failure.
Finally the customer is notified, and a nightly reconciliation against the billers' settlement files catches any differences. The system must also handle failures such as timeouts, duplicate requests and duplicate callbacks, and be easy to extend with new billers.

## 2. Stakeholders

| Stakeholder | Who they are | What they need |
|---|---|---|
| Customers | People paying bills from their wallet | Fast, correct payments, no double charges, receipts |
| Agents | Shops with a PayLink terminal | To pay on behalf of customers and earn commission |
| Billers | ElectroCo, AquaCo, TopUpNet and NetCo, the companies that issue bills | To be paid fast and correctly, and to get settlement files that match |
| Admin | PayLink staff who configure the system | To manage billers, fees and limits, and to view daily totals |
| Support employees | PayLink staff who handle problems | To search payments, review refunds and block accounts |
| PayLink management | The company | Fee income, trust and low losses |
| Regulators | Egyptian financial authorities | Audit trails and safe handling of customers' money |
| SMS and push providers | External notification services | Valid requests, and retries when they're down |


## 3. User stories

### US-1 (FR-1): Register as a customer - Priority: Must
**As a** new customer, **I want** to register, **so that** I can own a wallet and pay bills.
- **Given** a person with no PayLink account, **when** they register, **then** a customer account is created.
- **Given** a newly registered customer, **when** the account is created, **then** its verification level is basic.

### US-2 (FR-2): Upgrade to verified - Priority: Should
**As a** customer, **I want** my account upgraded to verified, **so that** I get higher limits.
- **Given** a basic customer, **when** the account is upgraded, **then** its verification level becomes verified.
- **Given** a verified customer, **when** the daily limit is checked, **then** it is 30,000 EGP instead of the 5,000 EGP of a basic account.

### US-3 (FR-3): View balance and history - Priority: Must
**As a** customer, **I want** to see my wallet balance (available and held) and my transaction history, **so that** I know what I can spend and what happened to my money.
- **Given** a wallet with money reserved for a payment that is not yet confirmed, **when** the customer views the wallet, **then** the available balance and the held balance are shown separately.
- **Given** a customer with past top-ups and payments, **when** they open the transaction history, **then** their transactions are listed.

### US-4 (FR-4): Top up the wallet - Priority: Must
**As a** customer, **I want** to top up my wallet by simulated card or by agent cash, **so that** I have money to pay bills.
- **Given** a customer, **when** they top up by simulated card, **then** their available balance increases by the topped-up amount.
- **Given** a customer at an agent's terminal, **when** they top up with agent cash, **then** their available balance increases by the topped-up amount.

### US-5 (FR-5): Ledger-based balances - Priority: Must
**As** PayLink management, **I want** every balance change recorded as a ledger entry and balances computed from the ledger, **so that** every money movement can be traced.
- **Given** any operation that changes a wallet balance (top-up, hold, charge, release, commission), **when** it happens, **then** a ledger entry is created for it.
- **Given** a wallet with ledger entries, **when** its balance is calculated, **then** it equals the sum of its ledger entries.
- **Given** the system, **when** a balance changes, **then** the balance is never overwritten directly.

### US-6 (FR-6): Manage billers and services - Priority: Must
**As an** admin, **I want** to add, edit and disable billers and services, **so that** the catalog stays correct without changing the system.
- **Given** an admin, **when** they add a biller with a service, **then** the biller and service appear in the catalog.
- **Given** an existing biller or service, **when** the admin edits it, **then** the changes are saved.
- **Given** an active biller, **when** the admin disables it, **then** its status becomes disabled.

### US-7 (FR-7): Browse billers and input fields - Priority: Must
**As a** customer, **I want** to see the list of billers and the input fields each requires, **so that** I know what to enter (for example a meter number or a phone number).
- **Given** active billers in the catalog, **when** a customer requests the biller list, **then** the billers are shown.
- **Given** a selected biller service, **when** the customer opens it, **then** its required input fields are shown.

### US-8 (FR-8): Bill inquiry before paying - Priority: Must
**As a** customer, **I want** to run a bill inquiry and see the amount, fee and total before paying, **so that** I know exactly what I will be charged.
- **Given** a customer enters a valid meter number for ElectroCo, **when** the inquiry runs and ElectroCo reports 350.00 EGP due, **then** the amount 350.00 EGP, the fee 2.50 EGP and the total 352.50 EGP are shown.
- **Given** an inquiry result, **when** it is shown, **then** no money has been moved from the wallet.

### US-9 (FR-9): Pay a bill from the wallet - Priority: Must
**As a** customer, **I want** to pay a bill from my wallet, **so that** I do not have to queue at the biller's office.
- **Given** a customer with enough available balance for the total (for example 352.50 EGP), **when** they pay, **then** that amount moves from the available balance to the held balance and the payment is sent to the biller with a unique reference.
- **Given** the biller confirms the payment, **when** the payment completes, **then** the hold becomes a final charge and PayLink credits its fee income.
- **Given** a wallet that cannot cover the total, **when** the customer pays, **then** the payment is Rejected and the biller is not called.

### US-10 (FR-10): Idempotent payment requests - Priority: Must
**As a** customer, **I want** a repeated request with the same idempotency key to return the original result, **so that** a slow network never charges me twice.
- **Given** the app sends the same payment twice with the same idempotency key, **when** the second request arrives, **then** the system returns the result of the first request.
- **Given** the duplicate request, **when** it is processed, **then** there is one payment and one charge.

### US-11 (FR-11): Payment life cycle - Priority: Must
**As** PayLink management, **I want** every payment to follow the defined life cycle and no other transitions, **so that** payment states are always trustworthy.
- **Given** a payment in Initiated, **when** fraud checks pass and the wallet has enough funds, **then** it becomes FundsHeld; **when** a fraud check fails or funds are insufficient, **then** it becomes Rejected.
- **Given** a payment in SentToBiller, **when** the biller confirms, refuses, or gives no answer within the timeout, **then** it becomes Completed, Failed, or Unknown respectively.
- **Given** a payment in a final state (Completed, Rejected or Refunded), **when** any transition is attempted, **then** it is not allowed; a Failed payment can only move to Refunded when the hold is released.

### US-12 (FR-12): Hold funds before calling the biller - Priority: Must
**As a** customer, **I want** my money held before the biller is called and released if the payment fails, **so that** I am never charged for a payment that did not happen.
- **Given** a payment that passed checks, **when** the request is about to be sent to the biller, **then** the total is already in the held balance.
- **Given** the biller refuses (for example AquaCo returns an error code), **when** the payment becomes Failed, **then** the hold is released to the wallet and the payment becomes Refunded.

### US-13 (FR-13): Timeouts become Unknown and are re-queried - Priority: Must
**As a** customer, **I want** a payment with no biller answer to be treated as Unknown and re-checked, **so that** I am neither charged twice nor refunded wrongly.
- **Given** a live biller does not answer within 10 seconds (for example ElectroCo takes 12 seconds), **when** the timeout passes, **then** the payment becomes Unknown, the customer is told it is being processed, and the money stays held.
- **Given** a payment in Unknown, **when** the retry rules run, **then** it is re-queried up to 3 times, after 1, 5 and 15 minutes, before it waits for reconciliation.
- **Given** a payment in Unknown, **when** no confirmation or refusal has been established, **then** it is never refunded automatically.

### US-14 (FR-14): Asynchronous TopUpNet callbacks - Priority: Must
**As** PayLink, **I want** to accept TopUpNet's asynchronous callbacks and ignore duplicates, **so that** a mobile top-up completes exactly once.
- **Given** TopUpNet replied "accepted", **when** it later calls the callback URL with "success", **then** the payment completes.
- **Given** TopUpNet calls the callback twice with "success", **when** the second callback arrives, **then** the payment still completes once, and the second callback is ignored and logged.

### US-15 (FR-15): Support multiple billers with different formats - Priority: Must
**As** PayLink management, **I want** at least three billers with different formats supported, **so that** customers can pay different kinds of bills.
- **Given** a bill for ElectroCo (REST, JSON, under 1 second, confirmed immediately), **when** a customer inquires and pays, **then** the payment is handled through its own integration.
- **Given** a bill for AquaCo (SOAP-style XML, 2 to 4 seconds, different field names and error codes), **when** a customer inquires and pays, **then** the payment is handled through its own integration.
- **Given** a mobile top-up for TopUpNet (REST, JSON, asynchronous), **when** a customer pays, **then** the payment is handled through its own integration. (NetCo batch is optional.)

### US-16 (FR-16): Fee rules including promotions - Priority: Must
**As** PayLink management, **I want** fees calculated by the defined rules, including the promotion period, **so that** PayLink earns the correct income.
- **Given** an electricity or water payment, **when** the fee is calculated, **then** it is a fixed 2.50 EGP; **given** a mobile top-up, **then** it is 1.5% of the amount with a minimum of 1 EGP (for example 50 EGP gives 1 EGP).
- **Given** an internet payment, **when** the fee is calculated, **then** it is 2 EGP for amounts up to 200 EGP (for example 150 EGP) and 4 EGP above (for example 250 EGP).
- **Given** a promotion period (configurable start and end dates) for one chosen biller, **when** a payment to that biller is made within the dates, **then** the fee is 0.

### US-17 (FR-17): Agent pays on behalf of a customer - Priority: Should
**As an** agent, **I want** to pay on behalf of a customer and earn commission, **so that** I am paid for serving customers at my terminal.
- **Given** an agent at a PayLink terminal, **when** they pay a bill on behalf of a customer, **then** the payment is processed for that customer.
- **Given** an agent payment completes with a 2.50 EGP fee, **when** it completes, **then** 40% of the fee (1.00 EGP) is credited to the agent's wallet.
- **Given** an agent payment that does not complete, **when** it fails, **then** no commission is credited.

### US-18 (FR-18): Reject payments above limits - Priority: Must
**As** PayLink management, **I want** payments above the single-payment limit or the daily limit rejected with a clear reason, **so that** account limits are enforced.
- **Given** a payment below 5 EGP or above 10,000 EGP, **when** it is submitted, **then** it is rejected with a clear reason.
- **Given** a basic account that has reached its 5,000 EGP daily limit, **when** it submits a payment that would exceed it, **then** the payment is rejected with a clear reason.
- **Given** a verified account, **when** its payments would exceed 30,000 EGP in a day, **then** the payment is rejected with a clear reason.

### US-19 (FR-19): Velocity rule - Priority: Should
**As** PayLink management, **I want** an account blocked for 10 minutes after more than 5 payments in 60 seconds, **so that** abuse is limited.
- **Given** an account that has made 5 payments in 60 seconds, **when** it makes another payment within those 60 seconds, **then** the payment is rejected and the account is blocked for 10 minutes.
- **Given** an account blocked by this rule, **when** it tries to pay during the 10 minutes, **then** the payment is rejected.

### US-20 (FR-20): Support payment search - Priority: Must
**As a** support employee, **I want** to search a payment by reference and see its full history, **so that** I can help customers with problems.
- **Given** a payment reference, **when** support searches it, **then** the matching payment is shown.
- **Given** a payment found, **when** support opens it, **then** its full history (its state changes) is shown.

### US-21 (FR-21): Block and unblock accounts - Priority: Should
**As a** support employee, **I want** to block and unblock an account, **so that** suspicious accounts cannot pay.
- **Given** an active account, **when** support blocks it, **then** its payments are rejected by the fraud checks.
- **Given** a blocked account, **when** support unblocks it, **then** it can pay again.

### US-22 (FR-22): Completion and failure notifications - Priority: Must
**As a** customer, **I want** an SMS and a push message on completion and on failure, **so that** I know the outcome of my payment.
- **Given** a payment completes, **when** it completes, **then** the customer receives an SMS and a push notification.
- **Given** a payment fails (for example AquaCo refuses), **when** it fails, **then** the customer receives an SMS with a clear reason.
- **Given** the SMS provider is down when a payment completes, **when** the notification is sent, **then** the payment still completes.

### US-23 (FR-23): Notification retries - Priority: Should
**As** PayLink, **I want** failed notifications retried 3 times and then marked undelivered, **so that** temporary provider outages do not lose messages.
- **Given** an SMS or email that fails to send, **when** it fails, **then** it is retried 3 times.
- **Given** a notification that still fails after the retries, **when** the third retry fails, **then** it is marked undelivered.

### US-24 (FR-24): Edit fee and limit values without redeploying - Priority: Should
**As an** admin, **I want** to edit fee and limit values without redeploying, **so that** business rules can change quickly.
- **Given** fee or limit values stored in configuration, **when** the admin edits them, **then** the new values are used without redeploying the system.
- **Given** an edit by the admin, **when** it is made, **then** it is recorded in the audit log.

### US-25 (FR-25): Audit log - Priority: Must
**As** PayLink management and regulators, **I want** every money movement and admin action written to an audit log, **so that** everything can be traced.
- **Given** any money movement, **when** it happens, **then** an audit record is written with who, when and why.
- **Given** any admin action (for example adding or disabling a biller), **when** it happens, **then** an audit record is written with who, when and why.

### US-26 (FR-26): Daily reconciliation report - Priority: Should
**As a** support employee, **I want** a daily reconciliation report from the settlement file, **so that** differences with the billers are found and reviewed.
- **Given** a biller's settlement file listing the payments it received, **when** reconciliation runs, **then** it is compared with PayLink's own records.
- **Given** the settlement file lists a payment that PayLink has as Failed, **when** the report is produced, **then** the difference is flagged for support to review.
- **Given** a payment in Unknown, **when** the settlement file confirms it, **then** the payment becomes Completed; **when** reconciliation finds no payment, **then** it becomes Failed.

### US-27 (FR-27): Refund request - Priority: Could
**As a** customer, **I want** to request a refund of a completed payment, **so that** I can get my money back when something went wrong.
- **Given** a completed payment, **when** the customer requests a refund, **then** the request is recorded for support to review.
- **Given** a refund request, **when** support approves it, **then** the money is returned to the customer's wallet with a ledger entry.
- **Given** a refund request that support has not approved, **when** the wallet is checked, **then** no money has been returned.



## 4. Non-functional requirements
| ID | Quality | Requirement (with target) | How it is measured |
| :--- | :--- | :--- | :--- |
| NFR-1 | Performance | The system must sustain a throughput of 100 payments per second for 1 minute against the mock billers. | Load test |
| NFR-2 | Correctness | Zero double charges and zero negative balances in the concurrency and duplicate tests. | Concurrency test and duplicate payment test |
| NFR-3 | Resilience | A biller outage does not stop payments to other billers. | Fault injection / Integration test |
| NFR-4 | Modifiability | Adding a biller touches only the Biller Integration module and configuration. | Architecture compliance analysis / Code diff inspection |
| NFR-5 | Auditability | 100% of money movements have an audit record with who, when and why. | Audit log verification report |
| NFR-6 | Testability | At least 70% line coverage on domain logic, measured in CI. | Code coverage report in CI |

## 5. Ambiguities, questions and decisions

| #   | Question / ambiguity                                                                                                                                    | Source | Decision                                                                                                                             | Reason                                                                                                    |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| 1   | Who upgrades an account from basic to verified (FR-2)? The brief only says it "can be upgraded".                                                        | Own    | An admin upgrades it, with no real identity check; this is simulated.                                                                | The brief names no other actor, and admin actions are audited (FR-25).                                    |
| 2   | How much transaction history does a customer see (FR-3)?                                                                                                | Own    | All their transactions, newest first.                                                                                                | The brief sets no limit; the ledger already holds every movement (FR-5).                                  |
| 3   | NetCo has no live inquiry (2.4), so how does a customer see the amount, fee and total (FR-8)?                                                           | Own    | Out of scope for the live inquiry; NetCo is optional, so the customer enters the amount.                                             | The brief marks NetCo batch as optional (FR-15).                                                          |
| 4   | What state is a TopUpNet payment in while it waits for the callback (FR-14)?                                                                            | Own    | SentToBiller; the callback moves it to Completed or Failed.                                                                          | 2.5 allows no other state, and "Biller confirms" leads from SentToBiller to Completed.                    |
| 5   | Is the 6th payment within 60 seconds blocked, or the 5th (FR-19)?                                                                                       | Own    | The 6th payment is rejected and the account is blocked for 10 minutes.                                                               | The brief says "more than 5 payments in 60 seconds".                                                      |
| 6   | Can a refund request be rejected by support, and does a refund of a completed payment (FR-27) contradict `Completed` being final in section 2.5?       | Own    | Section 2.5 wins: `Completed` stays final and never transitions to `Refunded` (which applies only to `Failed -> Refunded` hold releases). FR-27 (`Could`) is out of scope for Phase 2; if added later, it would be a separate `refund_request` flow appending a compensating `REFUND` ledger entry. | FR-27 is optional ("support approves it"), while 2.5 forbids any transition out of `Completed`.           |
| 7   | What happens to money held for a payment that stays Unknown after the 3 retries?                                                                        | Own    | It stays held until reconciliation shows whether the biller received it.                                                             | 2.5 says an Unknown payment is never refunded automatically.                                              |
| 8   | Does the daily limit count Rejected, Failed or Unknown payments?                                                                                        | Own    | Only Completed payments and held funds count.                                                                                        | The brief doesn't say; counting funds actually committed avoids blocking a customer for a failed payment. |
| 9   | Do commission and fee income apply to a payment that is never completed?                                                                                | Own    | No; both are credited only when the payment completes.                                                                               | 2.2 and 2.6 credit them when the payment completes.                                                       |
| 10  | Are login, tokens, or role-based auth checks required on admin/support endpoints (block/unblock, upgrade, fees, limits, catalog, reconciliation)?       | Own    | Out of scope for Phase 2. `ADMIN` and `SUPPORT` staff roles are seeded, and every admin/support action writes an audit record (`who`, `staff_user_id`, `when`, `why`). | The brief does not specify authentication or login endpoints; auth middleware is deferred to production.  |
