"""Listed-share diluted EPS from an original 10-K instance.

Company Facts omits dimensional facts. A CIK identifies an issuer, not a
security: do not apply another share class's EPS, assume equal rights, or use
a basic/continuing-operations amount. Only the reviewed mappings below qualify.
"""

import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from .eps_policy import SCALE_REVIEW_THRESHOLD

XBRL = "{http://www.xbrl.org/2003/instance}"
EXPLICIT = "{http://xbrl.org/2006/xbrldi}explicitMember"
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
SCHEMES = {"http://www.sec.gov/CIK", "https://www.sec.gov/CIK"}
NET_EPS = ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted")
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
GAAP = re.compile(r"https?://fasb\.org/us-gaap/[0-9]{4}(?:-[0-9]{2}-[0-9]{2})?")
NAMESPACES = {
    "gaap": GAAP,
    "hsy": re.compile(r"https?://www\.hersheys\.com/[0-9]{8}"),
    "goog": re.compile(r"https?://www\.google\.com/[0-9]{8}"),
    "disca": re.compile(r"https?://corporate\.discovery\.com/[0-9]{8}"),
    "ua": re.compile(r"https?://www\.underarmour\.com/[0-9]{8}"),
}
# SEC original accession references are listed in docs/ANCHOR_STRATEGIES.md.
# A member is (taxonomy owner, exact local name); source prefix spelling is
# not a namespace. Some issuers adopted a standard member in later reports.
MEMBERS = {
    "1403161": {("gaap", "CommonClassAMember"): ("V",)},
    "47111": {
        ("hsy", "HersheyCommonStockMember"): ("HSY",),
        ("gaap", "CommonStockMember"): ("HSY",),
    },
    "16918": {("gaap", "CommonClassAMember"): ("STZ",)},
    "1437107": {
        ("disca", "SeriesABandCCommonStockMember"): ("DISCA", "DISCK"),
    },
    "1652044": {
        ("gaap", "CommonClassAMember"): ("GOOGL",),
        ("goog", "CapitalClassCMember"): ("GOOG",),
    },
    "1336917": {
        ("ua", "ClassACommonStockAndClassBConvertibleCommonStockMember"): ("UAA",),
        ("gaap", "CommonClassCMember"): ("UA",),
    },
    "922621": {("gaap", "CommonClassAMember"): ("ERIE",)},
    "1701605": {("gaap", "CommonClassAMember"): ("BKR",)},
    "1404912": {("gaap", "CommonStockMember"): ("KKR",)},
}


def supports(cik: str) -> bool:
    return str(cik).lstrip("0") in MEMBERS


def _children(node):
    return [child for child in node if isinstance(child.tag, str)]


def _qname(node, lexical):
    """Resolve a QName using the element's scope, including its default ns."""
    text = (lexical or "").strip()
    if not text or text.count(":") > 1:
        return "", ""
    if ":" in text:
        prefix, name = text.split(":")
        if not prefix:
            return "", ""
    else:
        prefix, name = None, text
    return node.nsmap.get(prefix, ""), name


def _within_security_history(cik, start, end):
    if cik == "1437107":
        return end < "2022-04-08"  # Discovery common, not its successor WBD.
    if cik == "1336917":
        # UA meant Class A until Dec 6; as of Dec 7 UA = C and UAA = A.
        return end >= "2016-12-07"
    if cik == "1701605":
        return start >= "2019-10-18"  # BKR, not former BHGE or predecessor BHI.
    if cik == "1404912":
        return start >= "2022-05-31"  # Post-reorganization common, not LP units.
    return True


def stock_class_period(context, cik):
    children = _children(context)
    if [n.tag for n in children] != [XBRL + "entity", XBRL + "period"]:
        return None
    entity, period = children
    children = _children(entity)
    if [n.tag for n in children] != [XBRL + "identifier", XBRL + "segment"]:
        return None
    ident, segment = children
    if (
        len(ident)
        or ident.get("scheme", "").removesuffix("/") not in SCHEMES
        or (ident.text or "").strip().lstrip("0") != cik
    ):
        return None
    dims = _children(segment)
    if len(dims) != 1 or dims[0].tag != EXPLICIT or len(dims[0]):
        return None
    dim = dims[0]
    axis_ns, axis = _qname(dim, dim.get("dimension"))
    if not GAAP.fullmatch(axis_ns) or axis != "StatementClassOfStockAxis":
        return None
    member_ns, member = _qname(dim, dim.text)
    dates = _children(period)
    if [n.tag for n in dates] != [XBRL + "startDate", XBRL + "endDate"]:
        return None
    if any(len(n) for n in dates):
        return None
    start, end = ((n.text or "").strip() for n in dates)
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return None
    if (
        start != start_date.isoformat()
        or end != end_date.isoformat()
        or not 340 <= (end_date - start_date).days + 1 <= 390
    ):
        return None
    return start, end, member_ns, member, dim.text.strip()


def _class_context(context, cik, fiscal_end):
    period = stock_class_period(context, cik)
    if not period:
        return None
    start, end, member_ns, member, reported = period
    if end != fiscal_end or not _within_security_history(cik, start, end):
        return None
    symbols = next(
        (
            names
            for (owner, exact), names in MEMBERS[cik].items()
            if member == exact and NAMESPACES[owner].fullmatch(member_ns)
        ),
        (),
    )
    if symbols:
        return start, symbols, member_ns, member, reported
    return None


def _amount(node):
    if len(node) or node.get(NIL, "false").strip() not in {"false", "0"}:
        return None
    text = (node.text or "").strip()
    if not DECIMAL.fullmatch(text):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    # Do not corroborate or scale a class-specific figure with issuer-wide
    # income or issuer-wide weighted shares. A reported loss or zero is valid.
    return (
        value
        if value.is_finite() and value.copy_abs() < SCALE_REVIEW_THRESHOLD
        else None
    )


def extract(root, cik: str, fiscal_end: str, per_share: set[str]):
    """Return fiscal start -> ticker -> source-bound member and amount.

    The caller validates DEI form and fiscal end in the filing issuer's
    undimensioned contexts, verifies the original accession and USD/share units,
    and matches the selected start to its independently verified fiscal year.
    No result for an unidentified security or when equal-priority facts disagree.
    """
    cik = str(cik).lstrip("0")
    if cik not in MEMBERS or root.tag != XBRL + "xbrl":
        return {}
    contexts = root.findall(XBRL + "context")
    ids = Counter(ctx.get("id") for ctx in contexts)
    mapped = {
        key: context
        for ctx in contexts
        if (key := ctx.get("id"))
        and ids[key] == 1
        and (context := _class_context(ctx, cik, fiscal_end)) is not None
    }
    if not mapped:
        return {}
    # Even if one instance of a duplicated unit ID happens to be USD/share,
    # facts referencing the colliding ID are not unambiguous.
    unit_ids = Counter(u.get("id") for u in root.findall(XBRL + "unit"))
    units = {u for u in per_share if u and unit_ids[u] == 1}
    evidence = defaultdict(list)
    for node in root:
        context = mapped.get(node.get("contextRef"))
        if (
            not context
            or not isinstance(node.tag, str)
            or node.get("unitRef") not in units
        ):
            continue
        uri, sep, tag = node.tag.removeprefix("{").partition("}")
        if not sep or tag not in NET_EPS or not GAAP.fullmatch(uri):
            continue
        start, symbols, member_ns, member, reported_member = context
        value = _amount(node)
        for symbol in symbols:
            evidence[start, symbol].append(
                (value, tag, member_ns, member, reported_member)
            )

    result = {}
    for (start, symbol), rows in evidence.items():
        amounts = {r[0] for r in rows}
        members = {(r[2], r[3]) for r in rows}
        if None in amounts or len(amounts) != 1 or len(members) != 1:
            continue
        # Duplicate renderings of an equal value and equivalent lexical
        # prefixes are allowed; choose the explicit diluted tag when present.
        value, tag, namespace, _, reported_member = min(
            rows, key=lambda r: (NET_EPS.index(r[1]), r[4], str(r[0]))
        )
        result.setdefault(start, {})[symbol] = {
            "value": str(value),
            "tag": tag,
            "member": reported_member,
            "member_namespace": namespace,
        }
    return result
