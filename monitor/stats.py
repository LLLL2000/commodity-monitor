"""Pure statistics used by the monitor. No I/O, no registry knowledge: everything
here takes and returns pandas/numpy objects, so it is unit-tested offline.

Three pieces:

* rolling activity and a robust z-score against the port's own recent history;
* a non-negative "bridge" regression from port tonnage to official customs volume;
* a pseudo-real-time evaluation of that bridge (expanding window, publication lag
  respected) against a naive benchmark.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import nnls
from scipy.stats import t as student_t

WINDOW_DAYS = 28        # activity is read on a 4-week rolling sum
REFERENCE_DAYS = 730    # ...and compared with the two years before that window
MAD_TO_SIGMA = 1.4826   # MAD -> standard deviation under normality
PUBLICATION_LAG = 2     # customs month m is assumed public only from month m+3
MIN_TRAIN = 36          # months of customs history before the first evaluated nowcast
BENCHMARK_MONTHS = 12   # naive benchmark = mean of the last 12 published months
LAG_GRID = (0.0, 0.25, 0.5, 0.75, 1.0)  # candidate shares of loadings booked a month late


# --- activity -------------------------------------------------------------
def rolling_sum(daily: pd.Series, window: int = WINDOW_DAYS) -> pd.Series:
    """Trailing `window`-day sum of a daily series (NaN until the window is full)."""
    return daily.rolling(window, min_periods=window).sum()


def reference_stats(rolled: pd.Series, window: int = WINDOW_DAYS,
                    reference: int = REFERENCE_DAYS) -> pd.DataFrame:
    """For each day, the median and robust sigma of the rolling sum over the
    `reference` days that end where the current window begins. The two windows do
    not overlap, so a shock never contaminates its own yardstick."""
    past = rolled.shift(window)
    med = past.rolling(reference, min_periods=reference // 2).median()
    mad = (past - med).abs().rolling(reference, min_periods=reference // 2).median()
    return pd.DataFrame({"median": med, "sigma": MAD_TO_SIGMA * mad})


def robust_z(rolled: pd.Series, ref: pd.DataFrame) -> pd.Series:
    sigma = ref["sigma"].where(ref["sigma"] > 0)
    return (rolled - ref["median"]) / sigma


def classify(z: float | None, threshold: float = 2.0) -> str:
    if z is None or not np.isfinite(z):
        return "insufficient history"
    if z >= threshold:
        return "elevated"
    if z <= -threshold:
        return "depressed"
    return "normal"


# --- bridge model ---------------------------------------------------------
def blend(X: pd.DataFrame, lag_share: float) -> pd.DataFrame:
    """Port tonnage as customs would see it if a share `lag_share` of each month's
    loadings were only registered the following month."""
    if lag_share == 0:
        return X
    return (1 - lag_share) * X + lag_share * X.shift(1)


@dataclass
class Bridge:
    """customs_m = intercept + sum_p weight_p * blend(port tonnage)_{p,m}, coefficients >= 0.

    Non-negativity is the identifying restriction: a port can only add exports,
    and the intercept stands for cargo loaded at ports PortWatch does not cover.
    A weight is the estimated customs tonnes per tonne of dry bulk loaded at the
    port. `lag_share` is the estimated share of a month's loadings that customs
    books one month later (ships sail before the export declaration is final)."""

    intercept: float
    weights: dict[str, float]
    lag_share: float

    def predict(self, X: pd.DataFrame) -> pd.Series:
        """Predictions for every row of X (the first is NaN when lag_share > 0,
        because it needs the previous month's tonnage)."""
        w = pd.Series(self.weights).reindex(X.columns).fillna(0.0)
        return self.intercept + blend(X, self.lag_share).mul(w, axis=1).sum(axis=1, skipna=False)


def _nnls(Z: pd.DataFrame, y: pd.Series) -> tuple[np.ndarray, float]:
    A = np.column_stack([np.ones(len(Z)), Z.to_numpy(float)])
    # Scale columns so the solver sees comparable magnitudes; undo afterwards.
    scale = np.maximum(np.abs(A).max(axis=0), 1e-12)
    coef, resid_norm = nnls(A / scale, y.to_numpy(float))
    return coef / scale, float(resid_norm**2)


def fit_bridge(X: pd.DataFrame, y: pd.Series) -> Bridge:
    """Non-negative least squares of y on [1, blend(X, lag_share)], with lag_share
    chosen from LAG_GRID by residual sum of squares. Every candidate is fitted on
    the same rows (the first month is dropped for all), so the comparison is fair.
    Months with a missing y are ignored."""
    ok = (y.notna() & X.notna().all(axis=1) & X.shift(1).notna().all(axis=1)).to_numpy()
    best: tuple[float, float, np.ndarray] | None = None
    tolerance = 1e-9 * float((y[ok] ** 2).sum())  # ties go to the smaller lag share
    for lag_share in LAG_GRID:
        coef, sse = _nnls(blend(X, lag_share)[ok], y[ok])
        if best is None or sse < best[0] - tolerance:
            best = (sse, lag_share, coef)
    _, lag_share, coef = best
    return Bridge(float(coef[0]), dict(zip(X.columns, map(float, coef[1:]))), float(lag_share))


def pseudo_real_time(X: pd.DataFrame, y: pd.Series, lag: int = PUBLICATION_LAG,
                     min_train: int = MIN_TRAIN) -> pd.DataFrame:
    """Nowcast every month with a model that only saw customs data published by then.

    For target month t the training sample is months 0..t-lag-1; both the weights
    and the lag share are re-estimated on it. Two naive rules are computed from the
    same information set: `benchmark` (mean of the last BENCHMARK_MONTHS published
    months) and `seasonal` (the same month one year earlier).
    Returns NaN where the sample is too short."""
    out = pd.DataFrame(index=X.index, columns=["nowcast", "benchmark", "seasonal"], dtype=float)
    for i in range(len(X)):
        end = max(i - lag, 0)
        y_tr = y.iloc[:end].dropna()
        if len(y_tr) < min_train:
            continue
        model = fit_bridge(X.iloc[:end], y.iloc[:end])
        out.iloc[i, 0] = float(model.predict(X.iloc[i - 1:i + 1]).iloc[-1])
        out.iloc[i, 1] = float(y_tr.iloc[-BENCHMARK_MONTHS:].mean())
        if i >= 12 and i - 12 < end and pd.notna(y.iloc[i - 12]):
            out.iloc[i, 2] = float(y.iloc[i - 12])
    return out


def _rmse(err: pd.Series) -> float:
    return float(np.sqrt((err**2).mean()))


def diebold_mariano(err_model: pd.Series, err_rival: pd.Series, horizon: int) -> float | None:
    """One-sided p-value for H0 'the model is no more accurate than the rival' under
    squared-error loss (Diebold and Mariano 1995), with the small-sample correction
    of Harvey, Leybourne and Newbold (1997). `horizon` is the forecast horizon in
    months: the long-run variance uses autocovariances up to horizon - 1, because
    errors of overlapping forecasts are serially correlated by construction."""
    d = (err_rival**2 - err_model**2).to_numpy(float)
    n = len(d)
    if n < 2 * horizon + 2:
        return None
    dc = d - d.mean()
    lrv = float(dc @ dc) / n
    for k in range(1, horizon):
        lrv += 2.0 * float(dc[k:] @ dc[:-k]) / n
    if lrv <= 0:  # the rectangular kernel is not guaranteed positive; fall back to the variance
        lrv = float(dc @ dc) / n
    if lrv <= 0:
        return None
    dm = d.mean() / np.sqrt(lrv / n)
    dm *= np.sqrt((n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n)
    return float(student_t.sf(dm, df=n - 1))


def evaluate(y: pd.Series, prt: pd.DataFrame) -> dict:
    """Out-of-sample accuracy of the nowcast against the two naive rules, on the
    months where all three exist."""
    both = pd.concat([y.rename("y"), prt], axis=1).dropna()
    if len(both) < 6:
        return {"n": int(len(both))}
    err = both[["nowcast", "benchmark", "seasonal"]].sub(both["y"], axis=0)
    rmse = {k: _rmse(err[k]) for k in err}
    pos = both["y"] > 0
    horizon = PUBLICATION_LAG + 1  # the newest customs month in the training sample is this far back
    return {
        "n": int(len(both)),
        "first": both.index[0],
        "last": both.index[-1],
        "rmse_model": rmse["nowcast"],
        "rmse_benchmark": rmse["benchmark"],
        "rmse_seasonal": rmse["seasonal"],
        "rmse_ratio": rmse["nowcast"] / rmse["benchmark"] if rmse["benchmark"] > 0 else None,
        "rmse_ratio_seasonal": rmse["nowcast"] / rmse["seasonal"] if rmse["seasonal"] > 0 else None,
        "dm_p_benchmark": diebold_mariano(err["nowcast"], err["benchmark"], horizon),
        "dm_p_seasonal": diebold_mariano(err["nowcast"], err["seasonal"], horizon),
        "mape_model": float((err["nowcast"].abs() / both["y"])[pos].mean()),
        "mape_benchmark": float((err["benchmark"].abs() / both["y"])[pos].mean()),
        "corr": float(np.corrcoef(both["nowcast"], both["y"])[0, 1]),
        "resid_sd": float(err["nowcast"].std(ddof=1)),
    }


def pct_change(new: float, old: float) -> float | None:
    if old is None or new is None or not np.isfinite(old) or not np.isfinite(new) or old <= 0:
        return None
    return float(new / old - 1.0)
