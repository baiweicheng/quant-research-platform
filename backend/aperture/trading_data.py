"""One verified market/SEC capture for matching trading reviews.

Paper, Live and Data jobs run on the same single-writer queue. Recheck the
capture under a lock as well for concurrent callers outside the worker.
"""

import fcntl
import hashlib
import json
from datetime import UTC, datetime, timedelta

from . import bundles
from .store import now


def shared_download(store, payload, progress):
    with store.path.with_suffix(".trading-data.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Match the actual request, never an account, a strategy, or just a date.
        from .research_data import VERSION

        query = dict(
            payload, normalizer=VERSION, symbols=sorted(set(payload.get("symbols", [])))
        )
        for kind in ("current", "historical"):
            if (
                "weekly_previous_id" in payload
                or payload.get("universe") == "sp500"
                or (kind == "current" and payload.get("universe") == "sp500_current")
            ):
                query[kind] = (store.membership(kind) or {}).get("id")
        fingerprint = hashlib.sha256(
            json.dumps(query, sort_keys=True).encode()
        ).hexdigest()
        cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
        # A pair can share the work once. Retrying either review must
        # re-run the source checks, including incomplete annual filing coverage.
        own = store.environment + ":" + fingerprint
        other = ("paper:" if store.is_live else "live:") + fingerprint
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT d.summary,c.completed_at FROM trading_captures c JOIN datasets d ON d.id=c.dataset_id
                   WHERE c.fingerprint=? AND c.completed_at>=?
                   AND d.id NOT IN (SELECT id FROM retained_paper_datasets)""",
                (other, cutoff),
            ).fetchone()
            db.execute(
                "DELETE FROM trading_captures WHERE fingerprint IN (?,?) OR completed_at < ?",
                (own, other, cutoff),
            )
        if row:
            progress(
                100,
                "Reusing matched market and SEC inputs from the shared trading capture",
            )
            return {**json.loads(row[0]), "capture_time": row[1]}
        saved = bundles.download(store, payload, progress)
        completed = now()
        with store.connect() as db:
            db.execute(
                """INSERT OR REPLACE INTO trading_captures
                   SELECT ?,id,? FROM datasets WHERE id=?""",
                (own, completed, saved["id"]),
            )
        return {**saved, "capture_time": completed}
