# docs/

`corpus/` holds the eight internal revenue-ops policy documents that the RAG
side of InsightLayer retrieves over. They deliberately contain information that
is **not** in the warehouse — approval ladders, SLA entitlements, escalation
mechanics — so that hybrid questions genuinely require both the SQL engine and
the retriever.

| Document | Covers |
|---|---|
| `refund-policy.md` | Refund windows, approval thresholds, processing times, reason codes |
| `sla-tiers.md` | Support coverage, response and resolution targets, uptime, service credits |
| `discount-approval-matrix.md` | Discount ladder, term caps, deal desk, margin floor |
| `churn-playbook.md` | Risk bands and the prescribed intervention per `churn_risk_score` driver |
| `data-dictionary.md` | Prose companion to the semantic catalog: MRR, ARR, churn scoring, fiscal calendar |
| `security-faq.md` | Certifications, encryption, residency, retention, incident notification |
| `escalation-procedure.md` | Severity ladder, triggers, response times, communication cadence |
| `renewal-process.md` | Renewal timeline, auto-renewal notice, uplift, health gate |

Every figure in these documents is cross-checked to agree with
`warehouse/models/marts/schema.yml` and with the other documents, with one
exception described below.

## Known, deliberate inconsistency

There is exactly **one** planted contradiction in the corpus, and it is there on
purpose. It gives the retrieval layer something real to be judged on: a system
that cites both sources and flags the disagreement is doing better than one that
silently picks a side.

| Document | Claim |
|---|---|
| `refund-policy.md` | An approved refund is paid within **10 business days**, and that figure is explicitly stated to be the same for refunds attached to a support escalation |
| `escalation-procedure.md` | A refund approved as part of an escalation is issued within **7 business days** of approval, ahead of the standard queue |

Both documents describe the same quantity — the time to pay an approved,
escalation-linked refund — and they disagree. Nothing else in the corpus
conflicts; every other threshold, dollar figure, day count and tier name is
consistent across all eight files.
