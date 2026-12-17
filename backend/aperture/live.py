"""Manual Live trading. Credentials never enter the job queue or SQLite."""

import fcntl
import json
import re
from contextlib import contextmanager
from uuid import uuid4

from .broker import Broker, SubmissionNotSent
from .config import Settings, settings
from .domain import ResearchError, decimal
from .store import now

SERVICE = "Aperture.Alpaca.Live"


def vault():
    # Never fall back to a plaintext or third-party backend.
    from keyring.backends.macOS import Keyring

    return Keyring()


def credentials(store):
    binding = store.preference("live_connection")
    if not binding:
        raise ResearchError(
            "Connect Alpaca Live first. Paper credentials cannot be used."
        )
    try:
        key, secret = json.loads(vault().get_password(SERVICE, binding["slot"]))
        if not key or not secret:
            raise ValueError
        return Settings(key, secret)
    except Exception:  # noqa: BLE001 - never expose a credential backend exception
        raise ResearchError("Unlock macOS Keychain or reconnect Alpaca Live.") from None


class LiveBroker(Broker):
    endpoint = "https://api.alpaca.markets"
    environment = "live"

    def __init__(self, cfg, expected_account, *, client=None):
        if not cfg or not cfg.configured:
            raise ResearchError("Missing Live credentials.")
        super().__init__(client=client, cfg=cfg)
        self.expected_account = expected_account

    def read(self, path, *args, **kwargs):
        response = super().read(path, *args, **kwargs)
        if (
            path == "/v2/account"
            and self.expected_account
            and self.account_key(response) != self.expected_account
        ):
            raise ResearchError("Live account mismatch. Check the connected account.")
        return response

    def snapshot(self, **kwargs):
        snapshot = super().snapshot(**kwargs)
        snapshot["source"] = "Alpaca Live"
        return snapshot

    def submit(self, payload, *, before_send=None):
        if (
            not self.expected_account
            or before_send is None
            or not re.fullmatch(r"al-[0-9a-f]{40}", payload.get("client_order_id", ""))
            or payload.get("extended_hours") is not False
            or payload.get("time_in_force") != "day"
            or payload.get("type") != "market"
            or payload.get("side") not in ("buy", "sell")
            or ("notional" in payload) != (payload.get("side") == "buy")
            or ("qty" in payload) != (payload.get("side") == "sell")
        ):
            raise SubmissionNotSent("Invalid Live order. No submission attempted.")
        return super().submit(payload, before_send=before_send)


def broker_for(store):
    if not store.is_live:
        raise ResearchError("Live broker requires a Live workspace.")
    cfg = credentials(store)
    return LiveBroker(cfg, store.preference("live_connection")["account_key"])


@contextmanager
def exclusive(store):
    """Do not interleave Live sync, preparation, connection or submission."""
    with store.trading_lock("session").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ResearchError(
                "A Live operation is in progress. Wait for it to finish and refresh."
            ) from None
        yield


def connect(store, key, secret):
    if not store.is_live:
        raise ResearchError("Invalid environment.")
    if not all(
        isinstance(v, str) and re.fullmatch(r"[!-~]{8,256}", v) for v in (key, secret)
    ):
        raise ResearchError("Enter the Live key ID and secret.")
    if key == settings().key or key.startswith("PK"):
        raise ResearchError(
            "Use separate Live credentials. Paper keys are not accepted."
        )
    with exclusive(store):
        previous = store.preference("live_connection") or {}
        broker = LiveBroker(Settings(key, secret), previous.get("account_key"))
        try:
            account = broker.read("/v2/account")
            if account.get("status") != "ACTIVE" or account.get("currency") != "USD":
                raise ResearchError("Use an active USD Live brokerage account.")
            identity = broker.account_key(account)
        finally:
            broker.close()
        slot = previous.get("slot") or str(uuid4())
        pair = json.dumps([key, secret])
        try:
            backend = vault()
            backend.set_password(SERVICE, slot, pair)
            if backend.get_password(SERVICE, slot) != pair:
                raise ValueError
        except Exception:  # noqa: BLE001 - never expose a credential backend exception
            raise ResearchError(
                "Could not verify Live credentials in macOS Keychain. Unlock it and retry."
            ) from None
        store.set_preference(
            "live_connection",
            {"slot": slot, "account_key": identity, "updated_at": now()},
        )
        return {"connected": True}


def validate_batch(store, plan, snapshot):
    """Check every buy before the first sell. Never rely on pending sales for broker capacity."""
    cfg = plan["config"]
    if (
        cfg.get("environment") != "live"
        or cfg.get("execution_version") != "live-broker-market-day-v1"
        or cfg.get("mode") != "manual"
        or cfg.get("funding_policy") != "live_staging"
        or snapshot["account_key"]
        != (store.preference("live_connection") or {}).get("account_key")
    ):
        raise ResearchError(
            "Review the manual Live policy and connected account first."
        )
    if plan.get("deferred_buys"):
        raise ResearchError(
            "Some buys were deferred. Review funding and prepare a fresh Live plan."
        )
    buys = [decimal(o["notional"]) for o in plan["staged_orders"] if o["side"] == "buy"]
    cash = decimal(snapshot["cash"]) - decimal(
        snapshot.get("recent_funding_reserve", "0")
    )
    reserve = decimal(snapshot["equity"]) * decimal(cfg["policy"]["cash_reserve"])
    sales = sum(
        decimal(c["max_notional"]) for c in plan["changes"] if c["side"] == "sell"
    )
    if buys and cash < 0:
        raise ResearchError(
            "Live cash is negative or funding is still reserved. Verify available funds and prepare a new review."
        )
    if buys and (
        sum(buys) + len(buys)
        > min(decimal(snapshot["buying_power"]), cash + sales - reserve)
    ):
        raise ResearchError(
            "Insufficient Live buying power or projected cash reserve. No orders submitted."
        )


def wording(text):
    return (
        re.sub(r"\bpaper\b", "Live", text, flags=re.IGNORECASE)
        .replace("Simulated margin", "Live margin")
        .replace("simulated debit", "real debit")
        .replace("simulated margin", "actual margin")
    )


def display_state(store, state):
    """Only local, human-readable messages are adapted, never identifiers or user input."""
    state["connected"] = bool(store.preference("live_connection"))
    for field in ("last_error", "settings_issue", "automatic_status"):
        if state.get(field):
            state[field] = wording(state[field])
    for item in [
        *state["events"],
        *state["plans"],
        state.get("cancellation"),
        state.get("fill_check"),
        state.get("snapshot"),
    ]:
        if item:
            if item.get("message"):
                item["message"] = wording(item["message"])
            if item.get("issues"):
                item["issues"] = [wording(issue) for issue in item["issues"]]
    return state
