# Data Dictionary — Revenue and Health Metrics

Owner: Revenue Operations. Reviewed quarterly. Last review: FQ2 FY2026.

## Summary

This document is the prose companion to the semantic catalog. It explains, in
words rather than SQL, what the headline numbers in `mart_customer_health`
actually mean: how MRR and ARR are computed, who counts as an active customer,
how the churn risk score is assembled from five weighted signals, what the
`as_of_date` anchor is and why it exists, and how our fiscal calendar maps onto
calendar dates. Where a definition here and the model documentation in
`warehouse/models/marts/schema.yml` disagree, the model wins and this document
is the bug.

## Revenue definitions

### Monthly recurring revenue (MRR)

MRR is the sum of the monthly recurring amount across a customer's **active**
subscriptions only. A subscription in `paused` or `churned` status contributes
zero. A customer with no active subscription has an MRR of zero, not null — the
absence of revenue is a fact we assert, not one we leave missing.

MRR excludes one-off charges, professional services, and overage billing. Only
the committed recurring line counts.

### Annual recurring revenue (ARR)

ARR is MRR multiplied by 12. It is not a forecast, not a trailing-twelve-month
sum of invoices, and not booked bookings. It is the annualised run rate of the
recurring subscriptions in force on the measurement date. Two consequences worth
stating plainly:

- A customer who signed a three-year contract yesterday shows the same ARR as a
  customer on a rolling monthly plan at the same price.
- Collections have no effect on ARR. A customer with USD 240,000 of ARR and four
  overdue invoices still carries USD 240,000 of ARR.

### Currency

All amounts in this document, and every threshold in the rest of the corpus, are
in **USD**. Source invoices may be issued in USD, EUR or GBP; those amounts are
carried through the warehouse unconverted, so cross-currency sums over raw
invoice amounts are not comparable. Report in USD, or filter to a single
currency.

## Customer definitions

### Current customer

`dim_customer` is a slowly-changing type 2 dimension on plan tier, so a single
customer appears once per period during which their tier held steady. The
**current** record is the row flagged `is_current`; exactly one row per customer
carries it. `mart_customer_health` holds one row per current customer.

### Active customer

A customer is **active** when they hold at least one subscription in `active`
status on the measurement date — equivalently, when their MRR is greater than
zero. A customer whose subscriptions are all paused or churned remains a row in
the warehouse and remains a customer for tenure purposes, but is not active and
contributes nothing to ARR.

### Plan tiers

There are exactly three tiers, always written lower case: **starter**,
**growth**, **enterprise**. Entitlements attached to each tier are in
`sla-tiers.md` and `security-faq.md`.

### Customer tenure

`customer_since` is the earliest subscription start date, falling back to the
signup date for a customer who has never held a subscription. A customer who
bought a product and later churned it was still a customer from the day of the
first purchase; tenure does not reset.

## The as-of anchor

Every window in `mart_customer_health` — the 30- and 90-day usage trends, the
90-day ticket count, the overdue-invoice test, days since last activity — is
measured against `as_of_date`, which is **the latest usage date present in the
warehouse**, not today's date. The value is identical on every row.

This matters when reading any figure from the mart. "Tickets in the last 90
days" means the 90 days ending on the anchor, not the 90 days ending now. If the
dataset stops advancing, the anchor stops with it, and the reported cohorts stay
stable instead of drifting into universal dormancy.

## Usage metrics

`usage_trend_90d` compares the mean daily event volume over the 90 days ending on
the anchor against the 90 days immediately before that, expressed as a fraction
of the earlier mean. A value of -0.50 means usage halved. The denominator is the
window length in calendar days, not the number of days the customer was active,
which is deliberate: an account that drops from 30 active days to 3 has
collapsed even if its per-active-day intensity is unchanged. `usage_trend_30d`
is the same measure over adjacent 30-day windows. Both are null when the earlier
window had no activity, because a ratio against zero is undefined rather than a
100 percent drop.

`days_since_last_activity` counts days from the customer's most recent usage
event to the anchor, and from `customer_since` for a customer who has never
generated one.

## Support metrics

`open_tickets` counts tickets with no resolution timestamp. `tickets_last_90d`
counts tickets opened in the 90 days up to the anchor, resolved or not. Ticket
priority is one of **low**, **medium**, **high**, **urgent**.

`avg_satisfaction_score` is the mean CSAT on a **1 to 5** scale across rated
tickets. It is null where the customer has never rated a ticket, which is
deliberately distinct from rating badly, and unrated tickets are never counted
as zero.

## Billing metrics

`invoice_overdue_count` is the number of unpaid invoices whose due date has
passed as of the anchor. `overdue_amount` sums those invoices, restricted to
amounts the staging layer judged valid, so a defective non-positive source row
cannot net down a genuine balance. Invoice status in the source is one of
**paid**, **open**, **overdue**.

## Churn risk scoring

`churn_risk_score` is a **rules-based** score from 0 to 100. It is a
deterministic weighted sum of five hand-chosen boolean signals. It is not a
machine-learning model and it is not a calibrated probability — the weights are
judgement, not fitted parameters.

| Signal | Condition | Weight |
|---|---|---|
| Sustained usage decline | `usage_trend_90d` below -0.20 | 30 |
| Dormancy | `days_since_last_activity` above 14 | 20 |
| Billing friction | `invoice_overdue_count` above 0 | 20 |
| Support load | `tickets_last_90d` above 5 | 15 |
| Dissatisfaction | `avg_satisfaction_score` below 3.0 | 15 |

A null signal contributes zero rather than nulling the whole score, so a
customer who has never rated a ticket is not penalised for it.

`churn_risk_band` buckets the score: **high** at 60 and above, **medium** from 30
to 59, **low** below 30. Prescribed interventions per driver are in
`churn-playbook.md`.

## Fiscal calendar

Our fiscal year begins on **1 February**. FY2026 therefore runs from 1 February
2026 to 31 January 2027, and a fiscal year is named for the calendar year in
which it starts.

| Fiscal quarter | Months |
|---|---|
| FQ1 | February, March, April |
| FQ2 | May, June, July |
| FQ3 | August, September, October |
| FQ4 | November, December, January |

The date dimension carries `fiscal_quarter` alongside the calendar `quarter`,
and the two never agree — January, for instance, is calendar Q1 but FQ4 — so
always name which one a report means in its title. The calendar spine covers
2023-01-01 through 2026-12-31.
