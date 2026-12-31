"""Quarterly expanding-window quadratic ridge screens for AC5 and AC1."""

import hashlib
import json
from datetime import date, timedelta
from functools import lru_cache
from importlib.resources import files
from itertools import pairwise

import numpy as np

from . import calendar, lifecycles, membership, research_data
from .domain import (
    QUARTERLY_DEPTH,
    QUARTERLY_SPIKE,
    TRADING_DEPTH,
    VOLUME_SPIKE,
    ResearchError,
)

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


QUARTERLY_COLUMNS = {QUARTERLY_SPIKE: 0, QUARTERLY_DEPTH: 1}
FIRST_FEATURE = date(2017, 3, 31)
START = date(2019, 1, 2)
HISTORY_ERROR = (
    "Quarterly volume models need dated membership from March 2017 and "
    "253 price sessions by March 31, 2017. Use a full historical S&P 500 snapshot."
)


def quarter_start(day: date):
    if day < START:
        raise ResearchError(
            "Volume forecasts require dates from January 2, 2019 onward."
        )
    return date(day.year, (day.month - 1) // 3 * 3 + 1, 1)


@lru_cache(maxsize=128)
def _month_ends(quarter):
    days = calendar.sessions(FIRST_FEATURE, quarter - timedelta(days=1))
    return tuple({(d.year, d.month): d for d in days}.values())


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


def _valid(returns, dollars):
    return (
        np.isfinite(dollars).all(axis=0)
        & (dollars > 0).all(axis=0)
        & np.isfinite(returns).all(axis=0)
        & (returns > -1).all(axis=0)
        & (returns.std(axis=0) > 0)
    )


def _check_spy(spy, sessions):
    if len(spy) != sessions or not np.isfinite(spy).all() or spy.var() <= 0:
        raise ResearchError(
            f"Volume forecasts require {sessions} varying daily SPY returns."
        )


def _outcomes(dollars):
    median = np.median(dollars, axis=0)
    return np.column_stack((_midrank(-dollars.max(axis=0) / median), _midrank(median)))


class QuarterlyFits:
    """Cache only within one snapshot. Recover any quarter from its own prefix."""

    def __init__(self, dataset, panel, issues, resolve_labels):
        self.dataset = dataset
        self.panel = panel
        self.issues = issues
        self.resolve_labels = resolve_labels
        self.months = {}
        self.fits = {}
        if panel.day_idx.get(FIRST_FEATURE, -1) < 252:
            raise ResearchError(HISTORY_ERROR)

    def _blocked(self, symbols, start, end):
        blocked = research_data.blocked_inputs(
            self.dataset, set(symbols) | {"SPY"}, start, end, issue_index=self.issues
        )
        if "SPY" in blocked:
            raise ResearchError(f"Unverified SPY training data through {end}.")
        return blocked

    def _cohort(self, day, end):
        panel = self.panel
        stop = panel.day_idx[day] + 1
        finish = panel.day_idx[end] + 1
        universe = membership.eligible(self.dataset, day)
        labels = self.resolve_labels(day, universe)
        bad = self._blocked(universe, panel.days[stop - 253], day)
        symbols = sorted((labels.keys() & panel.sym_idx.keys()) - bad)
        cols = [panel.sym_idx[s] for s in symbols]
        spy = panel.spy_ret[stop - 252 : stop]
        _check_spy(spy, 252)
        x = panel.ret[stop - 252 : stop, cols]
        v = panel.dvol[stop - 252 : stop, cols]
        # All 252 volumes must be positive, so the 63-day minimum count is met.
        usable = _valid(x, v) & (np.median(v[-63:], axis=0) >= 20_000_000)
        if not universe or usable.sum() * 100 < 95 * len(universe):
            raise ResearchError(
                f"Only {usable.sum()} of {len(universe)} usable for volume training on {day}. At least 95% is required."
            )
        design = _design(x[:, usable], spy, v[:, usable])

        # Rank the full feature-date universe first. Missing next-month outcomes
        # affect only the loss, never the predictors or investment universe.
        names = [s for s, ok in zip(symbols, usable, strict=True) if ok]
        cols = [panel.sym_idx[s] for s in names]
        bad = self._blocked(names, day, end) | lifecycles.closed_names(
            self.dataset, end
        )
        _check_spy(panel.spy_ret[stop:finish], finish - stop)
        dollars = panel.dvol[stop:finish, cols]
        ok = _valid(panel.ret[stop:finish, cols], dollars) & np.array(
            [s not in bad for s in names]
        )
        if ok.sum() < 2:
            raise ResearchError(
                f"Insufficient completed volume outcomes through {end}."
            )
        # Sufficient statistics include a leading intercept. Retaining them per
        # month avoids storing or rebuilding a full panel for every refit.
        a = np.column_stack((np.ones(ok.sum()), design[ok]))
        y = _outcomes(dollars[:, ok])
        return a.T @ a, a.T @ y, len(names) - len(a)

    def fit_at(self, day):
        quarter = quarter_start(day)
        if quarter in self.fits:
            return self.fits[quarter]
        ends = _month_ends(quarter)
        if ends[-1] not in self.panel.day_idx:
            raise ResearchError(f"Missing prior quarter history through {ends[-1]}.")
        parts = []
        for start, end in pairwise(ends):
            if end not in self.months:
                self.months[end] = self._cohort(start, end)
            parts.append(self.months[end])
        gram, rhs, omitted = (sum(items) for items in zip(*parts, strict=True))
        count = int(gram[0, 0])
        # Penalize the 104 slopes by one on mean squared loss, never the intercept.
        gram[1:, 1:] += count * np.eye(len(gram) - 1)
        coef = np.linalg.solve(gram, rhs)
        if not np.isfinite(coef).all():
            raise ResearchError("Nonfinite quarterly volume coefficients.")
        effective = calendar.sessions(quarter, day)[0]
        audit = {
            "model_effective": str(effective),
            "trained_through": str(ends[-1]),
            "training_months": len(parts),
            "training_observations": count,
            "training_omitted": omitted,
            "refit_schedule": "quarterly",
        }
        self.fits[quarter] = coef, audit
        return coef, audit


def scores(identifier, day, symbols, returns, spy, dollars, *, quarterly=None):
    if identifier in QUARTERLY_COLUMNS:
        coefficients, metadata = quarterly.fit_at(day)
        coef = coefficients[:, QUARTERLY_COLUMNS[identifier]]
        audit = {**metadata, "model_coefficients": coef.tolist()}
    else:
        fit = fit_at(day)
        coef = np.asarray(fit[MODEL_KEYS[identifier]])
        audit = {
            "model_effective": fit["effective"],
            "trained_through": fit["trained_through"],
            "training_months": fit["months"],
            "training_observations": fit["observations"],
        }
    _check_spy(spy, 252)
    valid = _valid(returns, dollars)
    usable = [s for s, ok in zip(symbols, valid, strict=True) if ok]
    if not usable:
        return {}, {}, audit
    design = _design(returns[:, valid], spy, dollars[:, valid])
    predictions = design @ coef[1:] + coef[0]
    if not np.isfinite(predictions).all() or np.ptp(predictions) == 0:
        raise ResearchError(
            "Volume forecasts could not distinguish the eligible stocks."
        )
    # Both outcomes were oriented high-is-better before training.
    raw = dict(zip(usable, map(float, predictions), strict=True))
    return raw, {s: {"volume_score": v} for s, v in raw.items()}, audit
