"""Monthly reference prices from FRED's public CSV endpoint (IMF Primary Commodity
Prices series, no key). A failed download leaves the cached file untouched."""
from __future__ import annotations

import io
import logging
import urllib.request
from pathlib import Path

import pandas as pd

log = logging.getLogger("monitor.prices")

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
USER_AGENT = "seaborne-export-monitor/2.0 (+https://github.com/LLLL2000/commodity-monitor)"
START = "2019-01"
COLS = ["commodity", "period", "price"]


def parse_fred_csv(text: str, commodity: str) -> pd.DataFrame:
    """FRED CSV (date column + one value column, '.' for missing) -> cache rows."""
    df = pd.read_csv(io.StringIO(text))
    df.columns = ["date", "price"]
    df["price"] = pd.to_numeric(df["price"], errors="coerce")
    df = df.dropna(subset=["price"])
    df["period"] = df["date"].astype(str).str[:7]
    df["commodity"] = commodity
    return df.loc[df["period"] >= START, COLS].reset_index(drop=True)


def fetch(series: str, commodity: str) -> pd.DataFrame | None:
    # FRED stalls requests that claim to be a browser but are not; identify honestly.
    req = urllib.request.Request(URL.format(series=series), headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return parse_fred_csv(r.read().decode("utf-8"), commodity)
    except Exception as exc:
        log.warning("price fetch failed for %s (%s): %s", commodity, series, exc)
        return None


def load_cache(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=COLS)
    return pd.read_csv(path, dtype={"commodity": str, "period": str})


def update_cache(path: Path, wanted: dict[str, str]) -> pd.DataFrame:
    """`wanted` maps commodity -> FRED series id."""
    cache = load_cache(path)
    for commodity, series in sorted(wanted.items()):
        fresh = fetch(series, commodity)
        if fresh is None or fresh.empty:
            continue
        cache = pd.concat([cache[cache["commodity"] != commodity], fresh], ignore_index=True)
    cache = cache.sort_values(["commodity", "period"]).reset_index(drop=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    cache.to_csv(path, index=False, lineterminator="\n")
    return cache
