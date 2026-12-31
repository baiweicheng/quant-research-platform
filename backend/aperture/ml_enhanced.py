"""Quarterly walk-forward ML screens (Extra-Trees Volume Spike & Pinball-Q10 GBDT).

Pure Python + NumPy port matching the frozen D-266 C kernels bit-for-bit (splitmix64 PRNG,
float32 quantile bins, exact BFS tree construction). Zero external ML deps or binaries.
"""

from __future__ import annotations

import bisect
import hashlib
import math
from collections import deque
from datetime import date, timedelta
from functools import lru_cache
from itertools import pairwise

import numpy as np

from . import (
    calendar,
    lifecycles,
    macro_factors_data,
    membership,
    research_data,
)
from .domain import (
    EXTRATREES_VOLUME_SPIKE,
    PINBALL_GBDT_TAIL,
    ResearchError,
)

BASE_SEED = 20261231
FIRST_FEATURE = date(2017, 3, 31)
START = date(2019, 1, 2)
HISTORY_ERROR = (
    "Quarterly ML strategies need dated membership from March 2017 and "
    "253 price sessions by March 31, 2017. Use a full historical S&P 500 snapshot."
)
CANDIDATE_KEYS = {
    EXTRATREES_VOLUME_SPIKE: "ah5_et_vol_spike_screen",
    PINBALL_GBDT_TAIL: "ak5_gbdt_q10_act_scr",
}
STOCK_FEATURE_COUNT = 39
MACRO_FEATURE_COUNT = 5
FEATURE_COUNT = 44
_M64 = 0xFFFFFFFFFFFFFFFF


def _cid_seed(cid: str, quarter: date) -> int:
    return int.from_bytes(
        hashlib.sha256(f"{BASE_SEED}:{cid}:{quarter}".encode()).digest()[:8], "little"
    )


def _rng_next(state: int) -> tuple[int, int]:
    state = (state + 0x9E3779B97F4A7C15) & _M64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _M64
    return state, (z ^ (z >> 31)) & _M64


def _rng_u01(state: int) -> tuple[int, float]:
    state, val = _rng_next(state)
    return state, (val >> 11) * (1.0 / 9007199254740992.0)


def quarter_start(day: date) -> date:
    if day < START:
        raise ResearchError(
            "Quarterly ML strategies require dates from January 2, 2019 onward."
        )
    return date(day.year, (day.month - 1) // 3 * 3 + 1, 1)


@lru_cache(maxsize=128)
def _month_ends(quarter: date) -> tuple[date, ...]:
    days = calendar.sessions(FIRST_FEATURE, quarter - timedelta(days=1))
    return tuple({(d.year, d.month): d for d in days}.values())


def _midrank(values: np.ndarray) -> np.ndarray:
    ordered = np.sort(values)
    left = np.searchsorted(ordered, values)
    right = np.searchsorted(ordered, values, side="right")
    return (left + right - len(values)) * (math.sqrt(3.0) / len(values))


def _abdi_ranaldo_pos(hc: np.ndarray, lc: np.ndarray, cc: np.ndarray) -> np.ndarray:
    h, l, c = np.log(hc), np.log(lc), np.log(cc)
    eta = 0.5 * (h + l)
    prod = (c[:-1] - eta[:-1]) * (c[:-1] - eta[1:])
    return np.mean(2.0 * np.sqrt(np.maximum(0.0, prod)), axis=0)


def _corwin_schultz_pos(hc: np.ndarray, lc: np.ndarray, cc: np.ndarray) -> np.ndarray:
    h1, l1 = hc[1:].copy(), lc[1:].copy()
    c0, h0, l0 = cc[:-1], hc[:-1], lc[:-1]
    up = c0 > h1
    dn = c0 < l1
    h1 = np.where(up, c0, h1)
    l1 = np.where(up, l1 + (c0 - hc[1:]), l1)
    l1 = np.where(dn, c0, l1)
    h1 = np.where(dn, h1 - (lc[1:] - c0), h1)
    lh0 = np.log(np.maximum(h0 / l0, 1.0))
    lh1 = np.log(np.maximum(h1 / l1, 1.0))
    beta = lh0 * lh0 + lh1 * lh1
    gamma = np.log(np.maximum(np.maximum(h0, h1) / np.minimum(l0, l1), 1.0)) ** 2
    denom = 3.0 - 2.0 * math.sqrt(2.0)
    alpha = (np.sqrt(2.0 * beta) - np.sqrt(beta)) / denom - np.sqrt(gamma / denom)
    ea = np.exp(np.clip(alpha, -10.0, 2.0))
    return np.mean(np.maximum(0.0, 2.0 * (ea - 1.0) / (1.0 + ea)), axis=0)


def _mv_beta(
    y_mat: np.ndarray, x_cols: np.ndarray, target_col: int, min_obs: int = 100
) -> np.ndarray:
    valid = np.isfinite(x_cols).all(axis=1)
    xv = x_cols[valid]
    yv = y_mat[valid]
    if xv.shape[0] < min_obs:
        raise ResearchError(
            f"Only {xv.shape[0]} aligned observations for macro regression (need {min_obs})."
        )
    xtx = xv.T @ xv
    pinv_x = np.linalg.solve(xtx + 1e-12 * np.eye(xtx.shape[0]), xv.T)
    return (pinv_x @ yv)[target_col]


def _aligned_fred(
    raw_map: dict[str, float], days: list[date], *, log_chg: bool
) -> tuple[np.ndarray, np.ndarray]:
    n = len(days)
    dif = np.full(n, np.nan, dtype=np.float64)
    ff = np.full(n, np.nan, dtype=np.float64)
    prev = None
    for i, d in enumerate(days):
        v = raw_map.get(str(d))
        if v is not None and math.isfinite(v):
            ff[i] = v
            if prev is not None:
                if log_chg and v > 0 and prev > 0:
                    dif[i] = math.log(v / prev)
                elif not log_chg:
                    dif[i] = v - prev
            prev = v
        elif prev is not None:
            ff[i] = prev
    return dif, ff


def _rolling_z(arr: np.ndarray, win: int = 252, min_obs: int = 126) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        lo = max(0, i - win + 1)
        w = arr[lo : i + 1]
        ok = w[np.isfinite(w)]
        if ok.size >= min_obs and math.isfinite(arr[i]):
            sd = float(ok.std())
            if sd > 1e-12:
                out[i] = max(-3.0, min(3.0, (float(arr[i]) - float(ok.mean())) / sd))
            else:
                out[i] = 0.0
    return out


class MacroContext:
    """Aligned causal FRED + Ken French FF5 arrays over one snapshot's session calendar."""

    def __init__(self, panel, extension: dict | None):
        data = macro_factors_data.merged_data(extension)
        fred = data["fred"]
        ff5_map = data["ff5"]
        days = panel.days
        n = len(days)
        self.fred_through = min(max(fred[s]) for s in macro_factors_data.FRED_SERIES)
        self.ff5_through = max(ff5_map)

        def_sp = {
            ds: fred["DBAA"][ds] - fred["DAAA"][ds]
            for ds in fred["DBAA"]
            if ds in fred["DAAA"]
        }
        self.d_vix, vix_ff = _aligned_fred(fred["VIXCLS"], days, log_chg=True)
        self.d_credit, cr_ff = _aligned_fred(def_sp, days, log_chg=False)
        self.d_real, rr_ff = _aligned_fred(fred["DFII10"], days, log_chg=False)
        _, ts_ff = _aligned_fred(fred["T10Y2Y"], days, log_chg=False)

        rr_chg21 = np.full(n, np.nan, dtype=np.float64)
        rr_chg21[21:] = rr_ff[21:] - rr_ff[:-21]

        self.z_vix = _rolling_z(vix_ff, 252, 126)
        self.z_credit = _rolling_z(cr_ff, 252, 126)
        self.z_term = _rolling_z(ts_ff, 252, 126)
        self.z_rr_chg = _rolling_z(rr_chg21, 252, 126)

        # Row-by-row finite entries only -> bit-exact under prefix truncation.
        cs_sd = np.full(n, np.nan, dtype=np.float64)
        for i in range(n):
            fin = panel.ret[i, np.isfinite(panel.ret[i])]
            if fin.size >= 20:
                cs_sd[i] = float(np.std(fin))
        cs_sd_21 = np.full(n, np.nan, dtype=np.float64)
        for i in range(20, n):
            w = cs_sd[i - 20 : i + 1]
            if np.isfinite(w).sum() >= 10:
                cs_sd_21[i] = float(np.nanmean(w))
        self.z_disp = _rolling_z(cs_sd_21, 252, 126)

        ff_days, ff_idx, ff_rows = [], [], []
        for i, d in enumerate(days):
            fv = ff5_map.get(str(d))
            if fv is not None:
                ff_days.append(d.toordinal())
                ff_idx.append(i)
                ff_rows.append((1.0, fv[0], fv[1], fv[2], fv[3], fv[4]))
        self.ff5_days_ord = ff_days
        self.ff5_idx = np.array(ff_idx, dtype=np.int32)
        self.ff5_mat = np.array(ff_rows, dtype=np.float64)


def compute_features(
    panel,
    macro: MacroContext,
    day: date,
    symbols: list[str],
    labels: dict[str, tuple[str, str]],
    *,
    n: int = 252,
    m: int = 21,
) -> tuple[list[str], np.ndarray]:
    """Compute exact 44-feature causal matrix on `day` for eligible `symbols`."""
    t = panel.day_idx[day] + 1
    lag_end = t - 2
    if lag_end < n:
        raise ResearchError(f"Insufficient FRED lag history at {day}.")
    cols = np.array([panel.sym_idx[s] for s in symbols], dtype=int)
    x = panel.ret[t - n : t, cols]
    v = panel.dvol[t - n : t, cols]
    y = panel.spy_ret[t - n : t, None]
    if not np.isfinite(y).all() or float(y.var()) <= 0.0:
        raise ResearchError(f"Invalid SPY return window at {day}.")

    ff_cut = (day - timedelta(days=macro_factors_data.FF5_LAG_DAYS)).toordinal()
    ff_hi = bisect.bisect_right(macro.ff5_days_ord, ff_cut)
    ff_win = min(210, ff_hi)
    if ff_win < 150:
        raise ResearchError(
            f"Insufficient Ken French FF5 history at {day} ({ff_win} sessions)."
        )
    ff_rows = macro.ff5_idx[ff_hi - ff_win : ff_hi]
    ff_x = macro.ff5_mat[ff_hi - ff_win : ff_hi]
    ff_y = panel.ret[np.ix_(ff_rows, cols)]

    ok = (
        np.isfinite(x).all(0)
        & np.isfinite(v).all(0)
        & (v > 0).all(0)
        & (x > -1).all(0)
        & panel.ohlc_ok[t - n : t, cols].all(0)
        & (x.std(0) > 1e-12)
        & np.isfinite(ff_y).all(0)
        & ((x < 0).sum(0) >= 5)
        & ((x > 0).sum(0) >= 5)
    )
    sy = [s for s, b in zip(symbols, ok, strict=True) if b]
    if len(sy) < 2:
        return [], np.empty((0, FEATURE_COUNT), dtype=np.float64)
    cols = cols[ok]
    x = x[:, ok]
    v = v[:, ok]
    ff_y = ff_y[:, ok]
    n_u = len(sy)

    # A. Volatility & Dispersion (6)
    vol_n = x.std(0)
    vol_m = x[-m:].std(0)
    vol_63 = x[-min(n, 3 * m) :].std(0)
    cs1 = np.vstack([np.zeros((1, n_u)), np.cumsum(x, axis=0)])
    cs2 = np.vstack([np.zeros((1, n_u)), np.cumsum(x * x, axis=0)])
    rm = (cs1[m:] - cs1[:-m]) / m
    rv = np.maximum(0.0, (cs2[m:] - cs2[:-m]) / m - rm * rm)
    vol_of_vol = np.sqrt(rv).std(0)
    down_semivol = np.sqrt(np.mean(np.minimum(x, 0.0) ** 2, axis=0))
    up_semivol = np.sqrt(np.mean(np.maximum(x, 0.0) ** 2, axis=0))

    # B. Tails, Drawdown & Higher Moments (5)
    min_ret = x.min(0)
    max_ret = x.max(0)
    cvar95 = np.sort(x, axis=0)[: max(1, n // 20)].mean(0)
    xc = x - x.mean(0, keepdims=True)
    skew = (xc**3).mean(0) / np.maximum(vol_n**3, 1e-18)
    w_lvl = np.vstack([np.ones((1, n_u)), np.cumprod(1.0 + x, axis=0)])
    mdd_n = (w_lvl / np.maximum.accumulate(w_lvl, axis=0) - 1.0).min(0)

    # C. Market Exposure & Tracking (5)
    yc = y - y.mean()
    y_var = float(np.mean(yc * yc))
    beta = (yc * x).mean(0) / y_var
    dn_mask = y[:, 0] < 0.0
    yd = y[dn_mask] - y[dn_mask].mean()
    down_beta = (yd * x[dn_mask]).mean(0) / float(np.mean(yd * yd))
    idio_vol = (x - beta * y).std(0)
    te_n = (x - y).std(0)
    corr_spy = np.clip(beta * math.sqrt(y_var) / vol_n, -1.0, 1.0)

    # D. Trend, Reversal & Path Smoothness (6)
    mid = n // 2
    lr = np.log1p(x)
    mom_12_1 = lr[:-m].sum(0)
    mom_12_7 = lr[:-mid].sum(0)
    mom_6_1 = lr[-mid:-m].sum(0)
    rev_1m = lr[-m:].sum(0)
    dist_52w_hi = np.log(w_lvl[-1] / np.maximum(w_lvl.max(0), 1e-12))
    frac_pos_12_1 = (x[:-m] > 0.0).mean(0)

    # E. OHLC Microstructure & Session Split (5)
    ah = panel.adj_h[t - n : t, cols]
    al = panel.adj_l[t - n : t, cols]
    ac = panel.adj_c[t - n : t, cols]
    parkinson_vol = np.sqrt(
        np.mean(np.log(ah / al) ** 2, axis=0) / (4.0 * math.log(2.0))
    )
    abdi_ranaldo = _abdi_ranaldo_pos(ah, al, ac)
    corwin_schultz = _corwin_schultz_pos(ah, al, ac)
    overnight_mean = panel.ov_lret[t - n : t, cols].mean(0)
    intraday_mean = panel.in_lret[t - n : t, cols].mean(0)

    # F. Liquidity & Volume Dynamics (5)
    med_dvol = np.median(v, axis=0)
    dvol_ratio = np.median(v[-m:], axis=0) / med_dvol
    ai = np.abs(x) / v
    amihud = ai.mean(0)
    amihud_shock = ai[-m:].mean(0) / np.maximum(amihud, 1e-24)
    neg_m, pos_m = x < 0.0, x > 0.0
    dn_ai = (ai * neg_m).sum(0) / neg_m.sum(0)
    up_ai = (ai * pos_m).sum(0) / pos_m.sum(0)
    down_up_amihud = np.log(np.maximum(dn_ai, 1e-24) / np.maximum(up_ai, 1e-24))

    # G. Correlation-Network Topology (2)
    z_mat = xc / vol_n[None, :]
    corr_mat = np.clip((z_mat.T @ z_mat) / n, -1.0, 1.0)
    np.fill_diagonal(corr_mat, 0.0)
    mean_peer_corr = corr_mat.sum(1) / max(n_u - 1, 1)
    sec_list = [labels[s][0] for s in sy]
    sec_peer_corr = np.empty(n_u, dtype=np.float64)
    sec_groups: dict[str, list[int]] = {}
    for i_s, sc in enumerate(sec_list):
        sec_groups.setdefault(sc, []).append(i_s)
    for idxs in sec_groups.values():
        if len(idxs) <= 1:
            sec_peer_corr[idxs[0]] = mean_peer_corr[idxs[0]]
        else:
            ia = np.array(idxs, dtype=int)
            sec_peer_corr[ia] = corr_mat[np.ix_(ia, ia)].sum(1) / (len(ia) - 1)

    # H. Cross-Asset Macro & Factor Betas (5)
    xr_lag = panel.ret[lag_end - n : lag_end, cols]
    yr_lag = panel.spy_ret[lag_end - n : lag_end]
    ones_n = np.ones(n, dtype=np.float64)
    row_ok = np.isfinite(xr_lag).all(1) & np.isfinite(yr_lag)
    vix_x = np.column_stack([ones_n, yr_lag, macro.d_vix[lag_end - n : lag_end]])
    cr_x = np.column_stack([ones_n, yr_lag, macro.d_credit[lag_end - n : lag_end]])
    rr_x = np.column_stack([ones_n, yr_lag, macro.d_real[lag_end - n : lag_end]])
    for mat in (vix_x, cr_x, rr_x):
        mat[~row_ok, :] = np.nan
    vix_beta = _mv_beta(xr_lag, vix_x, 2)
    credit_beta = _mv_beta(xr_lag, cr_x, 2)
    real_rate_beta = _mv_beta(xr_lag, rr_x, 2)

    xtx = ff_x.T @ ff_x
    b_ff = np.linalg.solve(xtx + 1e-12 * np.eye(xtx.shape[0]), ff_x.T) @ ff_y
    hml_beta, rmw_beta = b_ff[3], b_ff[4]

    x_stock = np.stack(
        [
            vol_n,
            vol_m,
            vol_63,
            vol_of_vol,
            down_semivol,
            up_semivol,
            min_ret,
            max_ret,
            cvar95,
            skew,
            mdd_n,
            beta,
            down_beta,
            idio_vol,
            te_n,
            corr_spy,
            mom_12_1,
            mom_12_7,
            mom_6_1,
            rev_1m,
            dist_52w_hi,
            frac_pos_12_1,
            parkinson_vol,
            abdi_ranaldo,
            corwin_schultz,
            overnight_mean,
            intraday_mean,
            med_dvol,
            dvol_ratio,
            amihud,
            amihud_shock,
            down_up_amihud,
            mean_peer_corr,
            sec_peer_corr,
            vix_beta,
            credit_beta,
            real_rate_beta,
            rmw_beta,
            hml_beta,
        ],
        axis=1,
    )
    if not np.isfinite(x_stock).all():
        raise ResearchError(f"Non-finite stock feature encountered on {day}.")
    x_stock_r = np.column_stack(
        [_midrank(x_stock[:, k]) for k in range(STOCK_FEATURE_COUNT)]
    )

    mi = lag_end - 1
    macro_vec = np.array(
        [
            macro.z_vix[mi],
            macro.z_credit[mi],
            macro.z_term[mi],
            macro.z_rr_chg[mi],
            macro.z_disp[t - 1],
        ],
        dtype=np.float64,
    )
    if not np.isfinite(macro_vec).all():
        raise ResearchError(
            f"Macro/factor inputs are incomplete on {day}. Refresh macro and factor inputs in Data."
        )
    x_macro = np.broadcast_to(macro_vec[None, :], (n_u, MACRO_FEATURE_COUNT)).copy()
    return sy, np.hstack([x_stock_r, x_macro])


def _predict_trees(
    xq: np.ndarray,
    trees: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    init_val: float,
    scale: float,
    max_depth: int,
) -> np.ndarray:
    xqf = np.ascontiguousarray(xq, dtype=np.float32)
    n = xqf.shape[0]
    acc = np.zeros(n, dtype=np.float64)
    for feat_a, left_a, right_a, thr_a, val_a in trees:
        cur = np.zeros(n, dtype=np.int32)
        for _ in range(max_depth):
            active = left_a[cur] != -1
            if not active.any():
                break
            ai = np.flatnonzero(active)
            go_l = xqf[ai, feat_a[cur[ai]]] <= thr_a[cur[ai]]
            cur[ai] = np.where(go_l, left_a[cur[ai]], right_a[cur[ai]])
        acc += val_a[cur]
    return init_val + scale * acc


def fit_extra_trees(
    x: np.ndarray,
    y: np.ndarray,
    *,
    n_trees: int = 80,
    max_depth: int = 5,
    min_leaf: int = 80,
    max_features: int = 7,
    seed: int = 42,
):
    """Bit-exact pure-NumPy port of D-266 Geurts et al. (2006) Extra-Trees."""
    xf = np.ascontiguousarray(x, dtype=np.float32)
    xf_t = np.ascontiguousarray(xf.T)
    yd = np.ascontiguousarray(y, dtype=np.float64)
    n, p = xf.shape
    max_nodes = (1 << (max_depth + 1)) - 1
    st = seed & _M64
    trees = []
    base_idx = np.arange(n, dtype=np.int32)
    for _t in range(n_trees):
        nodes = []
        queue = deque([(base_idx, 0)])
        while queue:
            ridx, dep = queue.popleft()
            cnt = ridx.size
            s_val = float(yd[ridx].sum())
            nid = len(nodes)
            nodes.append([-1, -1, -1, np.float32(0.0), s_val / cnt])
            if (
                dep >= max_depth
                or cnt < 2 * min_leaf
                or len(nodes) + len(queue) + 2 > max_nodes
            ):
                continue
            feat_sel = list(range(p))
            for f in range(max_features):
                st, rv = _rng_next(st)
                j = f + (rv % (p - f))
                feat_sel[f], feat_sel[j] = feat_sel[j], feat_sel[f]
            parent_score = (s_val * s_val) / cnt
            best_gain = 1e-12
            best_f = -1
            best_thr = np.float32(0.0)
            yr = yd[ridx]
            for f in feat_sel[:max_features]:
                col = xf_t[f, ridx]
                fmin = float(col.min())
                fmax = float(col.max())
                if fmax <= fmin + 1e-7:
                    continue
                st, u = _rng_u01(st)
                thr = np.float32(
                    np.float32(fmin) + np.float32(u) * np.float32(fmax - fmin)
                )
                mask = col <= thr
                cl = int(mask.sum())
                cr = cnt - cl
                if cl < min_leaf or cr < min_leaf:
                    continue
                sl = float(yr[mask].sum())
                sr = s_val - sl
                gain = (sl * sl) / cl + (sr * sr) / cr - parent_score
                if gain > best_gain:
                    best_gain = gain
                    best_f = f
                    best_thr = thr
            if best_f < 0:
                continue
            mask = xf_t[best_f, ridx] <= best_thr
            rl = ridx[mask]
            rr = ridx[~mask]
            if rl.size < min_leaf or rr.size < min_leaf:
                continue
            lc = nid + len(queue) + 1
            rc = lc + 1
            nodes[nid][0] = best_f
            nodes[nid][1] = lc
            nodes[nid][2] = rc
            nodes[nid][3] = best_thr
            queue.append((rl, dep + 1))
            queue.append((rr, dep + 1))
        trees.append(
            (
                np.array([nd[0] for nd in nodes], dtype=np.int32),
                np.array([nd[1] for nd in nodes], dtype=np.int32),
                np.array([nd[2] for nd in nodes], dtype=np.int32),
                np.array([nd[3] for nd in nodes], dtype=np.float32),
                np.array([nd[4] for nd in nodes], dtype=np.float64),
            )
        )
    scale = 1.0 / n_trees
    return lambda xq: _predict_trees(xq, trees, 0.0, scale, max_depth)


def fit_gbdt_pinball_q10(
    x: np.ndarray,
    y: np.ndarray,
    *,
    tau: float = 0.10,
    eps: float = 0.02,
    n_trees: int = 45,
    max_depth: int = 3,
    lr: float = 0.05,
    reg_lambda: float = 25.0,
    min_child_w: float = 5.0,
    subsample: float = 0.8,
    colsample: float = 0.6,
    max_step: float = 0.25,
    n_bins: int = 32,
    seed: int = 42,
):
    """Bit-exact pure-NumPy port of D-266 Smooth-Pinball Q10 histogram GBDT."""
    xf = np.ascontiguousarray(x, dtype=np.float32)
    yd = np.ascontiguousarray(y, dtype=np.float64)
    n, p = xf.shape
    qs = np.linspace(0.0, 1.0, n_bins + 1)[1:-1]
    edges = np.ascontiguousarray(np.quantile(xf, qs, axis=0).T.astype(np.float32))
    x_bin_t = np.ascontiguousarray(
        np.vstack(
            [
                np.searchsorted(edges[f], xf[:, f], side="left").astype(np.uint8)
                for f in range(p)
            ]
        )
    )
    eps2 = eps * eps
    init_val = float(np.quantile(yd, tau))
    pred = np.full(n, init_val, dtype=np.float64)
    n_sub = max(1, min(n, math.floor(subsample * n)))
    n_col = max(1, min(p, math.floor(colsample * p)))
    max_nodes = (1 << (max_depth + 1)) - 1
    st = seed & _M64
    trees = []
    for _t in range(n_trees):
        r = yd - pred
        s = np.sqrt(r * r + eps2)
        g = (0.5 - tau) - 0.5 * (r / s)
        h = np.maximum(0.5 * eps2 / (s * s * s), 1e-4)

        row_pool = list(range(n))
        if n_sub < n:
            for i in range(n_sub):
                st, rv = _rng_next(st)
                j = i + (rv % (n - i))
                row_pool[i], row_pool[j] = row_pool[j], row_pool[i]
        rows0 = np.array(row_pool[:n_sub], dtype=np.int32)

        feat_pool = list(range(p))
        if n_col < p:
            for f in range(n_col):
                st, rv = _rng_next(st)
                j = f + (rv % (p - f))
                feat_pool[f], feat_pool[j] = feat_pool[j], feat_pool[f]
        feats = feat_pool[:n_col]

        nodes = []
        queue = deque([(rows0, 0)])
        while queue:
            ridx, dep = queue.popleft()
            big_g = float(g[ridx].sum())
            big_h = float(h[ridx].sum())
            w_leaf = max(-max_step, min(max_step, -big_g / (big_h + reg_lambda)))
            nid = len(nodes)
            nodes.append([-1, -1, -1, np.float32(0.0), w_leaf])
            if (
                dep >= max_depth
                or ridx.size < 2
                or big_h < 2.0 * min_child_w
                or len(nodes) + len(queue) + 2 > max_nodes
            ):
                continue
            sp = (big_g * big_g) / (big_h + reg_lambda)
            best_gain = 1e-12
            best_f = -1
            best_b = -1
            gr, hr = g[ridx], h[ridx]
            for f in feats:
                bf = x_bin_t[f, ridx]
                hg = np.bincount(bf, weights=gr, minlength=n_bins)[: n_bins - 1]
                hh = np.bincount(bf, weights=hr, minlength=n_bins)[: n_bins - 1]
                gl = np.cumsum(hg)
                hl = np.cumsum(hh)
                hr_v = big_h - hl
                ok = (hl >= min_child_w) & (hr_v >= min_child_w)
                if not ok.any():
                    continue
                gr_v = big_g - gl
                gains = 0.5 * (
                    (gl * gl) / (hl + reg_lambda)
                    + (gr_v * gr_v) / (hr_v + reg_lambda)
                    - sp
                )
                gains = np.where(ok, gains, -1.0)
                mb = int(np.argmax(gains))
                if gains[mb] > best_gain:
                    best_gain = float(gains[mb])
                    best_f = f
                    best_b = mb
            if best_f < 0:
                continue
            thr = edges[best_f, best_b]
            mask = xf[ridx, best_f] <= thr
            rl = ridx[mask]
            rr = ridx[~mask]
            if rl.size == 0 or rr.size == 0:
                continue
            lc = nid + len(queue) + 1
            rc = lc + 1
            nodes[nid][0] = best_f
            nodes[nid][1] = lc
            nodes[nid][2] = rc
            nodes[nid][3] = thr
            queue.append((rl, dep + 1))
            queue.append((rr, dep + 1))
        tree = (
            np.array([nd[0] for nd in nodes], dtype=np.int32),
            np.array([nd[1] for nd in nodes], dtype=np.int32),
            np.array([nd[2] for nd in nodes], dtype=np.int32),
            np.array([nd[3] for nd in nodes], dtype=np.float32),
            np.array([nd[4] for nd in nodes], dtype=np.float64),
        )
        trees.append(tree)
        pred = _predict_trees(xf, [tree], 0.0, lr, max_depth) + pred
    return lambda xq: _predict_trees(xq, trees, init_val, lr, max_depth)


class QuarterlyMLFits:
    """Expanding-quarter walk-forward fitter cached strictly inside one snapshot."""

    def __init__(self, dataset, panel, issues, resolve_labels, identifier: str):
        self.dataset = dataset
        self.panel = panel
        self.issues = issues
        self.resolve_labels = resolve_labels
        self.identifier = identifier
        self.macro = MacroContext(panel, dataset.macro_factors)
        self.cohorts: dict[date, tuple[np.ndarray, np.ndarray, int]] = {}
        self.fits: dict[date, tuple] = {}
        if panel.day_idx.get(FIRST_FEATURE, -1) < 252:
            raise ResearchError(HISTORY_ERROR)

    def _blocked(self, symbols, start: date, end: date):
        blocked = research_data.blocked_inputs(
            self.dataset, set(symbols) | {"SPY"}, start, end, issue_index=self.issues
        )
        if "SPY" in blocked:
            raise ResearchError(f"Unverified SPY training data through {end}.")
        return blocked

    def _cohort(self, day: date, end: date) -> tuple[np.ndarray, np.ndarray, int]:
        panel = self.panel
        stop = panel.day_idx[day] + 1
        finish = panel.day_idx[end] + 1
        universe = membership.eligible(self.dataset, day)
        labels = self.resolve_labels(day, universe)
        bad = self._blocked(universe, panel.days[stop - 253], day)
        closed_d = lifecycles.closed_names(self.dataset, day)
        symbols = sorted((labels.keys() & panel.sym_idx.keys()) - bad - closed_d)
        cols = [panel.sym_idx[s] for s in symbols]
        spy = panel.spy_ret[stop - 252 : stop]
        if len(spy) != 252 or not np.isfinite(spy).all() or float(spy.var()) <= 0.0:
            raise ResearchError(f"Invalid SPY history for ML training on {day}.")
        x = panel.ret[stop - 252 : stop, cols]
        v = panel.dvol[stop - 252 : stop, cols]
        vol_last = panel.vol[stop - 1, cols]
        # Match study market() eligibility filter exactly: 252d finite ret/dvol/OHLC, vol[-1]>0, 63d ADV >= $20M
        pos_cnt = np.sum(v[-63:] > 0, axis=0)
        with np.errstate(all="ignore"):
            med63 = np.nanmedian(v[-63:], axis=0)
        usable = (
            np.isfinite(x).all(0)
            & np.isfinite(v).all(0)
            & (v > 0).all(0)
            & (x > -1).all(0)
            & panel.ohlc_ok[stop - 252 : stop, cols].all(0)
            & (vol_last > 0)
            & (pos_cnt >= 10)
            & (med63 >= 20_000_000.0)
        )
        names = [s for s, ok in zip(symbols, usable, strict=True) if ok]
        sy, x_mat = compute_features(panel, self.macro, day, names, labels)
        if not universe or len(sy) * 100 < 95 * len(universe):
            raise ResearchError(
                f"Only {len(sy)} of {len(universe)} usable for ML training on {day}. At least 95% is required."
            )

        # Rank full feature-date cross section BEFORE dropping incomplete future outcomes.
        out_cols = [panel.sym_idx[s] for s in sy]
        bad_out = self._blocked(sy, day, end) | lifecycles.closed_names(
            self.dataset, end
        )
        x_f = panel.ret[stop:finish, out_cols]
        v_f = panel.dvol[stop:finish, out_cols]
        y_f = panel.spy_ret[stop:finish]
        if not np.isfinite(y_f).all() or float(y_f.var()) <= 0.0:
            raise ResearchError(f"Invalid SPY outcome window through {end}.")
        ok_f = (
            np.isfinite(x_f).all(0)
            & np.isfinite(v_f).all(0)
            & (v_f > 0).all(0)
            & (x_f.std(0) > 1e-12)
            & np.array([s not in bad_out for s in sy])
        )
        if int(ok_f.sum()) < 2:
            raise ResearchError(f"Insufficient completed ML outcomes through {end}.")
        x_ok = x_f[:, ok_f]
        v_ok = v_f[:, ok_f]
        if self.identifier == EXTRATREES_VOLUME_SPIKE:
            y_target = _midrank(-v_ok.max(0) / np.median(v_ok, 0))
        else:
            w_end = np.prod(1.0 + x_ok, axis=0)
            b_end = float(np.prod(1.0 + y_f))
            y_target = w_end / b_end - 1.0
        omitted = len(sy) - int(ok_f.sum())
        return x_mat[ok_f], y_target, omitted

    def fit_at(self, day: date):
        quarter = quarter_start(day)
        if quarter in self.fits:
            return self.fits[quarter]
        ends = _month_ends(quarter)
        if ends[-1] not in self.panel.day_idx:
            raise ResearchError(f"Missing prior quarter history through {ends[-1]}.")
        xs, ys, omitted = [], [], 0
        for start, end in pairwise(ends):
            if end not in self.cohorts:
                self.cohorts[end] = self._cohort(start, end)
            xc, yc, om = self.cohorts[end]
            xs.append(xc)
            ys.append(yc)
            omitted += om
        x_all = np.vstack(xs)
        y_all = np.concatenate(ys)
        seed = _cid_seed(CANDIDATE_KEYS[self.identifier], quarter)
        if self.identifier == EXTRATREES_VOLUME_SPIKE:
            predict_fn = fit_extra_trees(x_all, y_all, seed=seed)
        else:
            predict_fn = fit_gbdt_pinball_q10(x_all, y_all, seed=seed)
        effective = calendar.sessions(quarter, day)[0]
        audit = {
            "model_effective": str(effective),
            "trained_through": str(ends[-1]),
            "training_months": len(xs),
            "training_observations": len(y_all),
            "training_omitted": omitted,
            "refit_schedule": "quarterly",
            "feature_count": FEATURE_COUNT,
            "fred_through": self.macro.fred_through,
            "ff5_through": self.macro.ff5_through,
        }
        self.fits[quarter] = (predict_fn, audit)
        return predict_fn, audit


def scores(
    identifier: str,
    day: date,
    symbols: list[str],
    labels: dict[str, tuple[str, str]],
    fitter: QuarterlyMLFits,
):
    predict_fn, metadata = fitter.fit_at(day)
    sy, x_mat = compute_features(fitter.panel, fitter.macro, day, symbols, labels)
    if not sy:
        return {}, {}, metadata
    predictions = predict_fn(x_mat)
    if not np.isfinite(predictions).all() or np.ptp(predictions) == 0:
        raise ResearchError(
            "ML model forecasts could not distinguish the eligible stocks."
        )
    raw = dict(zip(sy, map(float, predictions), strict=True))
    return raw, {s: {"ml_score": v} for s, v in raw.items()}, metadata
