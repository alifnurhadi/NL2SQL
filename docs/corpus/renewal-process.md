# Renewal Process

Owner: Customer Success and Revenue Operations. Reviewed quarterly. Last review: FQ2 FY2026.

## Summary

The renewal timeline from 120 days out to signature, who owns each step, how
auto-renewal and notice periods work, the standard uplift, and the health gate
that stops a high-risk account being renewed on autopilot. All amounts are in
**USD**. Discount approvals during a renewal follow `discount-approval-matrix.md`
unchanged; retention interventions follow `churn-playbook.md`.

## Timeline

### Milestones

Days are counted back from the renewal date, which is the last day of the
current term.

| Milestone | Owner | What must happen |
|---|---|---|
| T-120 | Customer Success | Health review: pull `churn_risk_score`, usage trend and support history |
| T-90 | Revenue Operations | Renewal owner assigned, quote drafted, forecast category set |
| T-60 | Renewal owner | Customer formally notified of the renewal terms |
| T-45 | Renewal owner | Commercial negotiation closed or escalated |
| T-30 | Renewal owner | Signature target; unsigned deals move to at-risk |
| T-0 | System | Term ends; auto-renewal applies unless notice was given |

An account that reaches T-30 unsigned is reviewed at the Monday 14:00 UTC
retention stand-up until it closes or churns.

## Auto-renewal and notice

Standard terms are 12 months and renew automatically unless either party gives
written notice before the term ends.

| Tier | Notice required to prevent auto-renewal |
|---|---|
| starter | 30 calendar days |
| growth | 30 calendar days |
| enterprise | 60 calendar days |

Notice given after the deadline takes effect at the *following* renewal, not the
current one. Monthly no-commitment plans may be cancelled with 30 days' notice
at any time and are not covered by this timeline.

## Standard uplift

The list price uplift at renewal is **5 percent** per year. It applies to the
current contracted price, not to list, and is the default in every renewal
quote. Removing or capping the uplift is a non-standard commercial term and
needs approval one level above the discount percentage alone, per
`discount-approval-matrix.md`.

A mid-term retention discount does not suppress the uplift. The uplift is
calculated on the discounted price, and the discount itself carries into the new
term only if the quote says so explicitly.

## Term and discount

Multi-year renewals earn the same ceilings as new business, and there is no
renewal-specific exception:

| Contract term | Maximum discount |
|---|---|
| 12 months | 15 percent |
| 24 months | 25 percent |
| 36 months | 35 percent |

Any renewal above **USD 250,000** in ARR goes to the deal desk, which meets
Wednesdays at 15:00 UTC, regardless of discount percentage.

## Health gate

### High-risk accounts

A renewal quote may not be sent to an account in the **high** churn risk band —
a `churn_risk_score` of 60 or above — until a written save plan exists. The save
plan is due within 10 business days of the account entering the band, per
`churn-playbook.md`, and the renewal owner is a required reviewer on it.

### Blocking conditions

Additional gates, each of which blocks the quote rather than merely flagging it:

- **Overdue balance.** An account with `invoice_overdue_count` above zero is
  routed to Billing first. No renewal quote, discount, or credit is offered
  before Billing returns a collections status, which it does within 2 business
  days.
- **Dormancy.** An account with no usage activity for more than 45 days joins
  the at-risk renewal list irrespective of its renewal date, and the renewal
  owner runs the reactivation outreach in `churn-playbook.md` before quoting.
- **Open Sev-1.** A renewal is not closed while a Sev-1 escalation is open on
  the account. Wait for closure under `escalation-procedure.md`.

## Tier changes at renewal

An upgrade takes effect on signature, and the new SLA entitlements in
`sla-tiers.md` apply from that moment. A downgrade takes effect at the start of
the next billing cycle; the current cycle is billed at the old tier and is not
refundable, as stated in `refund-policy.md`.

Tier changes are recorded as a new validity period on the customer record rather
than by overwriting the old one, so historical reporting continues to attribute
past revenue and usage to the tier that was actually in force. This is the
slowly-changing dimension behaviour described in `data-dictionary.md`.

## Payment terms

| Tier | Standard payment terms |
|---|---|
| starter | Net 30 |
| growth | Net 30 |
| enterprise | Net 45 |

Anything beyond net 45 is a non-standard term requiring approval one level above
the discount ladder. Invoices unpaid past their due date count toward
`invoice_overdue_count` and therefore toward churn risk, which is why extended
terms granted informally at renewal cause avoidable risk flags months later.

## Forecasting

Renewal opportunities carry one of three forecast categories, set at T-90 and
updated weekly.

| Category | Meaning |
|---|---|
| commit | Verbal or written agreement to renew; the renewal owner will personally stand behind the date |
| best case | Likely, but a named blocker remains open |
| pipeline | In the timeline, no commitment yet |

The renewal forecast locks at fiscal quarter end. The fiscal year begins on
**1 February**, so FQ1 covers February through April; see `data-dictionary.md`
for the full mapping. Renewals are reported against the fiscal quarter in which
the renewal date falls, never the calendar quarter, and reports must say which
they use.

## Churn recording

A renewal that does not close is recorded as churn on the day the term ends, not
on the day the customer said no. ARR falls at term end because ARR counts active
subscriptions only. A downgrade is recorded as contraction rather than churn,
and a customer who renews part of their footprint is contraction, not partial
churn.

Refunds never appear in churn reporting. Returning cash for a past invoice does
not change the run rate, as explained in `refund-policy.md`.
