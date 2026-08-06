# Service Level Agreement by Plan Tier

Owner: Support. Reviewed twice yearly. Last review: FQ1 FY2026.

## Summary

This document states what each plan tier is entitled to: support hours, first
response and resolution targets by ticket priority, uptime commitments, and the
service credit schedule when we miss an uptime commitment. There are three
tiers — **starter**, **growth**, **enterprise** — and every entitlement below is
contractual, not aspirational. All monetary figures are in USD. Escalation
mechanics live in `escalation-procedure.md`; this document defines only what the
targets are and what happens when they are missed.

## Support coverage

| Tier | Support hours | Channels | Named technical account owner |
|---|---|---|---|
| starter | Monday to Friday, 09:00 to 18:00 UTC | Email | No |
| growth | Monday to Friday, 24 hours | Email, chat | No |
| enterprise | 24 hours, 7 days | Email, chat, phone | Yes, at ARR of USD 100,000 or more |

Public holidays observed by the support region reduce starter coverage only.
Growth and enterprise coverage is unaffected by holidays.

## Ticket priority definitions

Priority is set by Support on intake, not by the requester, and there are
exactly four values.

| Priority | Definition |
|---|---|
| urgent | Production down or data loss; no workaround exists |
| high | Major function unusable; a workaround exists but is costly |
| medium | Function impaired; a reasonable workaround exists |
| low | Question, cosmetic defect, or feature request |

A customer may dispute a priority once per ticket. The dispute is decided by the
support lead within 4 business hours.

## First response targets

First response means a human reply that names an owner and states next steps. An
automated receipt does not count.

| Priority | starter | growth | enterprise |
|---|---|---|---|
| urgent | 8 business hours | 4 business hours | 1 hour |
| high | 12 business hours | 8 business hours | 4 hours |
| medium | 24 business hours | 12 business hours | 8 hours |
| low | 48 business hours | 24 business hours | 24 hours |

Enterprise targets are in clock hours, because enterprise coverage is 24 by 7.
Starter and growth targets are in business hours measured against the coverage
window in the table above.

## Resolution targets

Resolution means the customer can work again, whether by fix or by an accepted
workaround. These are targets, not guarantees, and missing one does not by
itself trigger a service credit — only the uptime commitment does that.

| Priority | starter | growth | enterprise |
|---|---|---|---|
| urgent | 72 hours | 48 hours | 24 hours |
| high | 5 business days | 3 business days | 2 business days |
| medium | 10 business days | 7 business days | 5 business days |
| low | Next release train | Next release train | Next release train |

A ticket open beyond twice its resolution target is escalated automatically
under `escalation-procedure.md`.

## Uptime commitment

### How uptime is measured

Uptime is measured monthly, as a percentage of minutes in the calendar month in
which the core API responded successfully, excluding announced maintenance
windows.

### Commitment by tier

| Tier | Monthly uptime commitment | Maximum announced maintenance |
|---|---|---|
| starter | 99.5 percent | 8 hours per month |
| growth | 99.9 percent | 4 hours per month |
| enterprise | 99.95 percent | 2 hours per month, outside customer business hours |

Maintenance is announced at least 5 business days in advance. Emergency
maintenance for a security fix may be announced with 24 hours' notice and does
not count against the uptime commitment.

## Service credits

When monthly uptime falls below the tier commitment, the customer may claim a
service credit against the following month's invoice.

### Credit schedule

| Measured monthly uptime | Credit as percentage of that month's fee |
|---|---|
| Below the tier commitment but 99.0 percent or above | 5 percent |
| 95.0 percent to 98.99 percent | 10 percent |
| Below 95.0 percent | 25 percent |

### Credit rules

Rules that are frequently asked about:

- Credits must be claimed in writing within **30 calendar days** of the end of
  the affected month. Unclaimed credits expire.
- Credits are applied to a future invoice. They are not paid in cash. A customer
  with no future invoice may request a cash refund under `refund-policy.md`,
  which requires VP Finance approval regardless of amount.
- Total credits in any single month are capped at 25 percent of that month's
  fee, and at 50 percent of annual fees across a contract year.
- Nothing is compensated twice. An incident already credited here cannot also be
  refunded.

## CSAT and quality measurement

Every resolved ticket triggers a satisfaction survey on a **1 to 5** scale.
Unrated tickets are recorded as unrated, never as zero, and a customer with no
rated ticket has no CSAT rather than a bad one. The support quality bar is a
rolling mean CSAT of 4.0 or above per support team.

An account whose mean CSAT falls below **3.0** trips a churn risk driver worth
15 points and pulls in the low-satisfaction intervention in `churn-playbook.md`.
Support does not own that intervention, but is expected to supply the ticket
history for it within 2 business days of the request.

## Entitlement changes

A tier upgrade takes effect immediately on signature; the new SLA applies to
tickets opened from that moment, not retroactively to open ones. A tier
downgrade takes effect at the start of the next billing cycle, as described in
`renewal-process.md`, and open tickets keep the SLA they were opened under until
they are closed.

## Exclusions

The uptime commitment does not cover failures caused by the customer's own
network, by third-party integrations we do not host, by usage that exceeds the
contracted rate limits, or by a beta feature explicitly labelled as such. The
first response and resolution targets in this document apply regardless of
cause; only credit eligibility is affected by these exclusions.
