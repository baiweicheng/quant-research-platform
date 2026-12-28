"""Read original annual USD cash flow, group earnings and assets by accession."""

from collections import defaultdict
from datetime import date, timedelta
from math import isfinite

from . import dated_sectors, filed_shares

CASH = "NetCashProvidedByUsedInOperatingActivities"
CONTINUING = CASH + "ContinuingOperations"
DISCONTINUED = (
    "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations",
    CASH + "DiscontinuedOperations",
)
MINORITY = (
    "NetIncomeLossAttributableToNoncontrollingInterest",
    "NetIncomeLossAttributableToRedeemableNoncontrollingInterest",
    "NoncontrollingInterestInNetIncomeLossOtherNoncontrollingInterestsNonredeemable",
    "NoncontrollingInterestInNetIncomeLossOtherNoncontrollingInterestsRedeemable",
)
CORE = (CASH, CONTINUING, "ProfitLoss", "NetIncomeLoss")


def single(values):
    return next(iter(values)) if len(values) == 1 else None


def annual_reports(source, end):
    """Never combine fiscal spans or fill a gap from a later comparative column."""
    grouped = defaultdict(lambda: defaultdict(set))
    facts = source.get("facts", {}).get("us-gaap", {})
    for tag in (*CORE, *DISCONTINUED, *MINORITY, "Assets"):
        for fact in facts.get(tag, {}).get("units", {}).get("USD", ()):
            if fact.get("form") != "10-K" or not filed_shares.ACCESSION.fullmatch(
                fact.get("accn") or ""
            ):
                continue
            try:
                filed = date.fromisoformat(fact["filed"])
                period = date.fromisoformat(fact["end"])
                start = None if tag == "Assets" else date.fromisoformat(fact["start"])
            except (ValueError, KeyError, TypeError):
                continue
            val = fact.get("val")
            if not (
                dated_sectors.SEED_END < filed <= end
                and period <= filed
                and type(val) in (int, float)
                and isfinite(val)
            ):
                continue
            if start and not 330 <= (period - start).days + 1 <= 400:
                continue
            grouped[filed, fact["accn"]][tag, start, period].add(val)
    rows = []
    for (filed, acc), data in grouped.items():
        row = _annual_report(filed, acc, data)
        if row is not None:
            rows.append(row)
    return sorted(rows, key=lambda row: row[:3])


def _annual_report(filed, acc, data):
    spans = {(s, t) for tag, s, t in data if s and tag in CORE}
    if not spans:
        return None

    def quality(span):
        s, t = span
        return (
            t,
            sum((tag, s, t) in data for tag in CORE),
            ("Assets", None, s - timedelta(days=1)) in data,
            355 <= (t - s).days + 1 <= 375,
            s,
        )

    start, period = max(spans, key=quality)

    def values(tag):
        return data.get((tag, start, period), set())

    cash = single(values(CASH))
    if not values(CASH):
        ongoing = single(values(CONTINUING))
        discontinued = single(set().union(*(values(t) for t in DISCONTINUED)))
        if ongoing is not None and discontinued is not None:
            cash = ongoing + discontinued
    net = single(values("ProfitLoss"))
    if not values("ProfitLoss") and not any(values(t) for t in MINORITY):
        net = single(values("NetIncomeLoss"))
    opening = single(data["Assets", None, start - timedelta(days=1)])
    closing = single(data["Assets", None, period])
    return [
        str(period),
        str(filed_shares.available_after(filed)),
        acc,
        cash,
        net,
        opening,
        closing,
    ]
