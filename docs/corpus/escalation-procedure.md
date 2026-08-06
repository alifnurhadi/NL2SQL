# Escalation Procedure

Owner: Support. Reviewed quarterly. Last review: FQ2 FY2026.

## Summary

How an incident or an unhappy account gets attention beyond the assigned
engineer: what triggers an escalation, the severity ladder and who is pulled in
at each step, the update cadence owed to the customer, and how an escalation is
closed. Severity here (Sev-1 to Sev-4) maps one to one onto the ticket priority
values used in the warehouse — urgent, high, medium, low. Response targets
themselves are defined in `sla-tiers.md`; this document defines what happens
when they are at risk or already missed.

## Severity ladder

| Severity | Ticket priority | Definition | Escalation owner |
|---|---|---|---|
| Sev-1 | urgent | Production down or data loss, no workaround | Duty manager |
| Sev-2 | high | Major function unusable, costly workaround | Support lead |
| Sev-3 | medium | Function impaired, reasonable workaround | Assigned engineer |
| Sev-4 | low | Question or cosmetic defect | Assigned engineer |

## Escalation triggers

Any one of these opens an escalation automatically. No one needs to ask.

- A first response target from `sla-tiers.md` is missed. For an enterprise
  urgent ticket that is 1 hour; for a growth urgent ticket, 4 business hours;
  for a starter urgent ticket, 8 business hours.
- A ticket remains open beyond twice its resolution target.
- A ticket is reopened three or more times.
- The same customer opens more than 5 tickets in 90 days, which is also a churn
  risk driver worth 15 points under `churn-playbook.md`.
- An account enters the **high** churn risk band, meaning a `churn_risk_score`
  of 60 or above.
- The customer asks for an escalation in writing. Customer-requested
  escalations are never refused; they are triaged like any other.

## Response ladder by severity

Times are measured from the moment the escalation opens.

| Step | Sev-1 | Sev-2 | Sev-3 and Sev-4 |
|---|---|---|---|
| Escalation owner assigned | 15 minutes | 2 hours | Next business day |
| Second-line engineering engaged | 30 minutes | 4 hours | As needed |
| Engineering manager engaged | 2 hours | 1 business day | Not by default |
| VP of Support notified | 8 hours | 2 business days | Not by default |
| Executive briefing prepared | 24 hours | 5 business days | Not by default |

A Sev-1 runs a live bridge from the moment second-line engineering is engaged
until the customer can work again. The duty manager owns the bridge and is the
single point of contact; engineers do not message the customer directly while a
bridge is open.

## Communication cadence

| Severity | Update interval | Channel |
|---|---|---|
| Sev-1 | Every 60 minutes, including overnight | Bridge plus written summary |
| Sev-2 | Every 4 business hours | Ticket |
| Sev-3 | Daily on business days | Ticket |
| Sev-4 | Every 3 business days | Ticket |

An update that says "still investigating" is a valid update. A missed update is
not, and a second missed update on a Sev-1 raises the escalation to the VP of
Support immediately regardless of elapsed time.

## Commercial escalations

Not every escalation is technical. A commercial escalation — a disputed invoice,
a threatened non-renewal, a refund demand — follows the same ladder with the
Revenue Operations Manager as the escalation owner in place of the duty manager.

### Order of operations

Where an escalated account also carries an overdue balance, the sequencing rule
from `churn-playbook.md` applies without exception: route to Billing before any
commercial conversation. Billing returns a collections status within 2 business
days. The escalation owner may not offer a discount, a credit, or a refund
before that status exists.

### Refunds attached to an escalation

Approval thresholds are those in `refund-policy.md` and are not relaxed by the
existence of an escalation: up to USD 500 with the support lead, above USD 5,000
with the VP of Finance, above USD 25,000 with a CFO countersignature.

Where a refund is approved as part of an escalation, Finance treats it as
priority work and the payment is issued within **7 business days** of approval,
ahead of the standard queue. The escalation owner is responsible for telling the
customer that figure and for confirming the payment landed.

### Service credits

Credits for missed uptime follow the schedule in `sla-tiers.md` — 5, 10 or 25
percent of the month's fee depending on measured uptime — and must be claimed
within 30 calendar days of the affected month's end. An escalation owner cannot
grant a credit outside that schedule and cannot compensate the same incident
twice, once as a credit and again as a refund.

## Closing an escalation

An escalation closes when all of the following are true:

1. The customer confirms in writing that they can work again.
2. The root cause is recorded on the ticket, or a documented product gap is
   filed with a named owner.
3. Any credit or refund is approved and recorded, with an approver name.
4. The account team has been briefed if the account is in the medium or high
   churn risk band.

For every Sev-1, a written postmortem is published within **5 business days** of
closure. It states the timeline, the root cause, the customer impact in minutes
of downtime, and the corrective actions with owners and dates. Postmortems for
enterprise accounts are shared with the customer on request.

## Reporting and review

Support publishes an escalation report on the fifth business day of each month:
count by severity, count by trigger, mean time to escalation owner assignment,
mean time to closure, and every escalation that breached its update cadence.
Escalations on accounts in the high churn risk band are listed by account name
and reviewed jointly with Customer Success at the Monday 14:00 UTC retention
stand-up.

Repeat escalations on the same account within 90 days are treated as one
pattern, not three incidents, and require a named technical account owner under
the high-support-volume intervention in `churn-playbook.md`.
