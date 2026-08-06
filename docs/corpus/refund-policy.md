# Refund Policy

Owner: Finance. Reviewed twice yearly. Last review: FQ1 FY2026.

## Summary

This policy governs every refund of money already collected: who may approve one
at each amount, how long a customer has to ask, how long we take to pay it back,
and which situations are refundable at all. All amounts are in **USD**. Refunds
are distinct from service credits, which are governed by `sla-tiers.md`, and
from write-offs of unpaid invoices, which are a Billing decision and never a
refund. The headline number: an approved refund is paid within **10 business
days**, and that applies to escalated cases too.

## Scope

A refund returns money the customer has already paid. It applies to
subscription charges, overage charges, and one-off professional services fees.
It does not apply to:

- Invoices that are open or overdue and therefore unpaid. Reducing those is a
  credit note, handled by Billing.
- Third-party marketplace purchases, which follow the marketplace's own terms.
- Amounts already returned as a service credit under `sla-tiers.md`. Nothing is
  compensated twice for the same incident.

## Request window

| Charge type | Window to request | Measured from |
|---|---|---|
| Monthly subscription charge | 30 calendar days | Invoice date |
| Annual subscription charge, starter and growth | 30 calendar days | Invoice date |
| Annual subscription charge, enterprise | 60 calendar days | Invoice date |
| Overage charge | 30 calendar days | Invoice date |
| Professional services | 15 calendar days | Delivery acceptance date |

Requests outside the window are declined by default. The VP of Finance is the
only person who may accept a late request, and does so in writing with a stated
reason.

## Approval matrix

Approval is required before any money moves, and the threshold is the **total
refunded amount on the request**, not the per-invoice amount. Splitting a
request to stay under a threshold is a policy violation.

| Refund amount (USD) | Approver |
|---|---|
| Up to 500 | Support Lead |
| 500.01 to 2,000 | Revenue Operations Manager |
| 2,000.01 to 5,000 | Director of Finance |
| 5,000.01 to 25,000 | VP Finance |
| Above 25,000 | VP Finance with CFO countersignature |

Approvers may not approve refunds on accounts they personally own. Where the
owner and the approver are the same person, approval moves one level up.

### Approval turnaround

Approvers respond within **2 business days** of a complete request. A request
missing the invoice reference, the reason code, or the customer's written
confirmation is not complete and the clock does not start.

## Processing time

Once approved, the refund is paid within **10 business days**. This is the same
figure for standard requests and for requests attached to a support escalation:
an escalation changes the priority of the *review*, not the speed of the payment
run, which executes on Tuesdays and Thursdays regardless of how the request
arrived.

| Stage | Target |
|---|---|
| Acknowledge request | 1 business day |
| Approval decision | 2 business days |
| Payment issued after approval | 10 business days |
| Funds visible to customer (card) | 3 to 5 further business days |
| Funds visible to customer (wire or ACH) | 1 to 3 further business days |

The 10 business day figure is measured from approval, not from the original
request, and excludes the time the customer's own bank takes to settle. Payment
methods on file are card, ACH, wire and check; refunds are returned to the
original payment method wherever the instrument still exists.

## Reason codes

Every refund carries exactly one reason code. The codes drive the monthly
refund review and must not be chosen for convenience.

| Code | Meaning | Typical approver |
|---|---|---|
| `BILLING_ERROR` | We invoiced the wrong amount or the wrong entity | Revenue Operations Manager |
| `DUPLICATE` | The same charge was collected twice | Support Lead |
| `SERVICE_FAILURE` | Sustained outage or defect beyond the SLA | VP Finance |
| `EARLY_TERMINATION` | Contractual right to terminate exercised | VP Finance |
| `GOODWILL` | Discretionary, no contractual obligation | Director of Finance |

`GOODWILL` refunds are capped at **USD 2,500** per account per fiscal year. The
fiscal year begins on 1 February, as described in `data-dictionary.md`.

## What is refundable

### Prepaid subscription, mid-term cancellation

Not refundable by default. An annual term paid up front is committed revenue.
The exception is an `EARLY_TERMINATION` right exercised under the contract, in
which case the unused portion is refunded pro rata to the day, rounded to whole
days in the customer's favour.

### Downgrade mid-term

Not refundable. A tier change takes effect at the start of the next billing
cycle, as described in `renewal-process.md`, and the current cycle is billed at
the old tier.

### Duplicate charge

Always refundable in full, no reason code discretion, and it should be caught by
the duplicate-payment report before the customer notices.

### Outage or sustained defect

Compensated first as a service credit under the schedule in `sla-tiers.md`. A
cash refund under `SERVICE_FAILURE` is available only where the customer has no
remaining term for a credit to apply against, and requires VP Finance approval
regardless of amount.

## Refunds and churn risk

An overdue balance and a refund request frequently arrive together. The order of
operations is set by `churn-playbook.md`: an account with an unresolved overdue
balance is routed to Billing before any commercial conversation, and that
includes a refund negotiation. Settle or formally dispute the balance first, then
process the refund on its own merits.

Refunds do not change ARR. ARR is the annualised run rate of active
subscriptions, so returning cash for a past invoice leaves the run rate
untouched. Do not report a refunded month as churn.

## Records and audit

Every refund is recorded with the requester, the approver, the reason code, the
original invoice reference and the approval timestamp. Finance reconciles
refunds against the payment ledger monthly, within 5 business days of month end.
Refunds above USD 5,000 are listed individually in the quarterly audit pack.

Any refund processed without a recorded approval is reported to the CFO in the
same month it is discovered.
