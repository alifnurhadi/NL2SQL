# Churn Playbook

Owner: Customer Success. Reviewed quarterly. Last review: FQ2 FY2026.

## Summary

This playbook turns a `churn_risk_score` into work. It states how the score is
built, what each risk band obliges the account team to do and by when, and — the
part that matters most — the specific intervention prescribed for each of the
five risk drivers that feed the score. If a customer is flagged high risk, read
the drivers that fired, not just the total, and run the matching intervention.
Retention discounting authority and the save-plan process are at the end.

## How churn risk is scored

`churn_risk_score` in `mart_customer_health` is a rules-based score from 0 to
100: a weighted sum of five boolean signals, each measured against `as_of_date`,
the latest usage date in the warehouse. It is not a model output and not a
probability. A score of 60 does not mean a 60 percent chance of churn; it means
enough drivers fired to cross the high-risk line.

| Risk driver | Fires when | Weight |
|---|---|---|
| Declining usage | `usage_trend_90d` below -0.20 | 30 |
| No recent activity | `days_since_last_activity` above 14 | 20 |
| Overdue invoices | `invoice_overdue_count` above 0 | 20 |
| High support volume | `tickets_last_90d` above 5 | 15 |
| Low satisfaction | `avg_satisfaction_score` below 3.0 | 15 |

### Risk bands

| Band | Score | Review cadence | Obligation |
|---|---|---|---|
| high | 60 and above | Weekly | Written save plan within 10 business days |
| medium | 30 to 59 | Every two weeks | Logged outreach within 15 business days |
| low | below 30 | Quarterly | No action beyond the standard business review |

Bands are reviewed at the Monday 14:00 UTC retention stand-up. An account that
enters the high band between stand-ups is picked up at the next one; nothing
waits for a month boundary.

## Intervention by risk driver

Run every intervention whose driver fired. They are additive, not alternatives.
Log each one against the account within one business day of completing it.

### Declining usage

Fires when `usage_trend_90d` is below -0.20, meaning average daily event volume
over the last 90 days fell by more than 20 percent against the prior 90 days.
Weight: 30 points, the heaviest single driver.

Assign a CSM-led enablement session within **5 business days**. Before the
session, pull the customer's per-feature breakdown from `fct_usage_daily` and
identify which event types fell — a drop concentrated in exports reads very
differently from a drop in logins. The session must produce a named internal
champion and one measurable adoption goal with a 30-day check-in date. If the
90-day trend has not improved by the check-in, open a save plan regardless of
the account's band.

### No recent activity

Fires when `days_since_last_activity` exceeds 14 days. Weight: 20 points.

Send reactivation outreach within **3 business days**, from the account manager
rather than from a marketing address. If there is no reply within 10 business
days, escalate to the account manager's director and attempt contact through a
second named stakeholder. Accounts dormant for more than 45 days move to the
at-risk renewal list described in `renewal-process.md` irrespective of their
renewal date.

### Overdue invoices

Fires when `invoice_overdue_count` is above zero. Weight: 20 points.

Route to Billing **before any commercial conversation**. Do not offer a
retention discount, a renewal quote or a credit to an account with an unresolved
overdue balance — a discount offered before the balance is understood is
routinely read as an admission that the original price was wrong. Billing
responds with a collections status within **2 business days**. Only once Billing
confirms the balance is settled, disputed in writing, or formally written off
does the account team resume the commercial track. Refund requests raised during
this step follow `refund-policy.md`.

### High support volume

Fires when `tickets_last_90d` exceeds 5. Weight: 15 points.

Escalate to a named technical account owner within **5 business days**.
Enterprise accounts with ARR of USD 100,000 or more already have one under
`sla-tiers.md`; for every other account, Support names an owner for the next 90
days. The owner reviews the ticket history for a repeating root cause and
reports back within 10 business days with either a fix, a workaround, or a
documented product gap. If three or more of the tickets were reopened, raise a
Sev-3 under `escalation-procedure.md`.

### Low satisfaction

Fires when `avg_satisfaction_score` is below 3.0 on the 1 to 5 CSAT scale.
Weight: 15 points.

A director-level apology call is booked within **3 business days**. The call is
for listening, not for offering compensation; any service credit is governed by
the schedule in `sla-tiers.md` and any refund by `refund-policy.md`. Customers
who have never rated a ticket score null here and are not penalised — do not
treat a missing CSAT as a bad one.

## Save plans

A save plan is required for every account in the **high** band and for any
account of any band whose ARR is USD 100,000 or more that has lost more than 20
percent of its 90-day usage. It is a written document, owned by the CSM,
containing: the drivers that fired, the interventions run and their dates, the
commercial ask if any, a named executive sponsor on both sides, and a decision
date.

Save plans are reviewed by the VP of Customer Success weekly. A plan that has
been open for more than 60 days without a decision date is closed and the
account is forecast as churn.

## Retention discounting

Customer Success may offer a retention discount, but the approval ladder is the
same one in `discount-approval-matrix.md` — retention is not an exemption. A CSM
holds the same authority as an Account Executive, which is up to **10 percent**
off list. Anything above that goes to the Regional Sales Manager, and anything
above 20 percent to the VP of Sales.

Two additional constraints apply to retention specifically:

- A retention discount may not be offered to an account with an unresolved
  overdue balance, per the overdue-invoice intervention above.
- A retention discount granted mid-term does not change the renewal uplift,
  which stays at the standard 5 percent described in `renewal-process.md`
  unless the VP of Sales waives it in writing.

## What this playbook does not cover

Churn risk here is scored from product and billing behaviour only. It knows
nothing about a change of sponsor, an acquisition, or a competitive evaluation.
A low-risk score is not evidence of a healthy account; it is the absence of
evidence of an unhealthy one. Qualitative signals belong in the CRM and override
the score whenever the two disagree.
