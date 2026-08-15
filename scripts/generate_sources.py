"""Generate eight raw CSV source tables for the InsightLayer warehouse.

The output deliberately looks like an imperfect operational system: duplicate keys,
inconsistent casing, nulls, mixed date formats, orphan foreign keys and non-positive
amounts. Those defects are what the dbt staging layer exists to fix.

Real signal is planted alongside the noise. A cohort of customers has declining
usage, rising ticket volume and overdue invoices, so mart_customer_health has
something true to find.

Everything is driven by a single seeded RNG. Two runs produce byte-identical files.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
from faker import Faker

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "data" / "raw"

SEED = 42

RANGE_START = date(2023, 1, 1)
RANGE_END = date(2026, 8, 1)
# Fixed rather than date.today(): "the last 90 days" has to mean the same thing on
# every run, or the churn cohort stops being reproducible.
AS_OF = RANGE_END

N_CUSTOMERS = 800
N_PRODUCTS = 12
N_SALES_REPS = 25
N_SUBSCRIPTIONS = 1_100
N_INVOICES = 14_000
N_PAYMENTS = 12_500
N_USAGE_EVENTS = 180_000
N_SUPPORT_TICKETS = 4_200

N_CHURN_RISK = 60

# Share of multi-subscription customers who change plan tier partway through their
# history. Without this the warehouse has no tier history and dim_customer's SCD-2
# treatment is vacuous: every customer would collapse to a single current row.
TIER_CHANGE_SHARE = 0.30
# Odds a tier change is an upgrade rather than a downgrade.
UPGRADE_SHARE = 0.75

DUPLICATE_RATE = 0.03
MESSY_RATE = 0.15
NULL_RATE = 0.08
ALT_DATE_RATE = 0.10
ORPHAN_RATE = 0.01
BAD_AMOUNT_RATE = 0.02

PLAN_TIERS = ["starter", "growth", "enterprise"]
MRR_BANDS = {
    "starter": (50, 500),
    "growth": (500, 3_000),
    "enterprise": (3_000, 25_000),
}
TIER_WEIGHTS = [0.45, 0.38, 0.17]

INDUSTRIES = [
    "Software",
    "Financial Services",
    "Healthcare",
    "Retail",
    "Manufacturing",
    "Logistics",
    "Education",
    "Media",
    "Telecommunications",
    "Energy",
]
REGIONS = ["NAMER", "EMEA", "APAC", "LATAM"]
COUNTRIES = {
    "NAMER": ["United States", "Canada"],
    "EMEA": ["United Kingdom", "Germany", "France", "Netherlands", "Spain"],
    "APAC": ["Australia", "Singapore", "Japan", "India"],
    "LATAM": ["Brazil", "Mexico", "Argentina"],
}

PRODUCT_LINES = ["Platform", "Analytics", "Automation", "Support"]
EVENT_TYPES = ["login", "query_run", "dashboard_view", "export", "api_call"]
TICKET_PRIORITIES = ["low", "medium", "high", "urgent"]
TICKET_CATEGORIES = ["billing", "bug", "how_to", "outage", "feature_request", "onboarding"]
PAYMENT_METHODS = ["card", "ach", "wire", "check"]
CURRENCIES = ["USD", "EUR", "GBP"]

rng = random.Random(SEED)
fake = Faker("en_US")
fake.seed_instance(SEED)

# Plan-tier history is planted by a post-pass on records the main stream has already
# produced. It draws from its own generator so it consumes nothing from `rng`, which
# keeps every other column and every downstream defect rate byte-identical.
tier_rng = random.Random(SEED + 1)


# --- defect helpers ---------------------------------------------------------


def messy_case(value: str, source: random.Random = rng) -> str:
    """Return a casing or whitespace variant of a clean value."""
    variant = source.randrange(5)
    if variant == 0:
        return value.upper()
    if variant == 1:
        return value.lower()
    if variant == 2:
        return f" {value} "
    if variant == 3:
        return f"{value}  "
    return value.title()


def maybe_messy(value: str, source: random.Random = rng) -> str:
    return messy_case(value, source) if source.random() < MESSY_RATE else value


def tier_messy(value: str) -> str:
    """maybe_messy for the tier post-pass, so it never draws from the main stream."""
    return maybe_messy(value, tier_rng)


def maybe_null(value: object) -> object:
    return None if rng.random() < NULL_RATE else value


def random_date(start: date, end: date) -> date:
    span = (end - start).days
    return start + timedelta(days=rng.randrange(span + 1))


def iso(value: date) -> str:
    return value.isoformat()


def iso_ts(value: date, hour: int | None = None) -> str:
    h = rng.randrange(6, 22) if hour is None else hour
    stamp = datetime(value.year, value.month, value.day, h, rng.randrange(60), rng.randrange(60))
    return stamp.strftime("%Y-%m-%d %H:%M:%S")


# No record may claim it was updated after the data range ends. A CDC feed with
# future-dated updated_at breaks SCD-2 validity windows and falls outside dim_date.
UPDATED_AT_CEILING = datetime(RANGE_END.year, RANGE_END.month, RANGE_END.day, 23, 59, 59)


def updated_timestamp(anchor: date, max_days: int) -> datetime:
    """A plausible last-updated time after anchor, capped inside the data range.

    Capped a day short of the ceiling so a later duplicate version still has room.
    """
    stamp = datetime(
        anchor.year,
        anchor.month,
        anchor.day,
        rng.randrange(6, 22),
        rng.randrange(60),
        rng.randrange(60),
    ) + timedelta(days=rng.randrange(1, max_days))
    floor = datetime(anchor.year, anchor.month, anchor.day)
    return max(min(stamp, UPDATED_AT_CEILING - timedelta(days=1)), floor)


def later_timestamp(base: datetime) -> datetime:
    """A strictly later version stamp for a duplicate row, still inside the range."""
    span = int((UPDATED_AT_CEILING - base).total_seconds())
    if span < 120:
        return base + timedelta(seconds=1)
    return base + timedelta(seconds=rng.randrange(60, span))


def alt_format_date(value: date) -> str:
    """DD/MM/YYYY, the format a second upstream system happens to emit."""
    return value.strftime("%d/%m/%Y")


def non_positive_amount(amount: float) -> float:
    """A zero or negative amount, as produced by credit notes and posting errors."""
    return 0.0 if rng.random() < 0.35 else -round(amount, 2)


def allocate(total: int, buckets: int) -> list[int]:
    """Split total across buckets with random weights, summing to exactly total."""
    weights = [rng.uniform(0.4, 1.6) for _ in range(buckets)]
    scale = total / sum(weights)
    exact = [w * scale for w in weights]
    counts = [int(value) for value in exact]

    shortfall = total - sum(counts)
    order = sorted(range(buckets), key=lambda i: exact[i] - counts[i], reverse=True)
    for i in range(shortfall):
        counts[order[i % buckets]] += 1
    return counts


# --- generators -------------------------------------------------------------


def generate_products() -> pl.DataFrame:
    rows = []
    for i in range(N_PRODUCTS):
        line = PRODUCT_LINES[i % len(PRODUCT_LINES)]
        rows.append(
            {
                "product_id": f"P{i + 1:03d}",
                "product_name": f"{line} {['Core', 'Pro', 'Max'][i // len(PRODUCT_LINES)]}",
                "product_line": line,
                "list_price_monthly": round(rng.uniform(80, 4_500), 2),
            }
        )
    return pl.DataFrame(rows)


def generate_sales_reps() -> pl.DataFrame:
    rows = []
    for i in range(N_SALES_REPS):
        rows.append(
            {
                "rep_id": f"R{i + 1:03d}",
                "rep_name": fake.name(),
                "region": rng.choice(REGIONS),
                "hire_date": iso(random_date(date(2019, 1, 1), date(2025, 6, 30))),
            }
        )
    return pl.DataFrame(rows)


CUSTOMER_SCHEMA = {
    "customer_id": pl.Utf8,
    "customer_name": pl.Utf8,
    "industry": pl.Utf8,
    "region": pl.Utf8,
    "country": pl.Utf8,
    "employee_count": pl.Int64,
    "signup_date": pl.Utf8,
    "plan_tier": pl.Utf8,
    "account_manager_id": pl.Utf8,
    "updated_at": pl.Utf8,
}

SUBSCRIPTION_SCHEMA = {
    "subscription_id": pl.Utf8,
    "customer_id": pl.Utf8,
    "product_id": pl.Utf8,
    "plan_tier": pl.Utf8,
    "seats": pl.Int64,
    "mrr": pl.Float64,
    "start_date": pl.Utf8,
    "end_date": pl.Utf8,
    "status": pl.Utf8,
    "updated_at": pl.Utf8,
}


def to_frame(rows: list[dict], schema: dict) -> pl.DataFrame:
    """Build a frame from emitted rows, dropping the private underscore fields."""
    return pl.DataFrame(
        [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows],
        schema=schema,
    )


def generate_customers() -> tuple[list[dict], list[dict], set[str]]:
    """Return the emitted customer rows, the clean records, and the churn-risk cohort."""
    records: list[dict] = []
    for i in range(N_CUSTOMERS):
        region = rng.choice(REGIONS)
        country = rng.choice(COUNTRIES[region])
        tier = rng.choices(PLAN_TIERS, weights=TIER_WEIGHTS, k=1)[0]
        signup = random_date(RANGE_START, date(2026, 5, 1))

        records.append(
            {
                "customer_id": f"C{i + 1:05d}",
                "customer_name": maybe_messy(fake.company()),
                "industry": maybe_null(rng.choice(INDUSTRIES)),
                "region": maybe_null(maybe_messy(region)),
                "country": maybe_messy(country),
                "employee_count": rng.choice([12, 45, 90, 180, 400, 900, 2_400, 7_500]),
                "signup_date": iso(signup),
                "plan_tier": maybe_messy(tier),
                "account_manager_id": f"R{rng.randrange(1, N_SALES_REPS + 1):03d}",
                "updated_at": updated_timestamp(signup, 400).strftime("%Y-%m-%d %H:%M:%S"),
                # Not written to CSV: the clean values later stages need.
                "_clean_region": region,
                "_clean_tier": tier,
                "_signup": signup,
            }
        )

    # The churn cohort is chosen from customers with enough history to show a trend.
    eligible = [r for r in records if (AS_OF - r["_signup"]).days > 240]
    churn_ids = set(r["customer_id"] for r in rng.sample(eligible, N_CHURN_RISK))

    # Duplicate keys differing only in updated_at, as an upstream CDC feed would emit.
    n_dupes = int(N_CUSTOMERS * DUPLICATE_RATE)
    rows = [dict(r) for r in records]
    for source in rng.sample(records, n_dupes):
        dupe = dict(source)
        base = datetime.strptime(source["updated_at"], "%Y-%m-%d %H:%M:%S")
        dupe["updated_at"] = later_timestamp(base).strftime("%Y-%m-%d %H:%M:%S")
        rows.append(dupe)

    rng.shuffle(rows)
    return rows, records, churn_ids


def generate_subscriptions(customers: list[dict]) -> tuple[list[dict], list[dict]]:
    records: list[dict] = []
    for i in range(N_SUBSCRIPTIONS):
        customer = customers[rng.randrange(len(customers))]
        tier = customer["_clean_tier"]
        low, high = MRR_BANDS[tier]
        start = random_date(customer["_signup"], RANGE_END)

        churned = rng.random() < 0.18
        end = random_date(start, RANGE_END) if churned else None
        status = "churned" if churned else rng.choices(["active", "paused"], [0.94, 0.06])[0]

        records.append(
            {
                "subscription_id": f"S{i + 1:05d}",
                "customer_id": customer["customer_id"],
                "product_id": f"P{rng.randrange(1, N_PRODUCTS + 1):03d}",
                "plan_tier": maybe_messy(tier),
                "seats": rng.choice([5, 10, 25, 50, 100, 250, 500]),
                "mrr": round(rng.uniform(low, high), 2),
                "start_date": iso(start),
                "end_date": iso(end) if end else None,
                "status": status,
                "updated_at": updated_timestamp(start, 200).strftime("%Y-%m-%d %H:%M:%S"),
                "_customer": customer,
                "_start": start,
            }
        )

    n_dupes = int(N_SUBSCRIPTIONS * DUPLICATE_RATE)
    rows = [dict(r) for r in records]
    for source in rng.sample(records, n_dupes):
        dupe = dict(source)
        base = datetime.strptime(source["updated_at"], "%Y-%m-%d %H:%M:%S")
        dupe["updated_at"] = later_timestamp(base).strftime("%Y-%m-%d %H:%M:%S")
        rows.append(dupe)

    rng.shuffle(rows)
    return rows, records


def apply_tier_changes(
    customer_rows: list[dict],
    customer_records: list[dict],
    subscription_rows: list[dict],
    subscription_records: list[dict],
) -> int:
    """Plant plan-tier history on a share of multi-subscription customers.

    A customer who upgrades keeps their original tier on the subscriptions that
    predate the change and carries the new tier from the change date onward. The
    customer snapshot in customers.csv, being current state, moves to the new tier.

    Runs after the main stream has emitted every record and draws only from
    `tier_rng`, so no other column in any table shifts. Returns the number of
    customers given a tier change.
    """
    subs_by_customer: dict[str, list[dict]] = {}
    for sub in subscription_records:
        subs_by_customer.setdefault(sub["customer_id"], []).append(sub)

    # A change needs a strictly later start date to land on, otherwise two tiers
    # would take effect the same day and the SCD-2 validity window would be empty.
    eligible = sorted(
        customer_id
        for customer_id, subs in subs_by_customer.items()
        if len({sub["_start"] for sub in subs}) > 1
    )
    changed = set(tier_rng.sample(eligible, int(len(eligible) * TIER_CHANGE_SHARE)))

    customer_rows_by_id: dict[str, list[dict]] = {}
    for row in customer_rows:
        customer_rows_by_id.setdefault(row["customer_id"], []).append(row)

    sub_rows_by_id: dict[str, list[dict]] = {}
    for row in subscription_rows:
        sub_rows_by_id.setdefault(row["subscription_id"], []).append(row)

    for customer_id in sorted(changed):
        subs = sorted(subs_by_customer[customer_id], key=lambda s: s["_start"])
        old_tier = subs[0]["_customer"]["_clean_tier"]

        # Cut at a boundary where the start date genuinely advances.
        boundaries = [i for i in range(1, len(subs)) if subs[i]["_start"] > subs[i - 1]["_start"]]
        cut = tier_rng.choice(boundaries)

        rank = PLAN_TIERS.index(old_tier)
        upgrade = tier_rng.random() < UPGRADE_SHARE
        if rank == len(PLAN_TIERS) - 1:
            upgrade = False
        elif rank == 0:
            upgrade = True
        new_tier = PLAN_TIERS[rank + 1] if upgrade else PLAN_TIERS[rank - 1]

        low, high = MRR_BANDS[new_tier]
        for sub in subs[cut:]:
            sub["plan_tier"] = tier_messy(new_tier)
            sub["mrr"] = round(tier_rng.uniform(low, high), 2)
            for row in sub_rows_by_id[sub["subscription_id"]]:
                row["plan_tier"] = sub["plan_tier"]
                row["mrr"] = sub["mrr"]

        customer = subs[0]["_customer"]
        customer["_clean_tier"] = new_tier
        customer["plan_tier"] = tier_messy(new_tier)
        for row in customer_rows_by_id[customer_id]:
            row["plan_tier"] = customer["plan_tier"]

    return len(changed)


def generate_invoices(
    subscriptions: list[dict], churn_ids: set[str]
) -> tuple[pl.DataFrame, list[dict]]:
    records: list[dict] = []
    for i in range(N_INVOICES):
        sub = subscriptions[rng.randrange(len(subscriptions))]
        customer_id = sub["customer_id"]
        is_churn = customer_id in churn_ids

        # Most invoices are old enough to have settled. Only a minority are billed
        # inside the last payment term and therefore still legitimately open.
        settled_cutoff = AS_OF - timedelta(days=40)
        if rng.random() < 0.94 and sub["_start"] < settled_cutoff:
            invoice_date = random_date(sub["_start"], settled_cutoff)
        else:
            invoice_date = random_date(max(sub["_start"], settled_cutoff), RANGE_END)

        due_date = invoice_date + timedelta(days=30)
        amount = round(sub["mrr"] * rng.uniform(0.9, 1.15), 2)

        if rng.random() < BAD_AMOUNT_RATE:
            amount = non_positive_amount(amount)

        # Orphan foreign key: an invoice for a customer that is not in customers.csv.
        if rng.random() < ORPHAN_RATE:
            customer_id = f"C9{rng.randrange(1000, 9999):04d}"
            is_churn = False

        overdue = due_date < AS_OF and (rng.random() < (0.55 if is_churn else 0.06))
        if overdue:
            status = "overdue"
        elif due_date >= AS_OF:
            status = "open"
        else:
            status = rng.choices(["paid", "open"], [0.98, 0.02])[0]

        records.append(
            {
                "invoice_id": f"INV{i + 1:06d}",
                "customer_id": customer_id,
                "subscription_id": sub["subscription_id"],
                "invoice_date": (
                    alt_format_date(invoice_date)
                    if rng.random() < ALT_DATE_RATE
                    else iso(invoice_date)
                ),
                "due_date": iso(due_date),
                "amount": amount,
                "currency": rng.choices(CURRENCIES, [0.82, 0.11, 0.07])[0],
                "status": status,
                "_invoice_date": invoice_date,
                "_amount": amount,
                "_status": status,
            }
        )

    frame = pl.DataFrame(
        [{k: v for k, v in row.items() if not k.startswith("_")} for row in records],
        schema={
            "invoice_id": pl.Utf8,
            "customer_id": pl.Utf8,
            "subscription_id": pl.Utf8,
            "invoice_date": pl.Utf8,
            "due_date": pl.Utf8,
            "amount": pl.Float64,
            "currency": pl.Utf8,
            "status": pl.Utf8,
        },
    )
    return frame, records


def generate_payments(invoices: list[dict]) -> pl.DataFrame:
    # Only paid invoices get a payment, so overdue balances stay genuinely unpaid.
    payable = [inv for inv in invoices if inv["_status"] == "paid" and inv["_amount"] > 0]
    rng.shuffle(payable)

    if len(payable) >= N_PAYMENTS:
        settlements = [(inv, 1.0) for inv in payable[:N_PAYMENTS]]
    else:
        # Short of the target, so some invoices settle in two instalments. A real
        # payments table has these; it also keeps invoice_id non-unique, which the
        # staging layer has to handle when it aggregates payments per invoice.
        settlements = [(inv, 1.0) for inv in payable]
        for inv in rng.sample(payable, N_PAYMENTS - len(payable)):
            settlements.append((inv, 0.5))

    rng.shuffle(settlements)

    rows = []
    for i, (inv, share) in enumerate(settlements):
        amount = inv["_amount"] * share
        if rng.random() < BAD_AMOUNT_RATE:
            amount = non_positive_amount(amount)

        paid_date = inv["_invoice_date"] + timedelta(days=rng.randrange(1, 45))
        rows.append(
            {
                "payment_id": f"PAY{i + 1:06d}",
                "invoice_id": inv["invoice_id"],
                "paid_date": iso(min(paid_date, RANGE_END)),
                "amount": round(amount, 2),
                "method": rng.choices(PAYMENT_METHODS, [0.58, 0.24, 0.13, 0.05])[0],
            }
        )

    return pl.DataFrame(
        rows,
        schema={
            "payment_id": pl.Utf8,
            "invoice_id": pl.Utf8,
            "paid_date": pl.Utf8,
            "amount": pl.Float64,
            "method": pl.Utf8,
        },
    )


def generate_usage_events(customers: list[dict], churn_ids: set[str]) -> pl.DataFrame:
    counts = allocate(N_USAGE_EVENTS, len(customers))

    rows = []
    event_no = 0
    for customer, n_events in zip(customers, counts, strict=True):
        window_start = max(customer["_signup"], RANGE_START)
        window_days = max((AS_OF - window_start).days, 1)
        is_churn = customer["customer_id"] in churn_ids

        # Bucket the window into last 30 days, days 31-90, and everything older.
        # Uniform weights give a flat trend; the churn cohort gets its recent
        # buckets suppressed, which is what usage_trend_30d and 90d will detect.
        last_30 = min(30, window_days)
        mid_60 = max(min(90, window_days) - last_30, 0)
        older = max(window_days - last_30 - mid_60, 0)

        weights = [float(last_30), float(mid_60), float(older)]
        if is_churn:
            weights = [weights[0] * 0.10, weights[1] * 0.35, weights[2]]
        if sum(weights) == 0:
            weights = [1.0, 0.0, 0.0]

        for _ in range(n_events):
            bucket = rng.choices([0, 1, 2], weights=weights, k=1)[0]
            if bucket == 0:
                offset = rng.randrange(0, max(last_30, 1))
            elif bucket == 1:
                offset = last_30 + rng.randrange(0, max(mid_60, 1))
            else:
                offset = last_30 + mid_60 + rng.randrange(0, max(older, 1))

            event_no += 1
            rows.append(
                {
                    "event_id": f"EVT{event_no:07d}",
                    "customer_id": customer["customer_id"],
                    "event_date": iso(AS_OF - timedelta(days=min(offset, window_days))),
                    "event_type": rng.choices(EVENT_TYPES, [0.30, 0.26, 0.22, 0.10, 0.12])[0],
                    "event_count": rng.randrange(1, 40),
                }
            )

    rng.shuffle(rows)
    return pl.DataFrame(
        rows,
        schema={
            "event_id": pl.Utf8,
            "customer_id": pl.Utf8,
            "event_date": pl.Utf8,
            "event_type": pl.Utf8,
            "event_count": pl.Int64,
        },
    )


def generate_support_tickets(customers: list[dict], churn_ids: set[str]) -> pl.DataFrame:
    # Churn-risk accounts open disproportionately more tickets, and open them recently.
    weights = [6.0 if c["customer_id"] in churn_ids else 1.0 for c in customers]
    counts = [0] * len(customers)
    for _ in range(N_SUPPORT_TICKETS):
        counts[rng.choices(range(len(customers)), weights=weights, k=1)[0]] += 1

    rows = []
    ticket_no = 0
    for customer, n_tickets in zip(customers, counts, strict=True):
        is_churn = customer["customer_id"] in churn_ids
        window_start = max(customer["_signup"], RANGE_START)

        for _ in range(n_tickets):
            if is_churn and rng.random() < 0.60:
                opened = random_date(max(window_start, AS_OF - timedelta(days=90)), AS_OF)
            else:
                opened = random_date(window_start, AS_OF)

            # Churn-risk tickets skew severe and resolve slowly, or not at all.
            if is_churn:
                priority = rng.choices(TICKET_PRIORITIES, [0.10, 0.25, 0.40, 0.25])[0]
                resolve_hours = None if rng.random() < 0.35 else rng.randrange(6, 260)
            else:
                priority = rng.choices(TICKET_PRIORITIES, [0.34, 0.40, 0.20, 0.06])[0]
                resolve_hours = None if rng.random() < 0.08 else rng.randrange(1, 72)

            ticket_no += 1
            score = (
                rng.choices([1, 2, 3, 4, 5], [0.30, 0.28, 0.22, 0.14, 0.06])[0]
                if is_churn
                else rng.choices([1, 2, 3, 4, 5], [0.04, 0.08, 0.18, 0.36, 0.34])[0]
            )

            # The resolution offset must run from the opened timestamp, not from
            # midnight of the opened date. iso_ts assigns a time of day between
            # 06:00 and 21:59, so offsetting the bare date instead resolved a
            # quarter of all tickets before they were opened.
            opened_at = iso_ts(opened)
            resolved_at = (
                None
                if resolve_hours is None
                else (
                    datetime.strptime(opened_at, "%Y-%m-%d %H:%M:%S")
                    + timedelta(hours=resolve_hours)
                ).strftime("%Y-%m-%d %H:%M:%S")
            )

            rows.append(
                {
                    "ticket_id": f"TKT{ticket_no:06d}",
                    "customer_id": customer["customer_id"],
                    "opened_at": opened_at,
                    "resolved_at": resolved_at,
                    "priority": priority,
                    "category": rng.choice(TICKET_CATEGORIES),
                    "satisfaction_score": maybe_null(score),
                }
            )

    rng.shuffle(rows)
    return pl.DataFrame(
        rows,
        schema={
            "ticket_id": pl.Utf8,
            "customer_id": pl.Utf8,
            "opened_at": pl.Utf8,
            "resolved_at": pl.Utf8,
            "priority": pl.Utf8,
            "category": pl.Utf8,
            "satisfaction_score": pl.Int64,
        },
    )


# --- entrypoint -------------------------------------------------------------


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    products = generate_products()
    sales_reps = generate_sales_reps()
    customer_rows, customer_records, churn_ids = generate_customers()
    subscription_rows, subscription_records = generate_subscriptions(customer_records)

    # Before invoices, so billed amounts follow the tier a subscription ended up on.
    n_tier_changes = apply_tier_changes(
        customer_rows, customer_records, subscription_rows, subscription_records
    )
    customers_df = to_frame(customer_rows, CUSTOMER_SCHEMA)
    subscriptions_df = to_frame(subscription_rows, SUBSCRIPTION_SCHEMA)

    invoices_df, invoice_records = generate_invoices(subscription_records, churn_ids)
    payments_df = generate_payments(invoice_records)
    usage_df = generate_usage_events(customer_records, churn_ids)
    tickets_df = generate_support_tickets(customer_records, churn_ids)

    outputs = {
        "customers": customers_df,
        "products": products,
        "sales_reps": sales_reps,
        "subscriptions": subscriptions_df,
        "invoices": invoices_df,
        "payments": payments_df,
        "usage_events": usage_df,
        "support_tickets": tickets_df,
    }

    for name, frame in outputs.items():
        path = OUT_DIR / f"{name}.csv"
        frame.write_csv(path)
        print(f"wrote {path.relative_to(REPO_ROOT)} ({frame.height:,} rows)")

    print(f"churn-risk cohort: {len(churn_ids)} customers")
    print(f"plan-tier changes: {n_tier_changes} customers")


if __name__ == "__main__":
    main()
