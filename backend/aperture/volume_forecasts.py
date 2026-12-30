"""Point-in-time inference for the AC5 and AC1 quadratic ridge screens."""

import hashlib
import json
from datetime import date
from functools import lru_cache
from importlib.resources import files

import numpy as np

from .domain import TRADING_DEPTH, VOLUME_SPIKE, ResearchError

MODEL_DIGEST = "35ebf74e22b3db1bf84406ac23f5aa9ba7444bb0ca191c7e3285b4161b70dcb3"
MODEL_KEYS = {VOLUME_SPIKE: "ac5", TRADING_DEPTH: "ac1"}


@lru_cache(maxsize=1)
def _fits():
    raw = files("aperture").joinpath("volume_forecasts_v1.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != MODEL_DIGEST:
        raise ResearchError(
            "The bundled volume forecasts failed their integrity check."
        )
    return json.loads(raw)


def fit_at(day: date):
    # Never substitute a later model or refit on a user's validation snapshot.
    for fit in reversed(_fits()):
        if date.fromisoformat(fit["effective"]) <= day:
            return fit
    raise ResearchError("Volume forecasts require dates from January 2, 2019 onward.")


def _midrank(values):
    ordered = np.sort(values)
    left = np.searchsorted(ordered, values)
    right = np.searchsorted(ordered, values, side="right")
    return (left + right - len(values)) * np.sqrt(3.0) / len(values)


def _design(x, spy, dollars):
    """Columns in training order. Rank the full usable cross section before screening."""
    market = spy[:, None]
    beta = ((market - market.mean()) * x).mean(axis=0) / market.var()
    residual = x - beta * market
    log_return = np.log1p(x)
    median = np.median(dollars, axis=0)
    features = (
        x.std(axis=0),
        x[-21:].std(axis=0),
        np.minimum(x, 0).std(axis=0),
        x.min(axis=0),
        x.max(axis=0),
        beta,
        residual.std(axis=0),
        (x - market).std(axis=0),
        log_return[:-21].sum(axis=0),
        log_return[-21:].sum(axis=0),
        median,
        np.median(dollars[-21:], axis=0) / median,
        (np.abs(x) / dollars).mean(axis=0),
    )
    ranks = np.column_stack([_midrank(col) for col in features])
    # 13 linear terms followed by 91 squares and pairwise interactions.
    i, j = np.triu_indices(len(features))
    return np.column_stack((ranks, ranks[:, i] * ranks[:, j]))


def scores(identifier, day, symbols, returns, spy, dollars):
    fit = fit_at(day)
    if len(spy) != 252 or not np.isfinite(spy).all() or spy.var() <= 0:
        raise ResearchError("Volume forecasts require 252 varying daily SPY returns.")
    valid = (
        np.isfinite(dollars).all(axis=0)
        & (dollars > 0).all(axis=0)
        & np.isfinite(returns).all(axis=0)
        & (returns > -1).all(axis=0)
        & (returns.std(axis=0) > 0)
    )
    usable = [s for s, ok in zip(symbols, valid, strict=True) if ok]
    audit = {
        "model_effective": fit["effective"],
        "trained_through": fit["trained_through"],
        "training_months": fit["months"],
        "training_observations": fit["observations"],
    }
    if not usable:
        return {}, {}, audit
    design = _design(returns[:, valid], spy, dollars[:, valid])
    coef = np.asarray(fit[MODEL_KEYS[identifier]])
    predictions = design @ coef[1:] + coef[0]
    if not np.isfinite(predictions).all() or np.ptp(predictions) == 0:
        raise ResearchError(
            "Volume forecasts could not distinguish the eligible stocks."
        )
    # Both outcomes were oriented high-is-better before training.
    raw = dict(zip(usable, map(float, predictions), strict=True))
    return raw, {s: {"volume_score": v} for s, v in raw.items()}, audit
