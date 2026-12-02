"""Turn the three caches into the single JSON document the web page renders."""
from __future__ import annotations

import calendar
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import stats
from .registry import Corridor, Registry

MIN_PARTIAL_DAYS = 10   # show a run-rate nowcast for the current month only after this many days
INTERVAL_Z = 1.2816     # 80% interval from pseudo-real-time residuals
SPARK_MONTHS = 24


def _num(x, digits: int | None = 0):
    """JSON-safe number: NaN/inf -> None, optional rounding."""
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x):
        return None
    if digits is None:
        return x
    r = round(x, digits)
    return int(r) if digits == 0 else r


def daily_panel(daily: pd.DataFrame, column: str) -> pd.DataFrame:
    """Wide date x port frame on a gap-free daily index (missing days = 0)."""
    wide = daily.pivot_table(index="date", columns="portid", values=column, aggfunc="sum")
    wide.index = pd.to_datetime(wide.index)
    full = pd.date_range(wide.index.min(), wide.index.max(), freq="D")
    return wide.reindex(full).fillna(0.0)


def monthly_ports(tons: pd.DataFrame) -> tuple[pd.DataFrame, dict | None]:
    """Monthly tonnage per port for complete months, plus the trailing partial month
    (scaled to a full-month run rate) if there is one."""
    last = tons.index.max()
    by_month = tons.groupby(tons.index.strftime("%Y-%m")).sum()
    days_in_month = calendar.monthrange(last.year, last.month)[1]
    if last.day == days_in_month:
        return by_month, None
    key = last.strftime("%Y-%m")
    partial = {
        "period": key,
        "days": int(last.day),
        "days_in_month": days_in_month,
        "run_rate": by_month.loc[key] * (days_in_month / last.day),
    }
    return by_month.drop(index=key), partial


def customs_series(customs: pd.DataFrame, reporter: str, hs: tuple[str, ...]) -> pd.Series:
    """Monthly official export volume in tonnes, summed over the corridor's codes.

    A month counts as published only if every code is present with a usable weight.
    Comtrade sometimes carries a trade value with no net weight (Australian iron ore
    has several such months); that is a missing observation, not zero exports, and
    the month is left out rather than imputed."""
    sel = customs[(customs["reporter"] == reporter) & (customs["hs"].isin(hs))]
    no_weight = (sel["net_kg"].fillna(0) <= 0) & (sel["value_usd"].fillna(0) > 0)
    bad = set(sel.loc[no_weight, "period"])
    n_codes = sel.groupby("period")["hs"].nunique()
    full = [p for p in n_codes[n_codes == len(set(hs))].index if p not in bad]
    return sel[sel["period"].isin(full)].groupby("period")["net_kg"].sum() / 1000.0


def build_corridor(c: Corridor, reg: Registry, tons: pd.DataFrame, calls: pd.DataFrame,
                   customs: pd.DataFrame) -> dict:
    ports = list(c.ports)
    t_day = tons[ports].sum(axis=1)
    c_day = calls[ports].sum(axis=1)
    roll_t = stats.rolling_sum(t_day)
    roll_c = stats.rolling_sum(c_day)
    ref = stats.reference_stats(roll_t)
    z = stats.robust_z(roll_t, ref)
    last = tons.index.max()
    year_ago = last - pd.Timedelta(days=364)  # same weekday, 52 weeks back

    # Weekly samples of the 28-day rolling sum, anchored on the latest day.
    sample = pd.date_range(end=last, periods=len(roll_t) // 7, freq="7D")
    sample = sample[sample >= roll_t.first_valid_index()]
    activity = {
        "dates": [d.strftime("%Y-%m-%d") for d in sample],
        "tonnes": [_num(roll_t[d]) for d in sample],
        "calls": [_num(roll_c[d]) for d in sample],
        "lo": [_num(max(ref.at[d, "median"] - 2 * ref.at[d, "sigma"], 0)) for d in sample],
        "hi": [_num(ref.at[d, "median"] + 2 * ref.at[d, "sigma"]) for d in sample],
        "median": [_num(ref.at[d, "median"]) for d in sample],
    }

    # Bridge to customs.
    X, partial = monthly_ports(tons[ports])
    y = customs_series(customs, reg.reporter(c), c.codes).reindex(X.index)
    prt = stats.pseudo_real_time(X, y)
    ev = stats.evaluate(y, prt)
    model = stats.fit_bridge(X, y) if y.notna().sum() >= stats.MIN_TRAIN else None
    resid_sd = ev.get("resid_sd")
    half = INTERVAL_Z * resid_sd if resid_sd else None

    def nowcast_row(period: str, history: pd.DataFrame, note: str) -> dict:
        """`history` ends with the target month's port tonnage (its last two rows are used)."""
        value = float(model.predict(history.iloc[-2:]).iloc[-1])
        return {
            "period": period,
            "value": _num(value),
            "lo": _num(max(value - half, 0)) if half else None,
            "hi": _num(value + half) if half else None,
            "note": note,
        }

    nowcasts = []
    published = y.dropna()
    last_published = published.index.max() if len(published) else None
    if model is not None:
        for period in X.index[y.isna().to_numpy()]:
            if last_published is None or period > last_published:
                nowcasts.append(nowcast_row(period, X.loc[:period], "complete month"))
        if partial and partial["days"] >= MIN_PARTIAL_DAYS:
            note = f"run rate from {partial['days']} of {partial['days_in_month']} days"
            extended = pd.concat([X, partial["run_rate"].rename(partial["period"]).to_frame().T])
            nowcasts.append(nowcast_row(partial["period"], extended, note))

    corridor_month = X.sum(axis=1)
    both = pd.concat([corridor_month.rename("port"), y.rename("customs")], axis=1).dropna()
    yoy = both.pct_change(12).replace([np.inf, -np.inf], np.nan).dropna()
    monthly = {
        "periods": list(X.index),
        "port_tonnes": [_num(v) for v in corridor_month],
        "customs_tonnes": [_num(v) for v in y],
        "pseudo_real_time": [_num(v) for v in prt["nowcast"]],
        "benchmark": [_num(v) for v in prt["benchmark"]],
        "seasonal": [_num(v) for v in prt["seasonal"]],
        "nowcasts": nowcasts,
        "last_published": last_published,
    }
    evaluation = {
        "n": ev.get("n", 0),
        "first": ev.get("first"),
        "last": ev.get("last"),
        "rmse_model": _num(ev.get("rmse_model")),
        "rmse_benchmark": _num(ev.get("rmse_benchmark")),
        "rmse_ratio": _num(ev.get("rmse_ratio"), 3),
        "rmse_seasonal": _num(ev.get("rmse_seasonal")),
        "rmse_ratio_seasonal": _num(ev.get("rmse_ratio_seasonal"), 3),
        "dm_p_benchmark": _num(ev.get("dm_p_benchmark"), 3),
        "dm_p_seasonal": _num(ev.get("dm_p_seasonal"), 3),
        "mape_model": _num(ev.get("mape_model"), 4),
        "mape_benchmark": _num(ev.get("mape_benchmark"), 4),
        "corr_nowcast": _num(ev.get("corr"), 3),
        "corr_levels": _num(both["port"].corr(both["customs"]), 3) if len(both) > 12 else None,
        "corr_yoy": _num(yoy["port"].corr(yoy["customs"]), 3) if len(yoy) > 12 else None,
        "intercept": _num(model.intercept) if model else None,
        "lag_share": model.lag_share if model else None,
        "coverage_12m": _num(1 - model.intercept / published.iloc[-12:].mean(), 3)
        if model and len(published) >= 12 and published.iloc[-12:].mean() > 0 else None,
    }

    last12 = X.iloc[-12:].sum()
    port_rows = []
    for pid in ports:
        p = reg.ports[pid]
        r_t = stats.rolling_sum(tons[pid])
        r_c = stats.rolling_sum(calls[pid])
        z_p = stats.robust_z(r_t, stats.reference_stats(r_t))[last]
        port_rows.append({
            "id": pid,
            "name": p.name,
            "lat": p.lat,
            "lon": p.lon,
            "cargo": p.cargo,
            "tonnes_28d": _num(r_t[last]),
            "tonnes_28d_year_ago": _num(r_t.get(year_ago)),
            "calls_28d": _num(r_c[last]),
            "z": _num(z_p, 2),
            "status": stats.classify(z_p),
            "share_12m": _num(last12[pid] / last12.sum(), 4) if last12.sum() > 0 else None,
            "weight": _num(model.weights[pid], 4) if model else None,
            "spark": [_num(v) for v in X[pid].iloc[-SPARK_MONTHS:]],
        })

    z_last = z[last]
    return {
        "id": c.id,
        "label": c.label,
        "title": c.title,
        "country": reg.countries[c.country]["name"],
        "commodity": c.commodity,
        "customs_label": c.customs_label,
        "customs_source": reg.source_name(c),
        "note": c.note,
        "kpi": {
            "tonnes_28d": _num(roll_t[last]),
            "tonnes_28d_year_ago": _num(roll_t.get(year_ago)),
            "tonnes_yoy": _num(stats.pct_change(roll_t[last], roll_t.get(year_ago)), 4),
            "calls_28d": _num(roll_c[last]),
            "calls_28d_year_ago": _num(roll_c.get(year_ago)),
            "calls_yoy": _num(stats.pct_change(roll_c[last], roll_c.get(year_ago)), 4),
            "z": _num(z_last, 2),
            "status": stats.classify(z_last),
            "reference_median": _num(ref.at[last, "median"]),
        },
        "activity": activity,
        "monthly": monthly,
        "evaluation": evaluation,
        "ports": port_rows,
    }


def build_prices(prices: pd.DataFrame, reg: Registry) -> dict:
    out = {}
    for commodity, spec in reg.prices.items():
        s = prices[prices["commodity"] == commodity].sort_values("period")
        if s.empty:
            continue
        p = s["price"].to_numpy(float)
        out[commodity] = {
            "label": spec["label"],
            "unit": spec["unit"],
            "source": f"IMF Primary Commodity Prices via FRED ({spec['fred_series']}), monthly average",
            "periods": s["period"].tolist(),
            "values": [_num(v, 1) for v in p],
            "last": _num(p[-1], 1),
            "last_period": s["period"].iloc[-1],
            "mom": _num(p[-1] / p[-2] - 1, 4) if len(p) > 1 else None,
            "yoy": _num(p[-1] / p[-13] - 1, 4) if len(p) > 13 else None,
        }
    return out


def build(reg: Registry, daily: pd.DataFrame, customs: pd.DataFrame, prices: pd.DataFrame) -> dict:
    tons = daily_panel(daily, "export_dry_bulk")
    calls = daily_panel(daily, "portcalls_dry_bulk")
    return {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_through": tons.index.max().strftime("%Y-%m-%d"),
        "history_start": tons.index.min().strftime("%Y-%m-%d"),
        "params": {
            "window_days": stats.WINDOW_DAYS,
            "reference_days": stats.REFERENCE_DAYS,
            "publication_lag_months": stats.PUBLICATION_LAG,
            "min_train_months": stats.MIN_TRAIN,
            "benchmark_months": stats.BENCHMARK_MONTHS,
            "interval": "80%",
        },
        "corridors": [build_corridor(c, reg, tons, calls, customs) for c in reg.corridors],
        "prices": build_prices(prices, reg),
    }
