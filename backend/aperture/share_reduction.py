"""Issuer-wide common shares, always paired within one original annual filing."""

import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from . import annual_class_eps as classes

OUTSTANDING = "CommonStockSharesOutstanding"
ISSUED = "CommonStockSharesIssued"
TREASURY = ("TreasuryStockCommonShares", "TreasuryStockShares")
BASIC = "WeightedAverageNumberOfSharesOutstandingBasic"
COMBINED = "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"
DILUTED = "WeightedAverageNumberOfDilutedSharesOutstanding"
CLASS_TOTAL = "BasicCommonClassTotal"
TAGS = (OUTSTANDING, ISSUED, *TREASURY, BASIC, COMBINED, DILUTED)


def share_pair(facts, start, end, accession):
    """Never splice an instant with a duration or mix denominator types.

    Both years of a single report normally use the same split basis. Reject
    discontinuities of a factor of two or more (including scale errors).
    Try a reported annual average pair when instant counts are incomparable.
    """
    opening = str(date.fromisoformat(start) - timedelta(days=1))

    def instant(tag, day):
        values = facts.get((tag, "", day), ())
        if len(values) == 1:
            return next(iter(values))
        return None

    def pair(tag, before, after, prior_start=None):
        if before is None or after is None or min(before, after) <= 0:
            return None
        # Charter's 2016 TWC/Bright House mergers more than doubled its
        # basic denominator. Both annual counts are reported in the 10-K.
        verified_merger = (accession, tag, before, after) == (
            "0001091667-17-000030",
            BASIC,
            101152647,
            206539100,
        )
        if not verified_merger and max(before, after) >= 2 * min(before, after):
            return None
        return {
            "tag": tag,
            "prior_end": opening,
            "prior_start": prior_start,
            "prior": str(before),
            "current": str(after),
        }

    direct = pair(OUTSTANDING, instant(OUTSTANDING, opening), instant(OUTSTANDING, end))
    if direct:
        return direct
    if not any(facts.get((OUTSTANDING, "", day)) for day in (opening, end)):
        for treasury in TREASURY:

            def outstanding(day, treasury=treasury):
                issued, held = instant(ISSUED, day), instant(treasury, day)
                if issued is not None and held is not None and held >= 0:
                    return issued - held
                return None

            derived = pair(
                f"{ISSUED} - {treasury}", outstanding(opening), outstanding(end)
            )
            if derived:
                return derived

    for tag in (BASIC, COMBINED, CLASS_TOTAL, DILUTED):
        current = facts.get((tag, start, end), ())
        prior = [
            (begin, values)
            for (name, begin, finish), values in facts.items()
            if name == tag
            and finish == opening
            and begin
            and 340
            <= (date.fromisoformat(start) - date.fromisoformat(begin)).days
            <= 390
        ]
        if len(current) == len(prior) == 1 and len(prior[0][1]) == 1:
            begin, values = prior[0]
            average = pair(tag, next(iter(values)), next(iter(current)), begin)
            if average:
                return average
    return None


def reduction(pair):
    return float(1 - Decimal(pair["current"]) / Decimal(pair["prior"]))


def share_units(root):
    x = classes.XBRL
    units = root.findall(x + "unit")
    ids = Counter(u.get("id") for u in units)
    return {
        u.get("id")
        for u in units
        if u.get("id")
        and ids[u.get("id")] == 1
        and len(u) == 1
        and u[0].tag == x + "measure"
        and not len(u[0])
        and classes._qname(u[0], u[0].text) == (x[1:-1], "shares")
    }


def share_amount(node, units):
    text = (node.text or "").strip()
    if (
        node.get("unitRef") in units
        and not len(node)
        and node.get(classes.NIL, "false") in {"false", "0"}
        and classes.DECIMAL.fullmatch(text)
    ):
        return Decimal(text)
    return None


def class_totals(root, cik, end):
    """Reviewed original annual common-class groups only, in equivalent units."""
    converted = "WeightedAverageNumberSharesOutstandingAsConvertedBasis"
    gaap = classes.GAAP
    visa = re.compile(r"https?://wwww\.visa\.com/" + end.replace("-", ""))
    if cik == "1701605" and end in {f"{year}-12-31" for year in range(2020, 2024)}:
        # Baker Hughes reports the combined denominator explicitly. Class A
        # alone tracks exchanges from B and would misstate net issuance.
        owner = re.compile(r"http://www\.bakerhughes\.com/" + end.replace("-", ""))
        group = {"CommonClassAAndBMember": (owner, BASIC)}
    elif cik == "1437107" and end < "2022-04-08":
        group = {"SeriesABandCCommonStockMember": (classes.NAMESPACES["disca"], BASIC)}
    elif cik == "1336917" and "2016-12-31" <= end <= "2018-12-31":
        group = {
            "ClassACommonStockAndClassBConvertibleCommonStockMember": (
                classes.NAMESPACES["ua"],
                BASIC,
            ),
            "CommonClassCMember": (gaap, BASIC),
        }
    elif cik == "16918" and end <= "2022-02-28":
        group = {
            "CommonClassAMember": (gaap, BASIC),
            "CommonClassBMember": (gaap, BASIC),
        }
    elif cik == "1403161" and end <= "2026-09-30":
        # Visa B and C do not have A's share units. Require the issuer's
        # reported A-equivalent amounts. B exchanges changed the required members.
        group = {
            "CommonClassAMember": (gaap, BASIC),
            "CommonClassCMember": (gaap, converted),
        }
        if end <= "2023-09-30":
            group["CommonClassBMember"] = (gaap, converted)
        else:
            group["CommonClassB1Member"] = (visa, converted)
            group["CommonClassB2Member"] = (visa, converted)
            if end == "2026-09-30":
                group["CommonClassB3Member"] = (visa, converted)
    else:
        return {}
    x = classes.XBRL
    contexts = root.findall(x + "context")
    ids = Counter(c.get("id") for c in contexts)
    mapped = {}
    for context in contexts:
        key = context.get("id")
        if not key or ids[key] != 1:
            continue
        period = classes.stock_class_period(context, cik)
        if period:
            start, finish, namespace, member, _ = period
            if member in group and group[member][0].fullmatch(namespace):
                mapped[key] = start, finish, member
    shares = share_units(root)
    totals = defaultdict(lambda: defaultdict(set))
    for node in root:
        context = mapped.get(node.get("contextRef"))
        if not context or not isinstance(node.tag, str):
            continue
        start, finish, member = context
        ns, _, tag = node.tag.removeprefix("{").partition("}")
        if tag != group[member][1] or not (
            visa if tag == converted else gaap
        ).fullmatch(ns):
            continue
        totals[start, finish][member].add(share_amount(node, shares))
    return {
        (CLASS_TOTAL, start, finish): {sum(next(iter(v)) for v in amounts.values())}
        for (start, finish), amounts in totals.items()
        if amounts.keys() == group.keys()
        and all(
            len(v) == 1
            and None not in v
            and (
                next(iter(v)) > 0
                or (
                    next(iter(v)) == 0
                    and (member, finish)
                    in {
                        ("CommonClassB2Member", "2023-09-30"),
                        ("CommonClassB3Member", "2025-09-30"),
                    }
                )
            )
            for member, v in amounts.items()
        )
    }
