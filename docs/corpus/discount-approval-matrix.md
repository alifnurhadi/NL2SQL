# Discount Approval Matrix

Owner: Revenue Operations. Reviewed quarterly. Last review: FQ2 FY2026.

## Summary

Who may approve what discount, and under what conditions. Discount is always
expressed as a percentage off the published monthly list price of the product,
never off a previously discounted price. All amounts are in **USD**. The matrix
applies identically to new business, expansion, and renewal — including
retention discounts offered under `churn-playbook.md`. There is no separate,
looser ladder for saves.

## Approval threshold by discount percentage

| Discount off list | Approver | Turnaround |
|---|---|---|
| 0 to 10 percent | Account Executive (self-approve) | Immediate |
| 10.01 to 20 percent | Regional Sales Manager | 2 business days |
| 20.01 to 30 percent | VP Sales | 2 business days |
| 30.01 to 40 percent | VP Sales and VP Finance jointly | 3 business days |
| Above 40 percent | CEO, with a written business case | 5 business days |

Turnaround is measured from a complete request. A request is complete when it
names the account, the products, the term length, the requested percentage, the
resulting ARR, and the commercial justification. Incomplete requests are
returned, and the clock restarts.

### Deal desk

Any deal whose annual recurring revenue exceeds **USD 250,000** goes to the deal
desk regardless of discount percentage, including a zero-discount deal. The deal
desk meets **Wednesdays at 15:00 UTC**. Papers are due 24 hours before the
meeting. Renewals above that ARR threshold follow the same route, as noted in
`renewal-process.md`.

## Term-based discount caps

Longer commitments earn deeper discounts, but each term length has a hard
ceiling. A request above the ceiling requires the CEO regardless of what the
percentage ladder above would otherwise allow.

| Contract term | Maximum discount |
|---|---|
| Monthly, no commitment | 0 percent |
| 12 months | 15 percent |
| 24 months | 25 percent |
| 36 months | 35 percent |

Terms longer than 36 months are not offered. A customer asking for one is
offered 36 months with a renewal option instead.

## Discount by plan tier

| Tier | Typical approved range | Notes |
|---|---|---|
| starter | 0 to 10 percent | Self-serve pricing; discounting is rare and discouraged |
| growth | 0 to 20 percent | The volume band; most requests land here |
| enterprise | 0 to 35 percent | Nearly always paired with a 24 or 36 month term |

## Margin floor

No deal may be signed below a **55 percent** gross margin without written VP
Finance approval, independent of where it sits on the percentage ladder. Deals
with heavy professional services attached breach this floor more often than
software-only deals, so services must be priced separately on the quote rather
than folded into the subscription line.

## Non-standard commercial terms

The following require approval one level above whatever the discount percentage
alone would demand:

- Payment terms beyond net 45.
- A price hold beyond 12 months.
- Any cap on the renewal uplift, which is otherwise **5 percent** per year as
  described in `renewal-process.md`.
- Termination for convenience with fewer than 90 days' notice.
- A custom SLA that differs from the tier entitlements in `sla-tiers.md`. These
  are approved by the VP of Support in addition to the commercial approver,
  because Support carries the operational cost.

## Stacking rules

Discounts do not stack. Where more than one applies, the customer receives the
single largest one, not the sum.

- A term discount and a volume discount are one discount, evaluated together
  against the cap for the term.
- A promotional discount and a retention discount cannot both apply to the same
  subscription line.
- A retention discount replaces any existing discount on the line; it is not
  added to it. This is the most common error in submitted quotes.

## Retention and renewal discounts

Customer Success may propose a retention discount, and the ladder above applies
unchanged. A Customer Success Manager holds the same authority as an Account
Executive, which is up to **10 percent**. Two conditions from
`churn-playbook.md` carry over and are worth restating, because quotes are
regularly submitted in breach of them:

1. No retention discount may be offered to an account with an unresolved overdue
   balance. Billing must confirm the balance is settled, formally disputed, or
   written off first.
2. A mid-term retention discount does not alter the renewal uplift. The uplift
   stays at 5 percent unless the VP of Sales waives it in writing.

## Approval hygiene

- Approvals are recorded in the CRM opportunity, not in email or chat. An
  approval that exists only in a message thread does not exist.
- No approver may approve their own deal or a deal on an account they personally
  own. Where the owner and the approver are the same person, approval moves one
  level up. This mirrors the rule in `refund-policy.md`.
- Approval expires after **30 calendar days**. A quote signed after expiry needs
  re-approval at the same level.
- Splitting one commercial arrangement into several quotes to stay under a
  threshold is a policy violation and is treated as such, not as a paperwork
  error.

## Reporting

Revenue Operations publishes a discount report on the fifth business day of each
month covering: mean discount by tier, mean discount by term, the count of deals
above 30 percent, and every exception approved by the CEO. Discount depth is
reviewed against the fiscal quarter, which starts on 1 February for FQ1, per
`data-dictionary.md`.

Any deal signed with a discount not recorded against an approval in the CRM is
listed by name in that report and reviewed by the VP of Finance.
