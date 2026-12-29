"""Immutable original annual filing inputs for the weekly filing signals."""

import gzip
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
from xml.etree.ElementTree import ParseError

from lxml import etree

from . import (
    annual_class_eps,
    annual_income,
    dated_sectors,
    eps_policy,
    share_reduction,
)
from .annual_refresh import companyfacts
from .domain import ResearchError, TemporaryReadFailure
from .filing_classes import instance_url, xml
from .profitability_filings import parse_report, statement_reports
from .providers import EvidenceLimit, FilingUnavailable, Provider, ResourceMissing

PROVIDER = "annual_signal_history"
LEGACY_VERSION = "original-annual-signal-facts-v2"
EPS_VERSION = "original-annual-signal-facts-v3"
SHARES_VERSION = "original-annual-signal-facts-v4"
VERSION = "original-annual-signal-facts-v5"
AUDIT_FORMAT = "annual-accession-review-v1"
SEED_SHA256 = "a671bec5fc824f12653ddae8ad87f843bf7418220680c0281b51d40828019b59"
MISSING = "To prepare annual filing signals including comparable share counts, use Refresh annual filing signals in Data. Select the updated Research snapshot."
NOTE = "Original annual USD filing inputs retain accession, issuer, period and the next-session publication cutoff. Missing and conflicting facts remain unavailable."
TAGS = tuple(
    dict.fromkeys(
        (*annual_income.NET_INCOME_TAGS, *annual_income.ANCHORS, *eps_policy.EPS_TAGS)
    )
)
FACE = "ConsolidatedNetIncomeFaceStatement"
XBRL = "{http://www.xbrl.org/2003/instance}"
DEI = re.compile(r"https?://xbrl\.sec\.gov/dei/")
GAAP = re.compile(r"https?://fasb\.org/us-gaap/")
SUBMISSION = "https://data.sec.gov/submissions/"
ARCHIVES = "https://www.sec.gov/Archives/edgar/data"


@lru_cache(maxsize=1)
def repair_map():
    return json.loads(
        files("aperture").joinpath("annual_signal_issuer_repairs.json").read_text()
    )


def issuer_at(symbol, raw_cik, day):
    cik = str(raw_cik or "").strip().lstrip("0")
    if symbol in {"GOOG", "GOOGL"} and cik == "1652004":
        return "1652044"
    old, new, since, _ = repair_map().get(symbol, (None, None, "", None))
    return new if cik == old and str(day) >= since else cik


@lru_cache(maxsize=1)
def seed():
    raw = gzip.decompress(
        files("aperture").joinpath("annual_signals_through_2023.json.gz").read_bytes()
    )
    if sha256(raw).hexdigest() != SEED_SHA256:
        raise ResearchError(
            "The bundled original annual filing archive failed its integrity check."
        )
    return json.loads(raw)


def require_coverage(metadata, end, *, shares=False):
    if shares:
        info = metadata.get(PROVIDER, {})
        if info.get("version") != VERSION or info.get("through", "") < str(end):
            raise ResearchError(MISSING)

    if end <= dated_sectors.SEED_END:
        return
    info = metadata.get(PROVIDER, {})
    if info.get("version") not in {
        LEGACY_VERSION,
        EPS_VERSION,
        SHARES_VERSION,
        VERSION,
    } or info.get("through", "") < str(end):
        raise ResearchError(MISSING)


def load(store, metadata, end):
    require_coverage(metadata, end)
    info = metadata.get(PROVIDER, {})
    if end <= dated_sectors.SEED_END and info.get("audit_format") != AUDIT_FORMAT:
        return seed()
    payload = read_capture(store, info)
    if info.get("audit_format") == AUDIT_FORMAT:
        if info.get("seed_sha256") != SEED_SHA256:
            raise ResearchError(
                "Bundled filing version changed. Refresh annual filing signals."
            )
        return combine(payload["filings"], corrections=[])
    return combine(payload)


def read_capture(store, info):
    with store.connect() as db:
        row = db.execute(
            "SELECT digest FROM observations WHERE id=? AND provider=?",
            (info.get("observation_id"), PROVIDER),
        ).fetchone()
        if row is None or row["digest"] != info.get("sha256"):
            raise ResearchError(
                "Saved annual filing signals failed their integrity check. Prepare them again in Data."
            )
        raw = store._read_blob(db, row["digest"])
    if sha256(raw).hexdigest() != info["sha256"]:
        raise ResearchError("Saved annual filing signals failed their integrity check.")
    return json.loads(raw)


def audit(store, identifier):
    summary = next((s for s in store.datasets() if s["id"] == identifier), {})
    info = summary.get("metadata", {}).get(PROVIDER, {})
    if info.get("audit_format") != AUDIT_FORMAT:
        raise ResearchError("Refresh annual filing signals to see the dated audit.")
    payload = read_capture(store, info)
    return {
        "seed_sha256": info["seed_sha256"],
        "capture_sha256": info["sha256"],
        **payload["audit"],
    }


FACTS = ("net_income", "beginning_assets", "assets", "eps", "previous_net_income")
DISPUTED = ("fact_reason", "asset_conflict", "income_conflict", "comparative_conflict")


def same_filing(old, row, cik):
    # Never combine fields from different accessions or move a publication cutoff.
    return row.get("cik") == cik and all(
        old.get(key) == row.get(key)
        for key in ("cik", "accession", "filed", "end", "unit", "available_at")
    )


def replacement(old, row, cik):
    if not same_filing(old, row, cik) or (
        old.get("start") and old["start"] != row.get("start")
    ):
        return "identity or period mismatch"
    if (
        not row.get("source")
        or not row.get("start")
        or any(row.get(key) for key in DISPUTED)
        or any(k in old and k not in row for k in FACTS)
    ):
        return "incomplete or conflicting evidence"
    return None


def combined_row(row, include_listing):
    if include_listing or "listing_eps" not in row:
        return row
    return {key: value for key, value in row.items() if key != "listing_eps"}


def combine(extension, *, corrections=None, include_listing=True):
    history = dict(seed())
    for cik, rows in extension.items():
        known = {row["accession"]: row for row in history.get(cik, ())}
        for captured in rows:
            row = combined_row(captured, include_listing)
            accession = row["accession"]
            old = known.setdefault(accession, row)
            if old is row or corrections is None:
                continue
            fields = [
                k
                for k in FACTS
                if (k in old) != (k in row)
                or (k in row and Decimal(str(row[k])) != Decimal(str(old[k])))
            ]
            # A missing scalar (e.g. manually verified net income) cannot
            # replace the seed. Independent counts may supplement the exact
            # accession only if all overlapping scalar facts agree.
            if (
                row.get("share_pair")
                and not any(k in old and k in row for k in fields)
                and not any(row.get(k) for k in DISPUTED)
                and same_filing(old, row, cik)
                and old.get("start") == row.get("start")
            ):
                old = known[accession] = {**old, "share_pair": row["share_pair"]}
            if fields:
                reason = replacement(old, row, cik)
                corrections.append(
                    {
                        "cik": cik,
                        "accession": accession,
                        "filed": row["filed"],
                        "source": row["source"],
                        "available_at": row["available_at"],
                        "end": row["end"],
                        "evidence": row.get("recovered_from", []),
                        "before": {k: old.get(k) for k in fields},
                        "after": {k: row.get(k) for k in fields},
                        "skipped": reason,
                    }
                )
                if not reason:
                    known[accession] = {**row, "corrected_accession": True}
                # Do not combine new class EPS with a bundled scalar row when
                # the overall refresh was blocked by incomplete or contradictory evidence.
                continue
            if (
                row.get("listing_eps")
                and "eps" not in old
                and "eps" not in row
                and old.get("start")
                and old["start"] == row.get("start")
                and not any(old.get(key) for key in DISPUTED)
                and not replacement(old, row, cik)
            ):
                # A separately verified share-class amount does not replace a
                # bundled issuer-wide fact or move the original cutoff.
                known[accession] = {**old, "listing_eps": row["listing_eps"]}
        history[cik] = list(known.values())
    return history


def duration(start, end):
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def collect_reports(data, start, end):
    """Keep original accession identity from SEC submissions and historical shards."""
    recent = data.get("filings", {}).get("recent", data)
    for i, (accession, form, filed, period) in enumerate(
        zip(
            *(
                recent.get(k, ())
                for k in ("accessionNumber", "form", "filingDate", "reportDate")
            )
        )
    ):
        if form != "10-K" or not (start <= filed <= end and period <= filed):
            continue
        if not period or not annual_income.ACCESSION.fullmatch(accession):
            continue
        if not 0 <= duration(period, filed) - 1 <= 550:
            continue
        acceptance, primary = (
            recent.get(k, ()) for k in ("acceptanceDateTime", "primaryDocument")
        )
        yield (
            accession,
            (
                filed,
                period,
                acceptance[i] if len(acceptance) > i else "",
                primary[i] if len(primary) > i else "",
            ),
        )


def group_companyfacts(company, start, end):
    """Company Facts API data is whole-issuer, non-custom and unit matched."""
    grouped = defaultdict(lambda: defaultdict(set))
    facts = company.get("facts", {}).get("us-gaap", {})
    for tag in (*TAGS, *share_reduction.TAGS):
        unit = "shares" if tag in share_reduction.TAGS else eps_policy.fact_unit(tag)
        for row in facts.get(tag, {}).get("units", {}).get(unit, ()):
            accession, filed, asof = (row.get(k, "") for k in ("accn", "filed", "end"))
            if (
                row.get("form") != "10-K"
                or not (start <= filed <= end and asof <= filed)
                or not annual_income.ACCESSION.fullmatch(accession)
                or asof == ""
            ):
                continue
            begin = row.get("start", "")
            try:
                value = Decimal(str(row["val"]))
                date.fromisoformat(filed)
                date.fromisoformat(asof)
                if begin and date.fromisoformat(begin) > date.fromisoformat(asof):
                    continue
            except (KeyError, ValueError, InvalidOperation):
                continue
            if value.is_finite():
                grouped[accession][(tag, begin, asof)].add((filed, value))
    return grouped


def amounts(facts, filed):
    return {
        key: {value for filed_on, value in rows if filed_on == filed}
        for key, rows in facts.items()
        if any(filed_on == filed for filed_on, _ in rows)
    }


def normalize_filing(cik, accession, report, facts):
    from .fundamentals import filing_available

    filed, fiscal_end, acceptance, primary = report
    end = date.fromisoformat(fiscal_end)
    folder = f"{ARCHIVES}/{cik}/{accession.replace('-', '')}/"
    base = {
        "cik": cik,
        "accession": accession,
        "filed": filed,
        "end": fiscal_end,
        "available_at": filing_available(date.fromisoformat(filed)).isoformat(),
        "source_acceptance": acceptance,
        "unit": "USD",
        "source": folder + primary,
    }
    income_tags = (*annual_income.NET_INCOME_TAGS, FACE)
    periods = [
        (tag, begin, finish)
        for tag, begin, finish in facts
        if begin and finish == fiscal_end
    ]
    starts = {
        begin
        for tag, begin, finish in periods
        if tag in income_tags and 340 <= duration(begin, finish) <= 390
    }
    if not starts:
        starts = {
            begin
            for tag, begin, finish in periods
            if tag in TAGS and 340 <= duration(begin, finish) <= 390
        }
    if len(starts) != 1:
        reason = (
            "ambiguous_current_duration" if starts else "unverified_current_duration"
        )
        if not starts and any(tag in income_tags for tag, _, _ in periods):
            reason = "invalid_current_duration"
        return base | {"fact_reason": reason}
    start = starts.pop()
    base["start"] = start
    opening = str(date.fromisoformat(start) - timedelta(days=1))
    assets = facts.get(("Assets", "", opening), ())
    if len(assets) == 1:
        base["beginning_assets"] = str(next(iter(assets)))
    elif assets:
        base["asset_conflict"] = True
    ending = facts.get(("Assets", "", fiscal_end), ())
    if len(ending) == 1:
        base["assets"] = str(next(iter(ending)))
    if cik.zfill(10) not in eps_policy.UNEQUAL_ISSUERS:
        for tag in eps_policy.EPS_TAGS:
            amounts = facts.get((tag, start, fiscal_end), ())
            if not amounts:
                continue
            if len(amounts) == 1:
                value, _, _ = eps_policy.checked_amount(
                    cik.zfill(10),
                    accession,
                    date.fromisoformat(start),
                    end,
                    next(iter(amounts)),
                    {"eps": tag},
                )
                if value is not None:
                    base.update(eps=str(value), eps_tag=tag)
            break
    for tag in income_tags:
        current = facts.get((tag, start, fiscal_end), ())
        if len(current) > 1:
            base["income_conflict"] = True
            break
        if not current:
            continue
        base.update(net_income=str(next(iter(current))), net_income_tag=tag)
        comparisons = [
            (a, z, values)
            for (concept, a, z), values in facts.items()
            if concept == tag
            and a
            and 340 <= duration(a, z) <= 390
            and 340 <= (end - date.fromisoformat(z)).days <= 390
        ]
        if len(comparisons) == 1 and len(comparisons[0][2]) == 1:
            a, z, values = comparisons[0]
            base.update(
                previous_start=a,
                previous_end=z,
                previous_net_income=str(next(iter(values))),
            )
        elif comparisons:
            base["comparative_conflict"] = True
        break
    pair = share_reduction.share_pair(facts, start, fiscal_end, accession)
    # Loss years can exclude anti-dilutive securities from the diluted
    # denominator. Never treat that discontinuity as a repurchase.
    if pair and (
        pair["tag"] != share_reduction.DILUTED
        or (
            Decimal(base.get("net_income", "0")) > 0
            and Decimal(base.get("previous_net_income", "0")) > 0
            and base.get("previous_start") == pair["prior_start"]
            and base.get("previous_end") == pair["prior_end"]
        )
    ):
        base["share_pair"] = pair
    return base


def single_measure(divide, side, namespace, expected, *, allow_default=False):
    part = divide.find(XBRL + side)
    if part is None or len(part) != 1 or part[0].tag != XBRL + "measure":
        return False
    if allow_default and len(part[0]):
        return False
    prefix, sep, name = (part[0].text or "").strip().partition(":")
    if not sep and allow_default:
        prefix, name = None, prefix
    return name == expected and part[0].nsmap.get(prefix) == namespace


def instance_facts(raw, cik, end):
    """The existing issuer-wide USD contexts used outside listing research."""
    return read_instance(raw, cik, end)[0]


def read_instance(raw, cik, end, *, listing_research=False):
    """Verify the original instance, then isolate optionally allowed EPS contexts."""
    root = etree.fromstring(
        raw, parser=etree.XMLParser(resolve_entities=False, no_network=True)
    )
    if root.tag != XBRL + "xbrl" or root.getroottree().docinfo.doctype:
        return {}, {}
    contexts = {}
    nodes = root.findall(XBRL + "context")
    ids = Counter(ctx.get("id") for ctx in nodes)
    for ctx in nodes:
        if not ctx.get("id") or ids[ctx.get("id")] != 1:
            continue
        entity, period = (ctx.find(XBRL + k) for k in ("entity", "period"))
        if entity is None or period is None or len(ctx) != 2 or len(entity) != 1:
            continue
        identification = entity.find(XBRL + "identifier")
        if (
            identification is None
            or len(identification)
            or (identification.text or "").strip().lstrip("0") != cik
            or identification.get("scheme", "").rstrip("/")
            not in {"https://www.sec.gov/CIK", "http://www.sec.gov/CIK"}
            or entity.find(XBRL + "segment") is not None
        ):
            continue
        if [node.tag for node in period] not in (
            [XBRL + "instant"],
            [XBRL + "startDate", XBRL + "endDate"],
        ) or any(len(node) or not node.text for node in period):
            continue
        start = period.findtext(XBRL + "startDate", "")
        finish = period.findtext(XBRL + "endDate") or period.findtext(XBRL + "instant")
        if finish:
            try:
                date.fromisoformat(finish)
                if start and date.fromisoformat(start) > date.fromisoformat(finish):
                    continue
            except ValueError:
                continue
            contexts[ctx.get("id")] = (start, finish)
    shares = share_reduction.share_units(root)
    per_share = set()
    usd = set()
    for unit in root.findall(XBRL + "unit"):
        divide = unit.find(XBRL + "divide")
        if (
            divide is not None
            and len(unit) == 1
            and len(divide) == 2
            and single_measure(
                divide,
                "unitNumerator",
                "http://www.xbrl.org/2003/iso4217",
                "USD",
                allow_default=listing_research,
            )
            and single_measure(
                divide,
                "unitDenominator",
                XBRL[1:-1],
                "shares",
                allow_default=listing_research,
            )
        ):
            per_share.add(unit.get("id"))
        measure = unit.find(XBRL + "measure")
        if len(unit) == 1 and measure is not None:
            prefix, _, name = (measure.text or "").partition(":")
            if (
                name == "USD"
                and measure.nsmap.get(prefix) == "http://www.xbrl.org/2003/iso4217"
            ):
                usd.add(unit.get("id"))
    facts = defaultdict(set)
    found_periods, found_forms = set(), set()
    for node in root:
        if not isinstance(node.tag, str):
            continue
        uri, local = (
            node.tag[1:].split("}", 1) if node.tag.startswith("{") else ("", node.tag)
        )
        period = contexts.get(node.get("contextRef"))
        if not period:
            continue
        if DEI.match(uri):
            text = node.text.strip() if node.text else ""
            if len(node) or node.get(annual_class_eps.NIL, "false") not in {
                "false",
                "0",
            }:
                text = ""  # A mixed-content DEI value is not original-identity proof.
            if node.text or listing_research:
                if local == "DocumentPeriodEndDate":
                    found_periods.add(text)
                if local == "DocumentType":
                    found_forms.add(text)
        if local in share_reduction.TAGS and annual_class_eps.GAAP.fullmatch(uri):
            value = share_reduction.share_amount(node, shares)
            if value is not None:
                facts[(local, *period)].add(value)
            continue
        if not node.text:
            continue
        if not GAAP.match(uri) or node.get("unitRef") not in (
            per_share if local in eps_policy.EPS_TAGS else usd
        ):
            continue
        if local not in (*TAGS, "NetIncomeLossAvailableToCommonStockholdersBasic"):
            continue
        try:
            value = Decimal(node.text.strip())
        except InvalidOperation:
            continue
        if value.is_finite():
            facts[(local, *period)].add(value)
    if found_periods != {end} or found_forms != {"10-K"}:
        return {}, {}
    listings = {}
    facts.update(share_reduction.class_totals(root, cik, end))
    if listing_research:
        listings = annual_class_eps.extract(root, cik, end, per_share)
    return facts, listings


def face_income(api, folder, facts):
    """Accept an alternate tag only when it is the face statement's net income."""
    manifest = xml(api.document(folder + "FilingSummary.xml"))
    primary = [
        filename
        for priority, _, filename in sorted(statement_reports(manifest))
        if priority == 0
    ]
    if not primary:
        return {}, ""
    url = folder + primary[0]
    raw = api.document(url)
    reports = parse_report(raw)
    income = {}
    for end, rows in reports.items():
        matches = [
            row
            for row in rows
            if row["scope"] is None
            and row["concept"]
            == "us-gaap_NetIncomeLossAvailableToCommonStockholdersBasic"
            and row["label"].strip().lower()
            in {
                "net income",
                "net earnings",
                "net loss",
                "net income (loss)",
                "net earnings (loss)",
            }
        ]
        if len(matches) != 1:
            continue
        item = matches[0]
        candidate = [
            (begin, values)
            for (tag, begin, finish), values in facts.items()
            if tag == "NetIncomeLossAvailableToCommonStockholdersBasic"
            and finish == end
            and begin
            and 340 <= duration(begin, end) <= 390
        ]
        if len(candidate) != 1 or len(candidate[0][1]) != 1:
            continue
        begin, values = candidate[0]
        value = next(iter(values))
        if (
            abs(value - Decimal(item["value"]))
            <= abs(Decimal(item["display_unit"])) / 2
        ):
            income[(FACE, begin, end)] = values
    return income, {"url": url, "sha256": sha256(raw).hexdigest()}


def recover(api, row, report, base_facts, *, confirmed, listing_research):
    """Supplement one original. Share recovery cannot revise scalar evidence."""
    cik, accession = row["cik"], row["accession"]
    missing_scalar = not all(field in row for field in FACTS)
    missing_shares = confirmed and "share_pair" not in row
    if not (missing_scalar or missing_shares):
        return row

    folder = f"{ARCHIVES}/{cik}/{accession.replace('-', '')}/"
    try:
        url = instance_url(api, folder, accession)
        if not url:
            return row
        raw = api.document(url)
        extracted, listings = read_instance(
            raw,
            cik,
            report[1],
            listing_research=listing_research and confirmed and missing_scalar,
        )
    except (
        EvidenceLimit,
        ResourceMissing,
        FilingUnavailable,
        ValueError,
        ParseError,
        etree.LxmlError,
    ):
        return row

    if not extracted and not listings:
        return row
    instance = {"url": url, "sha256": sha256(raw).hexdigest()}
    counts = {
        key: extracted.pop(key)
        for key in list(extracted)
        if key[0] in (*share_reduction.TAGS, share_reduction.CLASS_TOTAL)
    }
    merged = {key: set(values) for key, values in base_facts.items()}
    if missing_scalar and (extracted or listings):
        for key, values in extracted.items():
            merged.setdefault(key, set()).update(values)
        paths = [instance]
        row = normalize_filing(cik, accession, report, merged)
        if "net_income" not in row and not row.get("income_conflict"):
            try:
                fallback, face_source = face_income(api, folder, merged)
            except (
                EvidenceLimit,
                ResourceMissing,
                FilingUnavailable,
                ValueError,
                ParseError,
                etree.LxmlError,
            ):
                fallback, face_source = {}, {}
            if fallback:
                merged.update(fallback)
                paths.append(face_source)
                row = normalize_filing(cik, accession, report, merged)
        row["recovered_from"] = paths
        start = row.get("start")
        if (
            start in listings
            and "eps" not in row
            and not any(
                merged.get((tag, start, row["end"])) for tag in eps_policy.EPS_TAGS
            )
        ):
            row["listing_eps"] = {
                symbol: evidence | instance
                for symbol, evidence in listings[start].items()
            }

    # Resolve the fiscal year and any existing pair before considering XML counts.
    if missing_shares and counts and row.get("start") and "share_pair" not in row:
        for key, values in counts.items():
            merged.setdefault(key, set()).update(values)
        candidate = normalize_filing(cik, accession, report, merged)
        if "share_pair" in candidate:
            row["share_pair"] = candidate["share_pair"] | {"instance": instance}
    return row


def original_shards(api, cik, submissions, start, end):
    reports = dict(collect_reports(submissions, start, end))
    for item in submissions.get("filings", {}).get("files", ()):
        name = item.get("name", "")
        if (
            not re.fullmatch(rf"CIK{cik}-submissions-\d+\.json", name)
            or item.get("filingTo", "") < start
            or item.get("filingFrom", "9999-12-31") > end
        ):
            continue
        try:
            shard = api.get("sec", SUBMISSION + name, ttl=365 * 86400)
        except ResourceMissing:
            # A missing archived shard does not invalidate SEC's recent list.
            continue
        for accession, report in collect_reports(shard, start, end):
            prior = reports.setdefault(accession, report)
            if prior[:2] != report[:2]:
                raise ResearchError("Conflicting original SEC accession dates.")
    return reports


def read_issuer(api, cik, start, end, *, listing_research=False):
    listing_research = listing_research and annual_class_eps.supports(cik)
    padded = cik.zfill(10)
    try:
        submissions = api.get("sec", f"{SUBMISSION}CIK{padded}.json", ttl=4 * 3600)
    except ResourceMissing:
        return []
    if str(submissions.get("cik", "")).zfill(10) != padded:
        raise ResearchError("SEC submissions disagree with the dated issuer identity.")
    if submissions.get("entityType") not in (None, "", "operating"):
        return []
    reports = original_shards(api, padded, submissions, start, end)
    confirmed_originals = set(reports)
    try:
        company = companyfacts(api, padded, submissions)
    except ResourceMissing:
        company = {}
    grouped = group_companyfacts(company, start, end)
    for accession, facts in grouped.items():
        dates = {filed for rows in facts.values() for filed, _ in rows}
        if accession not in reports and len(dates) == 1:
            filed = dates.pop()
            # Counts alone must not create reports or change the filing period.
            fiscal_end = max((key[2] for key in facts if key[0] in TAGS), default=None)
            if not fiscal_end:
                continue
            if 0 <= duration(fiscal_end, filed) - 1 <= 550:
                reports[accession] = (filed, fiscal_end, "", "")
    history = []
    for accession, report in sorted(reports.items()):
        facts = amounts(grouped.get(accession, {}), report[0])
        row = normalize_filing(cik, accession, report, facts)
        history.append(
            recover(
                api,
                row,
                report,
                facts,
                confirmed=accession in confirmed_originals,
                listing_research=listing_research,
            )
        )
    return history


def capture_annual(store, issuers, end, start_for, progress, *, provider=None):
    """Read original annual filings with the shared SEC rate limit and recovery rules."""
    api = provider or Provider(store)
    try:

        def capture(cik):
            reader = api.fork() if hasattr(api, "fork") else api
            start = start_for(cik)
            rows = read_issuer(reader, cik, str(start), str(end), listing_research=True)
            return cik, rows

        extension = {}
        try:
            with ThreadPoolExecutor(
                max_workers=6 if hasattr(api, "fork") else 1
            ) as pool:
                for i, (cik, rows) in enumerate(pool.map(capture, issuers), 1):
                    if rows:
                        extension[cik] = rows
                    progress(
                        i * 100 // len(issuers),
                        f"Preparing original annual filings for {i}/{len(issuers)} issuers",
                    )
        except ResearchError as exc:
            failure = (
                TemporaryReadFailure
                if isinstance(exc, TemporaryReadFailure)
                else ResearchError
            )
            raise failure(
                f"Annual filing preparation stopped. Existing snapshots are preserved. {exc}"
            ) from None
    finally:
        if provider is None:
            api.close()

    return extension


def attach(store, identifier, progress, *, provider=None, sector_client=None):
    """Prepare dated sectors, frozen filings and an eligibility-only coverage census."""
    saved = dated_sectors.attach(
        store, identifier, lambda n, text: progress(n // 4, text), client=sector_client
    )
    end = date.fromisoformat(saved["end"])
    dataset = store.dataset(saved["id"])
    dated = dated_sectors.load_extension(store, dataset.metadata)
    # Include the earlier comparison period even on a pre-2024 snapshot.
    coverage_start = date.fromisoformat(saved["start"]) - timedelta(days=2 * 366)
    from .anchor_strategies import ALIASES, EXTENSION_ALIASES

    securities = set(dataset.bars)
    securities.update(
        alias
        for name, aliases in ALIASES.items()
        if name in dataset.bars
        for alias in aliases
    )
    securities.update(
        alias for name, (alias, _) in EXTENSION_ALIASES.items() if name in dataset.bars
    )
    issuers = {
        issuer_at(symbol, raw_cik, date.fromisoformat(row["timestamp"][:10]))
        for row in (*dated_sectors.development_archive(), *dated)
        for symbol, (_, raw_cik) in row["rows"].items()
        if symbol in securities and row["timestamp"][:10] <= saved["end"]
    }
    issuers |= {
        new
        for symbol, (_, new, since, _) in repair_map().items()
        if symbol in securities and since <= saved["end"]
    }
    issuers = sorted(cik for cik in issuers if cik.isdecimal() and int(cik))
    if not issuers:
        raise ResearchError(
            "No dated issuers are available for annual filing preparation."
        )
    extension = capture_annual(
        store,
        issuers,
        end,
        lambda _cik: coverage_start,
        lambda n, text: progress(25 + n * 62 // 100, text),
        provider=provider,
    )

    from .reference_signals import filing_coverage

    corrections = []
    corrected = combine(extension, corrections=corrections)
    applied = [row for row in corrections if not row["skipped"]]
    progress(88, "Checking coverage on historical decision dates")
    inputs = replace(
        dataset, dated_sector_history=dated, annual_signal_history=corrected
    )
    coverage = filing_coverage(inputs)
    listing_eps_recoveries = [
        {
            **{
                key: row[key]
                for key in ("cik", "accession", "filed", "start", "end", "available_at")
            },
            "symbol": symbol,
            **evidence,
        }
        for cik in sorted(extension)
        for row in sorted(
            corrected.get(cik, ()), key=lambda record: record["accession"]
        )
        for symbol, evidence in sorted(row.get("listing_eps", {}).items())
    ]
    share_pairs = [
        {
            **{
                k: row[k]
                for k in (
                    "cik",
                    "accession",
                    "filed",
                    "start",
                    "end",
                    "available_at",
                    "source",
                )
            },
            **row["share_pair"],
        }
        for cik in sorted(corrected)
        for row in corrected[cik]
        if "share_pair" in row
    ]
    before = (
        filing_coverage(
            replace(
                inputs,
                annual_signal_history=combine(extension, include_listing=False),
            )
        )
        if applied or listing_eps_recoveries
        else {}
    )
    detail = {}
    for strategy_id, entry in coverage.items():
        prior = before.get(strategy_id, {}).get("sessions", {})
        detail[strategy_id] = []
        for day, (count, total, used) in entry.pop("sessions").items():
            previous = prior.get(day, (count, total, []))
            detail[strategy_id].append(
                {
                    "date": day,
                    "covered": count,
                    "eligible": total,
                    "before_covered": previous[0],
                    "before_eligible": previous[1],
                    "revised": used,
                }
            )
    payload = {
        "filings": extension,
        "audit": {
            "corrections": corrections,
            "decisions": detail,
            "listing_eps_recoveries": listing_eps_recoveries,
            "share_pairs": share_pairs,
        },
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    digest = sha256(raw).hexdigest()
    record_count = sum(map(len, extension.values()))
    identity = json.dumps(
        {
            "parent": saved["digest"],
            "records": digest,
            "version": VERSION,
            "through": str(end),
            "seed": SEED_SHA256,
        },
        sort_keys=True,
    ).encode()
    progress(96, "Saving annual filing signals and coverage")
    metadata = {
        **dataset.metadata,
        PROVIDER: {
            "version": VERSION,
            "audit_format": AUDIT_FORMAT,
            "corrections": len(applied),
            "skipped": len(corrections) - len(applied),
            "sha256": digest,
            "through": str(end),
            "observation_id": store.observe(PROVIDER, f"snapshot:{digest}", raw),
            "seed_sha256": SEED_SHA256,
            "record_count": record_count,
            "coverage": coverage,
        },
    }
    return store.save_metadata_snapshot(
        dataset.id,
        sha256(identity).hexdigest(),
        dataset.sectors,
        metadata,
        identity,
        NOTE,
    )
