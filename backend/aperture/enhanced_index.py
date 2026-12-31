"""Sector-screened enhanced indexes. Research only."""

from collections import defaultdict
from datetime import date
from decimal import ROUND_DOWN, Decimal
from functools import partial
from itertools import pairwise
from math import ceil, isfinite

import numpy as np

from . import (
    calendar,
    dated_sectors,
    low_accrual,
    macro_factors_data,
    membership,
    ml_enhanced,
    patient_holders_data,
    research_data,
    volume_forecasts,
)
from .domain import (
    ACCRUAL_FILTERED,
    DOWNSIDE_BETA_FILTERED,
    DOWNSIDE_SEMICOV,
    EXPECTED_SHORTFALL,
    EXTRATREES_VOLUME_SPIKE,
    ML_ENHANCED_IDS,
    ONE,
    PATIENT_HOLDERS,
    QUARTERLY_SPIKE,
    QUARTERLY_VOLUME_IDS,
    VOLATILITY_FILTERED,
    VOLUME_FORECAST_IDS,
    VOLUME_SPIKE,
    ZERO,
    RankedStock,
    ResearchError,
    strategy,
    validate_targets,
)
from .signals import total_return_levels

RETURN_SESSIONS = 252
SEMICOV_SESSIONS = 504
VOLUME_SESSIONS = 63
MIN_DOLLAR_VOLUME = 20_000_000.0
DROP_Q = 0.30
MIN_SECTOR_N = 4
KAPPA = 10.0
TAU_ONE_WAY = 0.0017
MIN_NEGATIVE_SESSIONS = 20
WEIGHT_STEP = Decimal("0.0001")


def ledoit_wolf_diag_shrinkage(
    returns: np.ndarray, ann_factor: float = 252.0
) -> tuple[np.ndarray, float]:
    """Ledoit-Wolf (2004) analytic shrinkage toward diagonal sample variances."""
    obs, _count = returns.shape
    centered = returns - returns.mean(axis=0, keepdims=True)
    sample = (centered.T @ centered) / obs
    target = np.diag(np.diag(sample))
    diff = sample - target
    gamma = float(np.sum(diff * diff))
    scale = ann_factor * (obs / max(obs - 1, 1))
    if gamma <= 1e-18:
        return target * scale, 1.0
    sq = centered * centered
    pi_mat = (sq.T @ sq) / obs - sample * sample
    np.fill_diagonal(pi_mat, 0.0)
    delta = max(0.0, min(1.0, float(np.sum(pi_mat)) / (obs * gamma)))
    return ((1.0 - delta) * sample + delta * target) * scale, delta


def _proj_box_sum_le_vec(
    values: np.ndarray, hi: float, cap: float, ordered=False
) -> np.ndarray:
    x = np.clip(values, 0.0, hi)
    if float(x.sum()) <= cap:
        return x
    lo = 0.0
    hi_l = float(values.max())
    lam = 0.0
    for _ in range(28):
        if lam <= lo or lam >= hi_l:
            lam = 0.5 * (lo + hi_l)
        shifted = values - lam
        mid_mask = (shifted > 0.0) & (shifted < hi)
        hi_mask = shifted >= hi
        mid = shifted[mid_mask]
        subtotal = mid.cumsum()[-1] if ordered and mid.size else mid.sum()
        gap = float(subtotal) + hi * int(hi_mask.sum()) - cap
        if abs(gap) < 1e-11:
            return np.clip(shifted, 0.0, hi)
        if gap > 0.0:
            lo = lam
        else:
            hi_l = lam
        slope = int(mid_mask.sum())
        lam = lam + gap / slope if slope > 0 else 0.5 * (lo + hi_l)
        if hi_l - lo < 1e-11:
            break
    return np.clip(values - 0.5 * (lo + hi_l), 0.0, hi)


def _make_sec_slices(sector_ids: np.ndarray) -> tuple[list[np.ndarray], int]:
    """Always index slices by actual sector ID 0..n_sec-1."""
    if sector_ids.size == 0:
        return [], 0
    n_sec = int(sector_ids.max()) + 1
    return [np.flatnonzero(sector_ids == s) for s in range(n_sec)], n_sec


def project_constraints(
    weights: np.ndarray,
    sector_ids: np.ndarray,
    max_w: float = 0.06,
    sector_cap: float = 0.25,
    max_invested: float = 0.97,
    sec_slices: list[np.ndarray] | None = None,
    n_sec: int | None = None,
    ordered: bool = False,
) -> np.ndarray:
    """Euclidean projection onto {0 <= w_i <= max_w, sector sums <= sector_cap, sum w_i == max_invested}."""
    if (
        sec_slices is None
        or n_sec is None
        or (sector_ids.size and n_sec <= int(sector_ids.max()))
    ):
        sec_slices, n_sec = _make_sec_slices(sector_ids)

    def eval_sum(lam: float) -> tuple[float, int]:
        x = np.clip(weights - lam, 0.0, max_w)
        if sector_ids.size == weights.size and n_sec > 0:
            sec_s = np.bincount(sector_ids, weights=x, minlength=n_sec)
            over = np.flatnonzero(sec_s > sector_cap)
            free = int(((x > 0.0) & (x < max_w)).sum())
            if ordered:
                # Add capped sector totals in sector-ID order. Pairwise summation
                # can flip the last basis point when rounding down after the solve.
                total = float(np.minimum(sec_s, sector_cap).cumsum()[-1])
                for s in over:
                    xs = x[sec_slices[int(s)]]
                    free -= int(((xs > 0.0) & (xs < max_w)).sum())
                return total, free
            if over.size == 0:
                return float(x.sum()), free
            total = float(sec_s.sum())
            for s in over:
                xs = x[sec_slices[int(s)]]
                free -= int(((xs > 0.0) & (xs < max_w)).sum())
                total += sector_cap - float(xs.sum())
            return total, free
        total = float(x.sum())
        free = int(((x > 0.0) & (x < max_w)).sum())
        for idx in sec_slices:
            if idx.size == 0:
                continue
            xs = x[idx]
            ss = float(xs.sum())
            if ss > sector_cap:
                free -= int(((xs > 0.0) & (xs < max_w)).sum())
                total += sector_cap - ss
        return total, free

    def build_x(lam: float) -> np.ndarray:
        x = np.clip(weights - lam, 0.0, max_w)
        if sector_ids.size == weights.size and n_sec > 0:
            sec_s = np.bincount(sector_ids, weights=x, minlength=n_sec)
            for s in np.flatnonzero(sec_s > sector_cap):
                idx = sec_slices[int(s)]
                x[idx] = _proj_box_sum_le_vec(
                    weights[idx] - lam, max_w, sector_cap, ordered
                )
        else:
            for idx in sec_slices:
                if idx.size and float(x[idx].sum()) > sector_cap:
                    x[idx] = _proj_box_sum_le_vec(
                        weights[idx] - lam, max_w, sector_cap, ordered
                    )
        return x

    s0, _ = eval_sum(0.0)
    if abs(s0 - max_invested) < 1e-10:
        return build_x(0.0)
    if s0 > max_invested:
        lo, hi = 0.0, float(weights.max()) + 1e-6
    else:
        lo, hi = float(weights.min()) - max_w - 1e-6, 0.0
        slo, _ = eval_sum(lo)
        if slo < max_invested:
            return build_x(lo)

    lam = 0.5 * (lo + hi)
    for _ in range(32):
        if lam <= lo or lam >= hi:
            lam = 0.5 * (lo + hi)
        s_val, slope = eval_sum(lam)
        gap = s_val - max_invested
        if abs(gap) < 1e-10:
            return build_x(lam)
        if gap > 0.0:
            lo = lam
        else:
            hi = lam
        lam = lam + gap / slope if slope > 0 else 0.5 * (lo + hi)
        if hi - lo < 1e-10:
            break
    return build_x(0.5 * (lo + hi))


def _power_max_eig(mat: np.ndarray, n_iter: int = 20) -> float:
    n = mat.shape[0]
    vec = np.full(n, 1.0 / np.sqrt(n), dtype=np.float64)
    for _ in range(n_iter):
        prod = mat @ vec
        norm = float(np.linalg.norm(prod))
        if norm <= 1e-18:
            return 1.0
        vec = prod / norm
    return float(vec @ (mat @ vec))


def _solve_smooth_fista(
    sigma: np.ndarray,
    lin: np.ndarray,
    max_w: float,
    sector_cap: float,
    max_invested: float,
    w_init: np.ndarray | None,
    *,
    max_iter: int = 250,
    tol: float = 1e-7,
    inv_l: float | None = None,
    sec_slices: list[np.ndarray],
    n_sec: int,
    sector_ids: np.ndarray,
) -> np.ndarray:
    if inv_l is None:
        inv_l = 1.0 / max(_power_max_eig(sigma) * 1.03, 1e-8)
    x = np.zeros(len(lin)) if w_init is None else w_init.copy()
    y = x.copy()
    t = 1.0
    for it in range(max_iter):
        grad = sigma @ y - lin
        x_new = project_constraints(
            y - inv_l * grad,
            sector_ids,
            max_w,
            sector_cap,
            max_invested,
            sec_slices=sec_slices,
            n_sec=n_sec,
            ordered=True,
        )
        if it >= 2 and float(np.max(np.abs(x_new - x))) < tol:
            return x_new
        t_new = 0.5 * (1.0 + np.sqrt(1.0 + 4.0 * t * t))
        if (grad * (x_new - x)).cumsum()[-1] > 0.0:
            t = 1.0
            y = x_new.copy()
        else:
            y = x_new + ((t - 1.0) / t_new) * (x_new - x)
            t = t_new
        x = x_new
    return x


def solve_qp_pgd(
    sigma: np.ndarray,
    lin: np.ndarray,
    w_prev: np.ndarray,
    tau_eff: float,
    sector_ids: np.ndarray,
    *,
    max_w: float = 0.06,
    sector_cap: float = 0.25,
    max_invested: float = 0.97,
    w_init: np.ndarray | None = None,
    max_iter: int = 250,
    tol: float = 1e-7,
) -> np.ndarray:
    """Minimize 0.5 w^T sigma w - lin^T w + tau_eff * ||w - w_prev||_1 subject to exact caps."""
    n = len(lin)
    if n == 0:
        return np.zeros(0)
    sec_slices, n_sec = _make_sec_slices(sector_ids)
    if tau_eff <= 0.0:
        return _solve_smooth_fista(
            sigma,
            lin,
            max_w,
            sector_cap,
            max_invested,
            w_init,
            max_iter=max_iter,
            tol=tol,
            sec_slices=sec_slices,
            n_sec=n_sec,
            sector_ids=sector_ids,
        )
    diag_med = float(np.median(np.diag(sigma)))
    rho = max(0.02, min(0.5, diag_med * 0.5))
    w = project_constraints(
        w_prev if w_init is None else w_init,
        sector_ids,
        max_w,
        sector_cap,
        max_invested,
        sec_slices=sec_slices,
        n_sec=n_sec,
    )
    z = w.copy()
    y = np.zeros(n)
    sig_rho = sigma.copy()
    sig_rho[np.diag_indices(n)] += rho
    inv_l = 1.0 / max(_power_max_eig(sig_rho) * 1.03, 1e-8)
    thr = tau_eff / rho
    for outer in range(80):
        lin_w = lin + rho * (z - y)
        w_new = _solve_smooth_fista(
            sig_rho,
            lin_w,
            max_w,
            sector_cap,
            max_invested,
            w,
            max_iter=15,
            tol=1e-6,
            inv_l=inv_l,
            sec_slices=sec_slices,
            n_sec=n_sec,
            sector_ids=sector_ids,
        )
        target = w_new + y - w_prev
        z_new = w_prev + np.sign(target) * np.maximum(np.abs(target) - thr, 0.0)
        y += w_new - z_new
        r_pri = float(np.max(np.abs(w_new - z_new)))
        r_dual = float(rho * np.max(np.abs(z_new - z)))
        w = w_new
        z = z_new
        if outer >= 6 and max(r_pri, r_dual) < 1e-5:
            break
    return project_constraints(
        w,
        sector_ids,
        max_w,
        sector_cap,
        max_invested,
        sec_slices=sec_slices,
        n_sec=n_sec,
    )


def optimize_tracking_portfolio(
    returns: np.ndarray,
    spy_returns: np.ndarray,
    symbols: list[str],
    sectors: list[str],
    prev_weights: dict[str, float],
    *,
    kappa: float = KAPPA,
    tau_one_way: float = TAU_ONE_WAY,
    max_pos: int = 20,
    max_w: float = 0.06,
    sector_cap: float = 0.25,
    max_invested: float = 0.97,
) -> tuple[dict[str, float], dict]:
    """Two-stage zero-alpha Ledoit-Wolf Enhanced-Index QP."""
    rows, count = returns.shape
    sec_map = {s: i for i, s in enumerate(sorted(set(sectors)))}
    sector_ids = np.array([sec_map[s] for s in sectors], dtype=np.int32)
    sigma, delta = ledoit_wolf_diag_shrinkage(returns, ann_factor=252.0)
    rb_c = spy_returns - spy_returns.mean()
    x_c = returns - returns.mean(axis=0, keepdims=True)
    cross = (x_c.T @ rb_c) / max(rows - 1, 1) * 252.0
    w_prev = np.array([prev_weights.get(s, 0.0) for s in symbols], dtype=np.float64)
    tau_eff = tau_one_way / kappa

    w_rel = solve_qp_pgd(
        sigma,
        cross,
        w_prev,
        tau_eff,
        sector_ids,
        max_w=max_w,
        sector_cap=sector_cap,
        max_invested=max_invested,
    )
    order = sorted(range(count), key=lambda i: (-w_rel[i], symbols[i]))
    chosen_list: list[int] = []
    sec_used: dict[str, int] = {}
    target_k = min(max_pos, count)
    for i in order:
        if len(chosen_list) >= target_k:
            break
        sec = sectors[i]
        if sec_used.get(sec, 0) * max_w >= sector_cap - 1e-9:
            continue
        chosen_list.append(i)
        sec_used[sec] = sec_used.get(sec, 0) + 1
    chosen = sorted(chosen_list)
    idx = np.array(chosen, dtype=np.int32)
    sigma_c = sigma[np.ix_(idx, idx)]
    lin_c = cross[idx]
    wp_c = w_prev[idx]
    syms_c = [symbols[i] for i in chosen]
    secs_c_names = [sectors[i] for i in chosen]
    sec_c_map = {s: k for k, s in enumerate(sorted(set(secs_c_names)))}
    sec_c = np.array([sec_c_map[s] for s in secs_c_names], dtype=np.int32)

    w_fin = solve_qp_pgd(
        sigma_c,
        lin_c,
        wp_c,
        tau_eff,
        sec_c,
        max_w=max_w,
        sector_cap=sector_cap,
        max_invested=max_invested,
        w_init=w_rel[idx],
        max_iter=350,
        tol=1e-8,
    )
    w_fin[w_fin < 0.0005] = 0.0
    if w_fin.sum() > 0:
        w_fin = project_constraints(
            w_fin, sec_c, max_w=max_w, sector_cap=sector_cap, max_invested=max_invested
        )
    v_b = float(np.var(spy_returns, ddof=1) * 252.0)
    te_var = max(0.0, float(w_fin @ sigma_c @ w_fin - 2.0 * (cross[idx] @ w_fin) + v_b))
    out = {syms_c[k]: float(w_fin[k]) for k in range(len(syms_c)) if w_fin[k] > 0.0}
    return out, {
        "delta": delta,
        "pred_te": float(np.sqrt(te_var)),
        "sum_w": float(w_fin.sum()),
        "n_pos": len(out),
        "n_pool": count,
    }


def quantize_weights(
    raw_w: dict[str, float], sectors_by_sym: dict[str, str], policy
) -> dict[str, Decimal]:
    if not raw_w:
        return {}
    out: dict[str, Decimal] = {}
    for s in sorted(raw_w):
        q = Decimal(str(raw_w[s])).quantize(WEIGHT_STEP, rounding=ROUND_DOWN)
        q = min(q, policy.max_weight)
        if q > ZERO:
            out[s] = q
    sec_tot: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for s, q in list(out.items()):
        sec = sectors_by_sym[s]
        if sec_tot[sec] + q > policy.sector_cap:
            allowed = max(ZERO, policy.sector_cap - sec_tot[sec])
            if allowed > ZERO:
                out[s] = allowed
                sec_tot[sec] += allowed
            else:
                del out[s]
        else:
            sec_tot[sec] += q
    cap_tot = ONE - policy.cash_reserve
    tot = sum(out.values(), ZERO)
    if tot > cap_tot:
        excess = tot - cap_tot
        for s in sorted(out, key=lambda k: (-out[k], k)):
            if excess <= ZERO:
                break
            cut = min(out[s], excess)
            out[s] -= cut
            excess -= cut
            if out[s] <= ZERO:
                del out[s]
    validate_targets(out, sectors_by_sym, policy)
    return out


def dedup_by_cik(
    syms: list[str],
    labels: dict[str, tuple[str, str]],
    adv: dict[str, float],
    incumbent_syms: set[str],
) -> tuple[list[str], int]:
    """Keep one listing per CIK: incumbent first, else highest median dollar volume, tiebreak ticker asc."""
    by_cik: dict[str, list[str]] = defaultdict(list)
    for s in syms:
        by_cik[labels[s][1]].append(s)
    kept: list[str] = []
    dropped = 0
    for _, group in sorted(by_cik.items()):
        if len(group) == 1:
            kept.append(group[0])
            continue
        inc = sorted(s for s in group if s in incumbent_syms)
        pool = inc if inc else group
        pick = min(pool, key=lambda s: (-adv.get(s, 0.0), s))
        kept.append(pick)
        dropped += len(group) - 1
    return sorted(kept), dropped


def apply_sector_negative_screen(
    pool_syms: list[str],
    scores: dict[str, float],
    sec_map: dict[str, str],
    *,
    drop_q: float = DROP_Q,
    min_sector_n: int = MIN_SECTOR_N,
) -> tuple[list[str], dict[str, dict[str, int]]]:
    """Exclude the bottom floor(drop_q * n_s) issuers per sector (higher is preferred)."""
    by_sec: dict[str, list[str]] = defaultdict(list)
    for s in pool_syms:
        by_sec[sec_map[s]].append(s)
    kept: list[str] = []
    info: dict[str, dict[str, int]] = {}
    for sec, members in sorted(by_sec.items()):
        if len(members) < min_sector_n:
            kept.extend(members)
            info[sec] = {"total": len(members), "dropped": 0, "kept": len(members)}
            continue
        k_drop = int(np.floor(drop_q * len(members)))
        if k_drop <= 0 or len(members) - k_drop < 1:
            kept.extend(members)
            info[sec] = {"total": len(members), "dropped": 0, "kept": len(members)}
            continue
        ordered = sorted(members, key=lambda s: (float(scores[s]), s))
        kept.extend(ordered[k_drop:])
        info[sec] = {
            "total": len(members),
            "dropped": k_drop,
            "kept": len(members) - k_drop,
        }
    return sorted(kept), info


def downside_beta_scores(
    ret_window: np.ndarray, spy_window: np.ndarray, syms: list[str]
) -> tuple[dict[str, float], int]:
    """Negative downside beta on negative SPY sessions (higher = lower downside beta)."""
    neg = spy_window < 0.0
    neg_count = int(neg.sum())
    if neg_count < MIN_NEGATIVE_SESSIONS:
        return {}, neg_count
    rb_n = spy_window[neg]
    rb_nc = rb_n - rb_n.mean()
    vb = float(np.dot(rb_nc, rb_nc))
    if vb <= 1e-18:
        return {}, neg_count
    out: dict[str, float] = {}
    for col, s in enumerate(syms):
        r = ret_window[:, col]
        if np.isfinite(r).all():
            r_n = r[neg]
            out[s] = -float(np.dot(r_n - r_n.mean(), rb_nc) / vb)
    return out, neg_count


def require_inputs(dataset, end, identifier, *, start=None):
    if identifier in VOLUME_FORECAST_IDS:
        volume_forecasts.quarter_start(start or end)
    if identifier in ML_ENHANCED_IDS:
        ml_enhanced.quarter_start(start or end)
        macro_factors_data.require_inputs(dataset, end)
    dated_sectors.require_inputs(dataset, end)
    if (
        identifier == ACCRUAL_FILTERED
        and end > dated_sectors.SEED_END
        and not dataset.accrual_history
    ):
        raise ResearchError(low_accrual.MISSING)
    if identifier == PATIENT_HOLDERS:
        patient_holders_data.require_inputs(dataset, end)


class _Panel:
    def __init__(self, dataset, identifier):
        spy_bars = dataset.bars.get("SPY") or ()
        if not spy_bars:
            raise ResearchError("Enhanced indexing requires complete SPY history.")
        self.days = calendar.sessions(spy_bars[0].session, spy_bars[-1].session)
        cutoffs = {d: calendar.available_time(d) for d in self.days}
        self.day_idx = {d: i for i, d in enumerate(self.days)}
        self.syms = sorted(s for s in dataset.bars if s != "SPY")
        self.sym_idx = {s: i for i, s in enumerate(self.syms)}
        n_days, n_syms = len(self.days), len(self.syms)
        self.ret = np.full((n_days, n_syms), np.nan, dtype=np.float64)
        self.dvol = np.full((n_days, n_syms), np.nan, dtype=np.float64)
        self.vol = np.full((n_days, n_syms), np.nan, dtype=np.float64)
        self.spy_ret = np.full(n_days, np.nan, dtype=np.float64)
        need_ohlc = identifier in ML_ENHANCED_IDS
        if need_ohlc:
            self.adj_h = np.full((n_days, n_syms), np.nan, dtype=np.float64)
            self.adj_l = np.full((n_days, n_syms), np.nan, dtype=np.float64)
            self.adj_c = np.full((n_days, n_syms), np.nan, dtype=np.float64)
            self.ov_lret = np.full((n_days, n_syms), np.nan, dtype=np.float64)
            self.in_lret = np.full((n_days, n_syms), np.nan, dtype=np.float64)
            self.ohlc_ok = np.zeros((n_days, n_syms), dtype=bool)

        # H2 and J1 use ratios of consecutive SPY wealth levels. Replacing
        # these with direct returns can move a target across a rounding boundary.
        levels = total_return_levels(spy_bars)
        for i, (a, b) in enumerate(pairwise(spy_bars)):
            j = self.day_idx.get(b.session)
            if (
                not j
                or self.days[j - 1] != a.session
                or any(
                    row.available_at and row.available_at > cutoffs[row.session]
                    for row in (a, b)
                )
            ):
                continue
            gross = levels[i + 1] / levels[i]
            if identifier == DOWNSIDE_BETA_FILTERED:
                gross = float(
                    b.split
                    * (
                        b.close
                        + (b.research_dividend or b.dividend)
                        + b.research_distribution
                    )
                    / a.close
                )
            self.spy_ret[j] = gross - 1.0

        for j, sym in enumerate(self.syms):
            prev_b = None
            csp = 1.0
            for b in dataset.bars[sym]:
                i = self.day_idx.get(b.session)
                if i is None or (
                    b.available_at and b.available_at > cutoffs[b.session]
                ):
                    prev_b = None
                    continue
                c = float(b.close)
                v = float(b.volume)
                self.vol[i, j] = v
                self.dvol[i, j] = c * v if v > 0 else np.nan
                if need_ohlc:
                    sp = float(b.split)
                    if sp > 0 and isfinite(sp):
                        csp *= sp
                    o_f, h_f, l_f = float(b.open), float(b.high), float(b.low)
                    if (
                        o_f > 0
                        and h_f >= l_f > 0
                        and c > 0
                        and csp > 0
                        and isfinite(o_f * h_f * l_f * c)
                    ):
                        self.adj_h[i, j] = h_f / csp
                        self.adj_l[i, j] = l_f / csp
                        self.adj_c[i, j] = c / csp
                        self.in_lret[i, j] = float(np.log(c / o_f))
                        if (
                            prev_b is not None
                            and self.day_idx.get(prev_b.session) == i - 1
                            and prev_b.close > 0
                        ):
                            div_f = float(
                                (b.research_dividend or b.dividend)
                                + b.research_distribution
                            )
                            gov = sp * (o_f + div_f) / float(prev_b.close)
                            if gov > 0 and isfinite(gov):
                                self.ov_lret[i, j] = float(np.log(gov))
                                self.ohlc_ok[i, j] = True
                if prev_b is not None:
                    pi = self.day_idx.get(prev_b.session)
                    if pi == i - 1 and prev_b.close > 0:
                        gross = float(
                            b.split
                            * (
                                b.close
                                + (b.research_dividend or b.dividend)
                                + b.research_distribution
                            )
                            / prev_b.close
                        )
                        if isfinite(gross) and gross > 0:
                            self.ret[i, j] = gross - 1.0
                prev_b = b


def _resolve_labels(
    timeline, day: date, universe: set[str]
) -> dict[str, tuple[str, str]]:
    raw = timeline.at(calendar.close_time(day))
    out: dict[str, tuple[str, str]] = {}
    for s in sorted(universe):
        res = low_accrual.resolve(s, raw, day)
        if res is not None:
            sec, cik = res
            out[s] = (sec, cik.zfill(10))
    return out


class FilteredIndex:
    def __init__(self, dataset, identifier):
        self.identifier = identifier
        self.name = strategy(identifier)["name"]
        self.reports = (
            low_accrual.reports_by_issuer(dataset)
            if identifier == ACCRUAL_FILTERED
            else None
        )
        self.patient_waves = (
            patient_holders_data.merged_waves(dataset.patient_holders)
            if identifier == PATIENT_HOLDERS
            else None
        )
        self.dataset = dataset
        self.panel = _Panel(dataset, identifier)
        self.issues = research_data.indexed_issues(dataset)
        self.timeline = dated_sectors.SectorTimeline(
            (
                *dated_sectors.development_archive(),
                *(dataset.dated_sector_history or ()),
            )
        )
        self.volume_fits = None
        if identifier in QUARTERLY_VOLUME_IDS:
            self.volume_fits = volume_forecasts.QuarterlyFits(
                dataset,
                self.panel,
                self.issues,
                partial(_resolve_labels, self.timeline),
            )
        self.ml_fits = None
        if identifier in ML_ENHANCED_IDS:
            self.ml_fits = ml_enhanced.QuarterlyMLFits(
                dataset,
                self.panel,
                self.issues,
                partial(_resolve_labels, self.timeline),
                identifier,
            )
        self._seen_months: set[tuple[int, int]] = set()
        self.omit: tuple[str, ...] = ()
        self.variation: dict = {}

    def _scores(self, day, labels, symbols, returns, spy):
        """Return preference (high wins), source evidence, and screen diagnostics."""
        if self.identifier in ML_ENHANCED_IDS:
            return ml_enhanced.scores(
                self.identifier, day, symbols, labels, self.ml_fits
            )
        if self.identifier in VOLUME_FORECAST_IDS:
            stop = self.panel.day_idx[day] + 1
            cols = [self.panel.sym_idx[s] for s in symbols]
            dollars = self.panel.dvol[stop - len(returns) : stop, cols]
            return volume_forecasts.scores(
                self.identifier,
                day,
                symbols,
                returns,
                spy,
                dollars,
                quarterly=self.volume_fits,
            )
        if self.identifier == ACCRUAL_FILTERED:
            reports = {
                s: r
                for s in symbols
                if (
                    r := low_accrual.latest(
                        self.reports.get(labels[s][1].lstrip("0"), ()), day
                    )
                )
            }
            return {s: r["score"] for s, r in reports.items()}, reports, {}
        if self.identifier == EXPECTED_SHORTFALL:
            # P1 ranks signed tail returns high first. Display loss as a positive risk.
            count = ceil(0.05 * len(returns))
            tail = np.sort(returns, axis=0)[:count].mean(axis=0)
            scores = dict(zip(symbols, map(float, tail), strict=True))
            return (
                scores,
                {
                    s: {"expected_shortfall": -v, "tail_sessions": count}
                    for s, v in scores.items()
                },
                {},
            )
        if self.identifier == VOLATILITY_FILTERED:
            volatility = dict(zip(symbols, map(float, returns.std(axis=0))))
            return (
                {s: -v for s, v in volatility.items()},
                {s: {"daily_volatility": v} for s, v in volatility.items()},
                {},
            )
        if self.identifier == PATIENT_HOLDERS:
            found = patient_holders_data.latest_wave(self.patient_waves or {}, day)
            if found is None:
                return {}, {}, {}
            period, wave = found
            wscores = wave["scores"]
            avail = wave["avail"]
            scores = {
                s: float(wscores[s])
                for s in symbols
                if s in wscores and isfinite(float(wscores[s]))
            }
            return (
                scores,
                {
                    s: {
                        "holder_churn": -v,
                        "period": period,
                        "available": avail,
                    }
                    for s, v in scores.items()
                },
                {"f13_period": period, "f13_available": avail},
            )
        scores, count = downside_beta_scores(returns, spy, symbols)
        return (
            scores,
            {
                s: {"downside_beta": round(-v, 4), "downside_sessions": count}
                for s, v in scores.items()
            },
            {"downside_sessions": count},
        )

    def _reason(self, preference):
        if self.identifier in ML_ENHANCED_IDS:
            reason = (
                "High predicted volume spike"
                if self.identifier == EXTRATREES_VOLUME_SPIKE
                else "Severe predicted 10% active downside"
            )
            return f"{reason} (score {preference:.3f})"
        if self.identifier in VOLUME_FORECAST_IDS:
            reason = (
                "High predicted volume spike"
                if self.identifier in {VOLUME_SPIKE, QUARTERLY_SPIKE}
                else "Low predicted trading depth"
            )
            return f"{reason} (score {preference:.3f})"
        if self.identifier == EXPECTED_SHORTFALL:
            return f"High expected shortfall ({-preference:.2%})"
        if self.identifier == VOLATILITY_FILTERED:
            return f"High daily volatility ({-preference:.2%})"
        if self.identifier == ACCRUAL_FILTERED:
            return f"Low cash flow relative to earnings ({preference:.2%} of average assets)"
        if self.identifier == PATIENT_HOLDERS:
            return f"High institutional holder churn ({-preference:.1%})"
        return f"High downside beta ({-preference:.2f})"

    def decision(self, day: date, policy, previous: dict[str, Decimal], *, held=None):
        p = self.variation or {}
        base_sessions = (
            SEMICOV_SESSIONS if self.identifier == DOWNSIDE_SEMICOV else RETURN_SESSIONS
        )
        lookback = int(p.get("lookback", base_sessions))
        sig_lookback = int(p.get("sig_lookback", base_sessions))
        liq_win = int(p.get("liq_win", VOLUME_SESSIONS))
        liq_floor = float(p.get("liq_floor", MIN_DOLLAR_VOLUME))
        kappa = float(p.get("kappa", KAPPA))
        tau_one_way = float(p.get("tau_one_way", TAU_ONE_WAY))
        drop_q = float(p.get("drop_q", DROP_Q))
        omit_issuers = frozenset(str(x).lstrip("0") for x in (self.omit or ()))

        idx = self.panel.day_idx.get(day)
        if idx is None or idx < max(lookback, sig_lookback):
            raise ResearchError(
                f"{self.name} requires {max(lookback, sig_lookback)} earlier trading sessions."
            )
        ym = (day.year, day.month)
        first_of_month = ym not in self._seen_months
        self._seen_months.add(ym)

        universe = membership.eligible(self.dataset, day)
        labels = _resolve_labels(self.timeline, day, universe)
        bad = research_data.blocked_inputs(
            self.dataset,
            universe | {"SPY"},
            self.panel.days[idx - lookback],
            day,
            "ex_date",
            issue_index=self.issues,
        )
        if (
            "SPY" in bad
            or not np.isfinite(self.panel.spy_ret[idx - lookback + 1 : idx + 1]).all()
        ):
            raise ResearchError("Enhanced indexing requires complete SPY history.")

        need_reb = first_of_month or not previous
        if not need_reb:
            for hs in previous:
                if (
                    (held is not None and hs not in held)
                    or hs not in universe
                    or hs not in labels
                    or hs in bad
                    or labels[hs][1].lstrip("0") in omit_issuers
                ):
                    need_reb = True
                    break
        if not need_reb and self.identifier == DOWNSIDE_BETA_FILTERED:
            return None

        # Count usable listings before share-class consolidation or issuer stress.
        assessed = 0
        usable_mkt: list[str] = []
        adv: dict[str, float] = {}
        excluded: list[dict[str, str]] = []
        for s in sorted(universe):
            if s not in labels:
                excluded.append(
                    {"symbol": s, "reason": "Missing dated sector or issuer"}
                )
                continue
            if s in bad:
                excluded.append({"symbol": s, "reason": "Unverified price or action"})
                continue
            j = self.panel.sym_idx.get(s)
            if j is None:
                excluded.append({"symbol": s, "reason": "Missing price history"})
                continue
            r_slc = self.panel.ret[idx - lookback + 1 : idx + 1, j]
            if len(r_slc) != lookback or not np.isfinite(r_slc).all():
                excluded.append(
                    {
                        "symbol": s,
                        "reason": f"Incomplete {lookback}-session returns",
                    }
                )
                continue
            assessed += 1
            if not np.isfinite(self.panel.vol[idx, j]) or self.panel.vol[idx, j] <= 0:
                excluded.append({"symbol": s, "reason": "Zero volume on decision date"})
                continue
            dv_slc = self.panel.dvol[idx - liq_win + 1 : idx + 1, j]
            pos_dv = dv_slc[np.isfinite(dv_slc) & (dv_slc > 0)]
            if len(pos_dv) < 10:
                excluded.append(
                    {"symbol": s, "reason": "Insufficient liquidity history"}
                )
                continue
            med_dv = float(np.median(pos_dv))
            if med_dv < liq_floor:
                excluded.append(
                    {"symbol": s, "reason": "Below $20M median dollar volume"}
                )
                continue
            adv[s] = med_dv
            usable_mkt.append(s)

        sig_i0 = idx - sig_lookback + 1
        sig_cols = [self.panel.sym_idx[s] for s in usable_mkt]
        ret_sig = self.panel.ret[sig_i0 : idx + 1, :][:, sig_cols]
        spy_sig = self.panel.spy_ret[sig_i0 : idx + 1]
        if self.identifier == DOWNSIDE_SEMICOV:
            # No sector exclusion screen: fit covariance tracker across all deduplicated
            # issuers strictly on negative-SPY sessions within the 504-session window.
            raw_sig, evidence, diagnostics = self._scores(
                day, labels, usable_mkt, ret_sig, spy_sig
            )
            if usable_mkt and not all(s in raw_sig for s in usable_mkt):
                raise ResearchError(
                    f"{self.name} needs at least {MIN_NEGATIVE_SESSIONS} negative SPY sessions with non-zero variance."
                )
            usable_sig = list(usable_mkt)
        else:
            raw_sig, evidence, diagnostics = self._scores(
                day, labels, usable_mkt, ret_sig, spy_sig
            )
            usable_sig = []
            for s in usable_mkt:
                if s not in raw_sig or not isfinite(raw_sig[s]):
                    reason = (
                        "Missing or stale annual filing"
                        if self.reports is not None
                        else "Missing or stale Form 13F churn score"
                        if self.patient_waves is not None
                        else "Incomplete OHLC, volume, or macro history"
                        if self.identifier in ML_ENHANCED_IDS
                        else "Incomplete volume or return history"
                        if self.identifier in VOLUME_FORECAST_IDS
                        else "Missing return signal"
                    )
                    excluded.append({"symbol": s, "reason": reason})
                else:
                    usable_sig.append(s)
        if self.identifier != DOWNSIDE_BETA_FILTERED:
            assessed = len(usable_sig)
        if not universe or assessed * 100 < 95 * len(universe):
            hint = (
                " Check original annual SEC filings."
                if self.reports is not None
                else " Refresh patient-holder 13F inputs in Data."
                if self.patient_waves is not None
                else ""
            )
            raise ResearchError(
                f"{self.name} on {day} has complete inputs for {assessed} of {len(universe)} members. "
                f"At least 95% is required. Check price history, liquidity and dated sectors.{hint}"
            )
        if not need_reb:
            return None
        if omit_issuers:
            omitted = {
                s for s in usable_sig if labels[s][1].lstrip("0") in omit_issuers
            }
            excluded.extend(
                {"symbol": s, "reason": "Excluded issuer"} for s in sorted(omitted)
            )
            usable_sig = [s for s in usable_sig if s not in omitted]

        inc_syms = set(previous.keys())
        dedup_syms, mc_drop = dedup_by_cik(usable_sig, labels, adv, inc_syms)
        sec_map = {s: labels[s][0] for s in dedup_syms}
        if self.identifier == DOWNSIDE_SEMICOV:
            pool_syms = dedup_syms
            by_sec_cnt: dict[str, int] = defaultdict(int)
            for s in dedup_syms:
                by_sec_cnt[sec_map[s]] += 1
            sec_info = {
                sec: {"total": n, "dropped": 0, "kept": n}
                for sec, n in by_sec_cnt.items()
            }
        else:
            pool_syms, sec_info = apply_sector_negative_screen(
                dedup_syms, raw_sig, sec_map, drop_q=drop_q, min_sector_n=MIN_SECTOR_N
            )
        if len(pool_syms) < policy.positions:
            raise ResearchError(
                f"{self.name} needs at least {policy.positions} eligible issuers after screening."
            )
        pool_set = set(pool_syms)

        cols = [self.panel.sym_idx[s] for s in pool_syms]
        ret_qp = self.panel.ret[idx - lookback + 1 : idx + 1, :][:, cols]
        spy_qp = self.panel.spy_ret[idx - lookback + 1 : idx + 1]
        if self.identifier == DOWNSIDE_SEMICOV:
            neg_mask = spy_qp < 0.0
            if int(neg_mask.sum()) < MIN_NEGATIVE_SESSIONS:
                raise ResearchError(
                    f"{self.name} needs at least {MIN_NEGATIVE_SESSIONS} negative SPY sessions."
                )
            ret_qp = ret_qp[neg_mask]
            spy_qp = spy_qp[neg_mask]
        pool_secs = [labels[s][0] for s in pool_syms]
        pool_sec_map = {s: labels[s][0] for s in pool_syms}

        raw_w, opt_info = optimize_tracking_portfolio(
            ret_qp,
            spy_qp,
            pool_syms,
            pool_secs,
            {s: float(w) for s, w in previous.items()},
            kappa=kappa,
            tau_one_way=tau_one_way,
            max_pos=int(policy.positions),
            max_w=float(policy.max_weight),
            sector_cap=float(policy.sector_cap),
            max_invested=float(ONE - policy.cash_reserve),
        )
        targets = quantize_weights(raw_w, pool_sec_map, policy)

        # Reverse the exclusion order so that retained ties have better ranks.
        sec_ranks: dict[str, int] = {}
        by_sec: dict[str, list[str]] = defaultdict(list)
        for s in dedup_syms:
            by_sec[sec_map[s]].append(s)
        for members in by_sec.values():
            for pos, s in enumerate(
                sorted(members, key=lambda x: (raw_sig[x], x), reverse=True), start=1
            ):
                sec_ranks[s] = pos

        ranked = [
            RankedStock(
                symbol=s,
                sector=sec_map[s],
                score=raw_sig[s]
                if self.identifier == ACCRUAL_FILTERED
                or self.identifier in VOLUME_FORECAST_IDS
                or self.identifier in ML_ENHANCED_IDS
                else -raw_sig[s],
                components={
                    "cik": labels[s][1],
                    "issuer": labels[s][1].lstrip("0"),
                    **evidence[s],
                    "sector_rank": sec_ranks[s],
                    "sector_count": sec_info[sec_map[s]]["total"],
                    "sector_dropped": sec_info[sec_map[s]]["dropped"],
                    "kept": s in pool_set,
                    "target_weight": float(targets.get(s, ZERO)),
                },
            )
            for s in sorted(
                pool_syms,
                key=lambda x: (
                    0 if x in targets else 1,
                    -float(targets.get(x, ZERO)),
                    -raw_sig[x],
                    x,
                ),
            )
        ]
        # Record screened-out issuers in exclusions for audit transparency
        for s in sorted(set(dedup_syms) - pool_set):
            excluded.append(
                {
                    "symbol": s,
                    "reason": f"{self._reason(raw_sig[s])} in {sec_map[s]}",
                }
            )
        audit = {
            "members": len(universe),
            "assessed": assessed,
            "usable_market": len(usable_mkt),
            "dedup_issuers": len(dedup_syms),
            "duplicate_classes_dropped": mc_drop,
            "screened_pool": len(pool_syms),
            "dropped_count": len(dedup_syms) - len(pool_syms),
            **diagnostics,
            "pred_te": opt_info["pred_te"],
            "lw_delta": opt_info["delta"],
        }
        return ranked, excluded, targets, [], audit

    def weekly_review(self, latest_day: date, policy):
        require_inputs(self.dataset, latest_day, self.identifier)
        proposal = None
        previous: dict[str, Decimal] = {}
        reviewed = None
        start_floor = (
            date(2019, 1, 2)
            if self.panel.days[0] <= date(2018, 1, 1)
            else self.panel.days[0]
        )
        base_sessions = (
            SEMICOV_SESSIONS if self.identifier == DOWNSIDE_SEMICOV else RETURN_SESSIONS
        )
        for day in calendar.weekly_review_sessions(
            self.panel.days, latest_day, base_sessions + 1
        ):
            if day >= start_floor and calendar.is_week_end(day):
                step = self.decision(day, policy, previous)
                if step is not None:
                    proposal = step
                    previous = step[2]
                reviewed = day
        if proposal is None or reviewed is None:
            raise ResearchError(
                f"{self.name} needs a completed week with {base_sessions} prior sessions."
            )
        return reviewed, proposal
