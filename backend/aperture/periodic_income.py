"""Original 10-Q/10-K income pairs from a snapshot's immutable EDGAR captures."""

import gzip
import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import lru_cache
from hashlib import sha256
from math import isfinite

from . import reviewed_periodic_income
from .annual_income import ACCESSION, NET_INCOME_TAGS
from .domain import ResearchError

PERIODIC_INCOME_TAGS = (
    *NET_INCOME_TAGS,
    "NetIncomeLossAvailableToCommonStockholdersBasic",
)
_TOTAL_REVENUE_TAGS = (
    "RevenuesNetOfInterestExpense",
    "Revenues",
    "SalesRevenueNet",
    "RegulatedAndUnregulatedOperatingRevenue",
    "RealEstateRevenueNet",
)
_CONTRACT_REVENUE_TAGS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "RevenueFromContractWithCustomerProductAndServiceExcludingAssessedTax",
)
REVENUE_TAGS = (*_TOTAL_REVENUE_TAGS, *_CONTRACT_REVENUE_TAGS)
CASH_TAGS = (
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "Cash",
    "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    "CashAndDueFromBanks",
    "CashCashEquivalentsAndShortTermInvestments",
)
_COMPONENT_REVENUE_TAGS = (
    "SalesRevenueGoodsNet",
    "SalesRevenueServicesNet",
    "InterestIncomeExpenseNet",
    "NoninterestIncome",
)
_ANCHOR_TAGS = frozenset(
    ("Assets", *PERIODIC_INCOME_TAGS, "Revenues", "EarningsPerShareDiluted")
)
_FLOW_TAGS = frozenset((*PERIODIC_INCOME_TAGS, *REVENUE_TAGS, *_COMPONENT_REVENUE_TAGS))
_INSTANT_TAGS = frozenset(("Assets", *CASH_TAGS))
_ALL_TAGS = tuple(
    dict.fromkeys(
        (
            "Assets",
            *PERIODIC_INCOME_TAGS,
            "Revenues",
            "EarningsPerShareDiluted",
            *REVENUE_TAGS,
            *CASH_TAGS,
            *_COMPONENT_REVENUE_TAGS,
        )
    )
)
MISSING = "Choose a completed market and SEC snapshot with saved companyfacts and dated issuer evidence. Refresh SEC data if these captures are unavailable."
RESOURCE = re.compile(
    r"https://data\.sec\.gov/api/xbrl/companyfacts/CIK(\d{10})\.json\?\{\}"
)


@dataclass(frozen=True)
class IncomeReport:
    filed: date
    accession: str
    form: str
    end: date
    start: date | None = None
    prior_start: date | None = None
    prior_end: date | None = None
    concept: str | None = None
    income: float | None = None
    previous: float | None = None
    source_url: str | None = None
    assets: float | None = None
    cash: float | None = None
    revenue: float | None = None
    prior_revenue: float | None = None
    revenue_concept: str | None = None

    @property
    def scale(self):
        return self.income * 365 / ((self.end - self.start).days + 1)

    @property
    def growth(self):
        return (self.income - self.previous) / max(
            abs(self.previous), abs(self.income), 1
        )


@lru_cache(maxsize=32768)
def _date(value):
    return date.fromisoformat(value)


def _duration(form, start, end):
    days = (end - start).days + 1
    intervals = [(330, 400)] if form == "10-K" else [(75, 105), (160, 205), (245, 300)]
    return any(lo <= days <= hi for lo, hi in intervals)


# Citigroup's pinned companyfacts stops at its FY2025 report. The subsequent
# original 10-Q cash-flow statements print both YTD amounts in USD millions.
_CITI_10Q = {
    ("0000831001-26-000019", "2026-05-07", "2026-03-31"): (5785, 4064),
    ("0000831001-26-000045", "2026-08-06", "2026-06-30"): (11616, 8083),
    ("0000831001-26-000056", "2026-11-05", "2026-09-30"): (16861, 11835),
}


def _original_statement(cik, report):
    key = report.accession, str(report.filed), str(report.end)
    if cik != "0000831001" or report.form != "10-Q" or key not in _CITI_10Q:
        return report
    current, previous = _CITI_10Q[key]
    source = f"https://www.sec.gov/Archives/edgar/data/831001/{report.accession.replace('-', '')}/c-{report.end:%Y%m%d}.htm"
    return replace(
        report,
        start=date(2026, 1, 1),
        prior_start=date(2025, 1, 1),
        prior_end=report.end.replace(year=2025),
        concept="Citigroup’s net income",
        income=current * 1_000_000,
        previous=previous * 1_000_000,
        source_url=source,
    )


def _unique_instant(instant_facts, tags, end, *, positive_only=False):
    for tag in tags:
        vals = instant_facts.get((tag, end), ())
        if len(vals) == 1:
            value = float(next(iter(vals)))
            if (value > 0) if positive_only else (value >= 0):
                return value
    return None


def _revenue_pair(report, facts):
    """Use one reporting definition across both periods of the original filing."""
    if not (report.start and report.prior_start and report.prior_end):
        return None, None, None
    sources = (
        *((tag,) for tag in _TOTAL_REVENUE_TAGS),
        ("InterestIncomeExpenseNet", "NoninterestIncome"),
        ("SalesRevenueGoodsNet", "SalesRevenueServicesNet"),
        *((tag,) for tag in _CONTRACT_REVENUE_TAGS),
    )
    periods = ((report.start, report.end), (report.prior_start, report.prior_end))
    broader_facts = [set(), set()]
    for tags in sources:
        operands = [
            [facts.get((tag, start, end), ()) for tag in tags] for start, end in periods
        ]
        if all(len(values) == 1 for period in operands for values in period):
            current, prior = (
                sum(next(iter(values)) for values in period) for period in operands
            )
            if (
                current > 0
                and prior > 0
                and all(
                    not seen or seen == {value}
                    for seen, value in zip(broader_facts, (current, prior))
                )
            ):
                return float(current), float(prior), " + ".join(tags)
        if len(tags) == 1:
            for seen, (values,) in zip(broader_facts, operands):
                seen.update(values)
    return None, None, None


def normalize(company, submissions=None, *, reviewed_statements=False):
    # Recent submissions supply a fiscal-end anchor even when an original
    # filing has no comparable fact. Older filings use same-accession anchors.
    filings = {}
    recent = (submissions or {}).get("filings", {}).get("recent", {})
    for acc, form, filed, end in zip(
        *(
            recent.get(k, ())
            for k in ("accessionNumber", "form", "filingDate", "reportDate")
        )
    ):
        if form in ("10-Q", "10-K") and ACCESSION.fullmatch(acc) and end and filed:
            filings[(filed, acc)] = (form, end)
    anchors = {}
    values = defaultdict(lambda: defaultdict(set))
    instants = defaultdict(lambda: defaultdict(set))
    facts = company.get("facts", {}).get("us-gaap", {})
    for tag in _ALL_TAGS:
        unit = "USD/shares" if tag == "EarningsPerShareDiluted" else "USD"
        for row in facts.get(tag, {}).get("units", {}).get(unit, ()):
            form, filed, end, acc = (
                row.get(k, "") for k in ("form", "filed", "end", "accn")
            )
            if (
                form not in ("10-K", "10-Q")
                or not filed
                or not end
                or end > filed
                or not ACCESSION.fullmatch(acc)
            ):
                continue
            key = filed, acc
            if tag in _ANCHOR_TAGS and (key not in anchors or end > anchors[key][1]):
                anchors[key] = form, end
            val = row.get("val")
            if not isinstance(val, (int, float)) or not isfinite(val):
                continue
            if tag in _FLOW_TAGS and row.get("start"):
                values[key][tag, _date(row["start"]), _date(end)].add(val)
            elif tag in _INSTANT_TAGS and "start" not in row:
                instants[key][tag, _date(end)].add(val)
    reports = []
    for (filed, acc), (form, end) in sorted((anchors | filings).items()):
        filed, end = _date(filed), _date(end)
        if not 0 <= (filed - end).days <= 160 or (reports and end < reports[-1].end):
            continue
        report = IncomeReport(filed, acc, form, end)
        key = filed.isoformat(), acc
        flow_facts = values.get(key, {})
        for tag in PERIODIC_INCOME_TAGS:
            starts = [
                a
                for (t, a, b), vs in flow_facts.items()
                if t == tag and b == end and len(vs) == 1 and _duration(form, a, b)
            ]
            if not starts:
                continue
            start = min(starts)
            previous = [
                (a, b, next(iter(vs)))
                for (t, a, b), vs in flow_facts.items()
                if t == tag
                and len(vs) == 1
                and 350 <= (start - a).days <= 380
                and 350 <= (end - b).days <= 380
                and abs((b - a) - (end - start)).days <= 8
            ]
            if len(previous) == 1:
                a, b, prior = previous[0]
                report = IncomeReport(
                    filed,
                    acc,
                    form,
                    end,
                    start,
                    a,
                    b,
                    tag,
                    next(iter(flow_facts[tag, start, end])),
                    prior,
                )
                break
        if report.income is None and (str(filed), acc) in filings:
            cik = str(company.get("cik", "")).zfill(10)
            report = _original_statement(cik, report)
            if report.income is None and reviewed_statements:
                report = reviewed_periodic_income.recover(cik, report)
        if report.income is not None:
            instant_facts = instants.get(key, {})
            revenue, prior_revenue, concept = _revenue_pair(report, flow_facts)
            report = replace(
                report,
                assets=_unique_instant(
                    instant_facts, ("Assets",), report.end, positive_only=True
                ),
                cash=_unique_instant(instant_facts, CASH_TAGS, report.end),
                revenue=revenue,
                prior_revenue=prior_revenue,
                revenue_concept=concept,
            )
        reports.append(report)
    return reports


def succession_histories(dataset):
    """Index only filings made while each verified registrant represented the listing."""
    histories = {}
    for listing in dataset.metadata.get("fundamentals", {}).get("coverage", ()):
        previous = listing.get("predecessor_issuers")
        if not previous:
            continue
        chain = sorted(previous, key=lambda issuer: issuer["effective"])
        history = []
        first = date.min
        for issuer in [*chain, {"cik": listing["cik"]}]:
            end = _date(issuer["effective"]) if "effective" in issuer else date.max
            expires = (
                _date(issuer["valid_before"])
                if issuer.get("valid_before")
                else date.max
            )
            for report in dataset.periodic_income.get(issuer["cik"], ()):
                if first <= report.filed < end:
                    history.append((issuer["cik"], report, expires))
            first = end
        histories[listing["symbol"]] = [r.filed for _, r, _ in history], history
    return histories


def load_reports(store, dataset):
    fundamentals = dataset.metadata.get("fundamentals", {})
    pinned = set(fundamentals.get("observation_ids", ()))
    policy = fundamentals.get("periodic_income_policy")
    if not pinned or not dataset.annual_income:
        raise ResearchError(MISSING)
    with store.connect() as db:
        captures = {}
        for row in db.execute(
            "SELECT id, resource, digest FROM observations WHERE provider='sec' AND (resource LIKE '%/companyfacts/CIK%.json?{}' OR resource LIKE '%/submissions/CIK%.json?{}')"
        ):
            if row["id"] in pinned:
                previous = captures.setdefault(row["resource"], row)
                if previous["digest"] != row["digest"]:
                    raise ResearchError(
                        "The saved snapshot contains conflicting SEC captures for the same issuer resource."
                    )

        def read(row):
            packed = db.execute(
                "SELECT body FROM observations WHERE id=?", (row["id"],)
            ).fetchone()[0]
            raw = (
                store._read_blob(db, row["digest"])
                if packed.startswith(b"@blob:")
                else gzip.decompress(packed)
            )
            if sha256(raw).hexdigest() != row["digest"]:
                raise ResearchError(
                    "The saved SEC filing source failed its integrity check."
                )
            return json.loads(raw)

        result = {}
        for url, row in captures.items():
            match = RESOURCE.fullmatch(url)
            if not match:
                continue
            cik = match[1]
            company = read(row)
            sub = captures.get(f"https://data.sec.gov/submissions/CIK{cik}.json?{{}}")
            if not sub:
                raise ResearchError(MISSING)
            submissions = read(sub)
            if any(
                str(source.get("cik", "")).zfill(10) != cik
                for source in (company, submissions)
            ):
                raise ResearchError(
                    "The saved SEC captures disagree on issuer identity."
                )
            result[cik] = normalize(
                company,
                submissions,
                reviewed_statements=policy == reviewed_periodic_income.VERSION,
            )
    issuers = {r["cik"] for rows in dataset.annual_income.values() for r in rows}
    if not result or issuers - result.keys():
        raise ResearchError(MISSING)
    return result


def research_dataset(store, dataset_id, recipe, *, end=None):
    dataset = store.dataset(dataset_id)
    if (
        recipe.get("requires_filed_shares")
        or recipe.get("requires_accruals")
        or recipe.get("requires_share_discipline")
    ):
        from . import (
            accrual_filings,
            calendar,
            dated_sectors,
            sector_balanced_index_sampling,
        )
        from .domain import LOW_ACCRUAL

        last = max(rows[-1].session for rows in dataset.bars.values() if rows)
        end = min(end or last, last)
        # An end date on a weekend or holiday refers to the previous exchange session.
        end = calendar.sessions(end - timedelta(days=10), end)[-1]
        sector_balanced_index_sampling.require_coverage(
            dataset.kind, dataset.metadata, end
        )
        if end > dated_sectors.SEED_END:
            dataset = replace(
                dataset,
                dated_sector_history=dated_sectors.load_extension(
                    store, dataset.metadata
                ),
            )
        if recipe.get("requires_share_discipline"):
            from . import share_discipline

            history = {}

            def collect_discipline(issuer, facts):
                rows = share_discipline.extension(facts, end)
                if rows:
                    history[issuer] = rows

            sector_balanced_index_sampling.load_filings(
                store, dataset, end, include_shares=False, collect=collect_discipline
            )
            return replace(dataset, discipline_history=history or None)

        reports = {}

        def collect(issuer, facts):
            rows = accrual_filings.annual_reports(facts, end)
            if rows:
                reports[issuer] = rows

        shares = sector_balanced_index_sampling.load_filings(
            store,
            dataset,
            end,
            include_shares=bool(recipe.get("requires_filed_shares")),
            collect=collect
            if recipe["id"] == LOW_ACCRUAL or recipe.get("requires_accruals")
            else None,
        )
        return replace(
            dataset,
            filed_share_history=shares if recipe.get("requires_filed_shares") else None,
            accrual_history=reports or None,
        )
    if recipe.get("requires_dated_sectors"):
        from .dated_sectors import load_extension

        dataset = replace(
            dataset, dated_sector_history=load_extension(store, dataset.metadata)
        )
    if recipe.get("requires_cashflow_facts"):
        from . import calendar, fundamental_momentum_quality

        last = max(rows[-1].session for rows in dataset.bars.values() if rows)
        resolved = min(end or last, last)
        sessions = calendar.sessions(resolved - timedelta(days=10), resolved)
        if sessions:
            resolved = sessions[-1]
        return replace(
            dataset,
            sec_cashflow_facts=fundamental_momentum_quality.load_cashflow_facts(
                store, dataset, resolved
            ),
        )
    if recipe.get("requires_insider_research"):
        from .insider_data import load_extension

        dataset = replace(
            dataset, insider_research=load_extension(store, dataset.metadata)
        )
    if recipe.get("requires_patient_holders"):
        from .patient_holders_data import load_extension

        dataset = replace(
            dataset, patient_holders=load_extension(store, dataset.metadata)
        )
    if recipe.get("requires_macro_factors"):
        from .macro_factors_data import load_extension

        dataset = replace(
            dataset, macro_factors=load_extension(store, dataset.metadata)
        )
    if recipe.get("requires_filing_signals"):
        from . import annual_signal_data, calendar

        last = max(rows[-1].session for rows in dataset.bars.values() if rows)
        resolved = min(end or last, last)
        sessions = calendar.sessions(resolved - timedelta(days=10), resolved)
        return replace(
            dataset,
            annual_signal_history=annual_signal_data.load(
                store, dataset.metadata, sessions[-1] if sessions else resolved
            ),
        )
    if recipe.get("requires_periodic_income"):
        return replace(dataset, periodic_income=load_reports(store, dataset))
    return dataset
