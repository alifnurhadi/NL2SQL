# Security FAQ

Owner: Security and Compliance. Reviewed twice yearly. Last review: FQ1 FY2026.

## Summary

The answers we give customers and prospects about certifications, encryption,
data residency, retention, access control, incident notification and
sub-processors. Written so an account executive can answer without waiting for
Security. Anything not answered here goes to security@ and is answered within
the questionnaire turnaround below. Entitlements differ by plan tier —
**starter**, **growth**, **enterprise** — and the differences are stated
explicitly rather than left to negotiation.

## Certifications and audits

### What certifications do you hold?

SOC 2 Type II, audited annually, and ISO/IEC 27001:2022. The SOC 2 report covers
the security, availability and confidentiality trust services criteria.

### Can we see the report?

Yes, under a mutual NDA. The current SOC 2 Type II report and the ISO
certificate are released within **5 business days** of a signed NDA. The report
covers a rolling 12-month observation window.

### Do you run penetration tests?

Annually, by an independent third party, plus a targeted test after any change
to the authentication or tenancy boundary. An executive summary is available to
growth and enterprise customers under NDA. Raw findings are not shared.

### How fast do you fix what the tests find?

| Severity | Remediation target |
|---|---|
| Critical | 7 calendar days |
| High | 30 calendar days |
| Medium | 90 calendar days |
| Low | 180 calendar days |

Targets are measured from triage confirmation, and open criticals are reported
to the executive team weekly until closed.

## Data protection

### How is data encrypted?

In transit with TLS 1.3, with TLS 1.2 accepted only for named legacy integration
endpoints. At rest with AES-256. Keys are managed in a hosted KMS, rotated
annually, and no customer data is stored on unencrypted media at any point.

### Where is our data stored?

In one of two regions: `us-east` or `eu-west`. Starter and growth customers are
provisioned in the region nearest their billing address. Enterprise customers
may pin a region contractually, and once pinned, data does not leave it except
for the aggregated, non-identifying telemetry described below.

### What telemetry leaves our region?

Service health counters only: request volumes, error rates, latency percentiles.
No customer content, no personal data, no identifiers that resolve to a natural
person.

### How long do you retain data?

| Data class | Retention |
|---|---|
| Product usage events | 48 months |
| Support tickets and attachments | 48 months |
| Invoices and payment records | 7 years, as required for financial records |
| Application audit logs, starter | 90 days |
| Application audit logs, growth | 12 months |
| Application audit logs, enterprise | 24 months |
| Backups | 35 days, rolling |

### What happens to our data when we leave?

An export is available for **30 calendar days** after contract termination.
After that window, production data is deleted within a further 30 calendar days
and purged from backups as the rolling 35-day cycle turns over, so the outside
figure is 65 days from the export deadline. Financial records are retained for
the 7-year period above regardless of termination, because we are required to
keep them.

## Access control

### What authentication do you support?

Password with mandatory MFA on every tier. SAML 2.0 single sign-on on growth and
enterprise. SCIM user provisioning and de-provisioning on enterprise only.

### Can we enforce our own session policy?

Enterprise customers can set session lifetime between 15 minutes and 12 hours.
Starter and growth use the default of 8 hours.

### Who at your company can see our data?

A named on-call engineering group, under just-in-time access that expires after
**4 hours** and requires a ticket reference. Every access is logged, and the log
is available to enterprise customers on request within 5 business days. Support
staff see ticket content and account metadata, never raw customer records,
unless the customer grants access in writing for a specific investigation.

## Incidents

### How quickly are we told about a breach?

Affected customers are notified within **72 hours** of the incident being
confirmed as a personal data breach, and the notification names what was
affected, what we know, and what we are doing. Regulatory notification follows
the same 72-hour clock under GDPR Article 33.

### What about an outage that is not a security incident?

That is handled under `sla-tiers.md`, with service credits of 5, 10 or 25
percent of the month's fee depending on measured uptime, and under
`escalation-procedure.md` for the communication cadence. A security incident and
an availability incident are tracked separately even when they share a root
cause.

### Do you publish postmortems?

For every Sev-1, within 5 business days of closure, per
`escalation-procedure.md`. Security postmortems are shared with affected
customers only, not published.

## Sub-processors and legal

### Do you use sub-processors?

Yes, and the current list is published. Customers are notified **30 calendar
days** before a new sub-processor is added, and an enterprise customer may
object in writing during that window.

### Do you sign a DPA?

Yes, including standard contractual clauses for transfers out of the EEA. The
DPA is countersigned within 5 business days of receipt.

### Do you train models on our data?

No. Customer content is not used to train shared models. Any per-customer model
feature runs on that customer's data only and is deleted with the rest of their
data on termination.

## Questionnaires and reviews

| Request type | Turnaround |
|---|---|
| Standard security questionnaire, enterprise | 5 business days |
| Standard security questionnaire, other tiers | 10 business days |
| Custom questionnaire over 200 questions | 15 business days |
| Annual vendor review pack | 10 business days |

Send everything to security@. Questionnaires sent directly to an account
executive are forwarded, and the clock starts on forwarding, not on the original
send date.
