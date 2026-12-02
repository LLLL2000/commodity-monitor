import numpy as np
import pandas as pd
import pytest

from monitor import stats


def _months(n, start="2019-01"):
    return [str(p) for p in pd.period_range(start, periods=n, freq="M")]


def test_rolling_sum_needs_a_full_window():
    s = pd.Series(np.ones(40))
    r = stats.rolling_sum(s, window=28)
    assert r.iloc[:27].isna().all()
    assert r.iloc[27] == 28 and r.iloc[-1] == 28


def test_reference_window_excludes_the_current_window():
    """A spike in the last 28 days must not move its own yardstick."""
    days = pd.date_range("2022-01-01", periods=900, freq="D")
    flat = pd.Series(100.0, index=days)
    spiked = flat.copy()
    spiked.iloc[-28:] = 1000.0
    ref_flat = stats.reference_stats(stats.rolling_sum(flat))
    ref_spiked = stats.reference_stats(stats.rolling_sum(spiked))
    assert ref_flat["median"].iloc[-1] == ref_spiked["median"].iloc[-1] == 2800.0


def test_robust_z_flags_a_shock_and_ignores_noise():
    rng = np.random.default_rng(0)
    days = pd.date_range("2022-01-01", periods=1000, freq="D")
    base = pd.Series(rng.poisson(50, len(days)).astype(float), index=days)
    shock = base.copy()
    shock.iloc[-28:] *= 2
    for series, expected in [(base, "normal"), (shock, "elevated")]:
        rolled = stats.rolling_sum(series)
        z = stats.robust_z(rolled, stats.reference_stats(rolled))
        assert stats.classify(z.iloc[-1]) == expected


def test_classify_handles_missing_history():
    assert stats.classify(float("nan")) == "insufficient history"
    assert stats.classify(-2.5) == "depressed"


def test_bridge_recovers_known_weights_and_zeroes_irrelevant_port():
    rng = np.random.default_rng(1)
    n = 80
    X = pd.DataFrame(
        {"copper_port": rng.uniform(200, 400, n), "mixed_port": rng.uniform(300, 600, n),
         "salt_port": rng.uniform(400, 800, n)},
        index=_months(n),
    )
    y = 50 + 0.27 * X["copper_port"] + 0.08 * X["mixed_port"] + rng.normal(0, 2, n)
    m = stats.fit_bridge(X, y)
    assert m.weights["copper_port"] == pytest.approx(0.27, abs=0.02)
    assert m.weights["mixed_port"] == pytest.approx(0.08, abs=0.02)
    assert m.weights["salt_port"] == pytest.approx(0.0, abs=0.01)
    assert m.intercept == pytest.approx(50, abs=15)
    assert all(w >= 0 for w in m.weights.values()) and m.intercept >= 0


@pytest.mark.parametrize("true_share", [0.0, 0.5, 1.0])
def test_bridge_recovers_the_registration_lag(true_share):
    """If customs books part of each month's loadings a month late, the fit finds it."""
    rng = np.random.default_rng(4)
    n = 70
    X = pd.DataFrame({"p": rng.uniform(100, 300, n)}, index=_months(n))
    y = 0.9 * stats.blend(X, true_share)["p"] + rng.normal(0, 1, n)
    m = stats.fit_bridge(X, y)
    assert m.lag_share == true_share
    assert m.weights["p"] == pytest.approx(0.9, abs=0.03)
    pred = m.predict(X.iloc[-2:]).iloc[-1]
    assert pred == pytest.approx(y.iloc[-1], abs=8)


def test_bridge_ignores_unpublished_months():
    rng = np.random.default_rng(5)
    X = pd.DataFrame({"p": rng.uniform(10, 50, 40)}, index=_months(40))
    y = 2.0 * X["p"]
    y.iloc[-3:] = np.nan
    m = stats.fit_bridge(X, y)
    assert m.lag_share == 0.0
    assert m.weights["p"] == pytest.approx(2.0, rel=1e-6)
    assert m.predict(X.iloc[-2:]).iloc[-1] == pytest.approx(2.0 * X["p"].iloc[-1], rel=1e-6)


def test_pseudo_real_time_never_uses_future_or_unpublished_customs():
    """Changing customs values at or after t - lag must not change the nowcast for t."""
    rng = np.random.default_rng(2)
    n = 60
    X = pd.DataFrame({"p": rng.uniform(100, 200, n)}, index=_months(n))
    y = 0.3 * X["p"] + rng.normal(0, 3, n)
    base = stats.pseudo_real_time(X, y, lag=2, min_train=36)
    t = 50
    tampered = y.copy()
    tampered.iloc[t - 2:] = 9999.0
    again = stats.pseudo_real_time(X, tampered, lag=2, min_train=36)
    assert again["nowcast"].iloc[t] == base["nowcast"].iloc[t]
    assert again["benchmark"].iloc[t] == base["benchmark"].iloc[t]
    assert base["nowcast"].iloc[:38].isna().all()  # 36 training months + 2 lag
    assert base["nowcast"].iloc[38:].notna().all()


def test_evaluate_rewards_an_informative_signal():
    rng = np.random.default_rng(3)
    n = 90
    X = pd.DataFrame({"p": rng.uniform(100, 300, n)}, index=_months(n))
    y = 0.3 * X["p"] + rng.normal(0, 3, n)
    ev = stats.evaluate(y, stats.pseudo_real_time(X, y))
    assert ev["n"] == n - 38
    assert ev["rmse_ratio"] < 0.5
    noise = pd.Series(rng.uniform(30, 90, n), index=X.index)
    ev_noise = stats.evaluate(noise, stats.pseudo_real_time(X, noise))
    assert ev_noise["rmse_ratio"] > 0.9


def test_pct_change_guards_bad_bases():
    assert stats.pct_change(110, 100) == pytest.approx(0.10)
    assert stats.pct_change(110, 0) is None
    assert stats.pct_change(110, float("nan")) is None


def test_diebold_mariano_separates_real_skill_from_noise():
    rng = np.random.default_rng(6)
    n = 60
    good = pd.Series(rng.normal(0, 1, n))
    bad = pd.Series(rng.normal(0, 3, n))
    same = pd.Series(rng.normal(0, 1, n))
    assert stats.diebold_mariano(good, bad, horizon=3) < 0.01      # clearly more accurate
    assert stats.diebold_mariano(bad, good, horizon=3) > 0.99      # clearly less accurate
    assert 0.05 < stats.diebold_mariano(good, same, horizon=3) < 0.95
    assert stats.diebold_mariano(good.iloc[:5], bad.iloc[:5], horizon=3) is None  # too short to test


def test_diebold_mariano_is_calibrated_under_the_null():
    """With equally accurate forecasts, about 10% of p-values should fall below 0.10."""
    rng = np.random.default_rng(8)
    reject = sum(
        stats.diebold_mariano(pd.Series(rng.normal(0, 1, 55)), pd.Series(rng.normal(0, 1, 55)), horizon=3) < 0.10
        for _ in range(2000)
    )
    assert 0.07 < reject / 2000 < 0.14
