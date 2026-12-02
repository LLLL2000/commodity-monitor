"""Official export volumes from Banco Central de Reserva del Peru (public API, no key).

Peru stopped reporting monthly data to UN Comtrade consistently in 2020, but the
central bank publishes monthly export volumes by product, compiled from customs
(SUNAT) records. Rows are stored in the same cache as the Comtrade data, with
reporter "BCRP" and the series code in the `hs` column, so the rest of the
pipeline does not care where an official series came from.
"""
from __future__ import annotations

import json
import logging
import urllib.request
from datetime import date
from pathlib import Path

import pandas as pd

from . import customs

log = logging.getLogger("monitor.bcrp")

URL = "https://estadisticas.bcrp.gob.pe/estadisticas/series/api/{series}/json/{start}/{end}/ing"
REPORTER = "BCRP"
START = "2019-1"
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}


def parse(payload: dict, series: str, tonnes_per_unit: float) -> list[dict]:
    """BCRP JSON ('Jan.2019' periods, string values, 'n.d.' for missing) -> cache rows."""
    rows = []
    for obs in payload.get("periods") or []:
        month, _, year = obs["name"].partition(".")
        try:
            value = float(obs["values"][0])
        except (ValueError, TypeError, IndexError):
            continue  # 'n.d.': not yet published
        if month not in MONTHS or not year.isdigit():
            continue
        rows.append({
            "reporter": REPORTER,
            "period": f"{year}-{MONTHS[month]:02d}",
            "hs": series,
            "net_kg": value * tonnes_per_unit * 1000.0,
            "value_usd": 0.0,
        })
    return rows


def fetch(series: str, tonnes_per_unit: float, today: date | None = None) -> list[dict] | None:
    today = today or date.today()
    url = URL.format(series=series, start=START, end=f"{today.year}-{today.month}")
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return parse(json.load(r), series, tonnes_per_unit)
    except Exception as exc:
        log.warning("BCRP fetch failed for %s: %s", series, exc)
        return None


def update_cache(path: Path, wanted: dict[str, float]) -> pd.DataFrame:
    """`wanted` maps BCRP series code -> tonnes per reported unit. Each series is
    replaced wholesale (one request returns its full history, revisions included).
    A failed request leaves that series' cached rows untouched."""
    cache = customs.load_cache(path)
    for series, tonnes_per_unit in sorted(wanted.items()):
        rows = fetch(series, tonnes_per_unit)
        if not rows:
            continue
        old = cache[~((cache["reporter"] == REPORTER) & (cache["hs"] == series))]
        new = pd.DataFrame(rows, columns=customs.COLS)
        cache = new if old.empty else pd.concat([old, new], ignore_index=True)
        log.info("BCRP %s: %d months through %s", series, len(rows), rows[-1]["period"])
    cache = cache.sort_values(["reporter", "hs", "period"]).reset_index(drop=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    cache.to_csv(path, index=False, lineterminator="\n")
    return cache
