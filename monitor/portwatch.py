"""IMF PortWatch client (public ArcGIS feature service, no API key).

PortWatch publishes daily port-call counts and trade-volume estimates for ~2,000
ports, derived from satellite AIS (methodology: Cerdeiro, Komaromi, Liu & Saeed,
"World Seaborne Trade in Real Time", IMF WP/20/57). It is refreshed weekly.

The local cache (`data/portwatch_daily.csv`) holds one row per port per day for
the ports named in the registry. `update_cache` re-pulls a trailing window on
every run because PortWatch revises its most recent weeks.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

log = logging.getLogger("monitor.portwatch")

BASE = "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services"
DAILY_LAYER = "Daily_Ports_Data"
HISTORY_START = date(2019, 1, 1)
REVISION_WINDOW_DAYS = 45  # re-pull this much history on each run to absorb revisions
PAGE = 1000  # server-side maxRecordCount

# Columns kept in the cache. Tonnage columns are metric tons.
VALUE_COLS = [
    "portcalls_dry_bulk",
    "export_dry_bulk",
    "import_dry_bulk",
    "portcalls",
    "export",
]
COLS = ["date", "portid", *VALUE_COLS]


def _get(layer: str, params: dict, retries: int = 5) -> dict:
    params = {"f": "json", "returnGeometry": "false", **params}
    url = f"{BASE}/{layer}/FeatureServer/0/query?" + urllib.parse.urlencode(params)
    last: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                payload = json.load(r)
            if "error" in payload:
                raise RuntimeError(f"ArcGIS error: {payload['error']}")
            return payload
        except Exception as exc:  # network hiccup or transient service error
            last = exc
            log.warning("PortWatch request failed (attempt %d/%d): %s", attempt + 1, retries, exc)
            time.sleep(2 + 4 * attempt)
    raise RuntimeError(f"PortWatch unreachable after {retries} attempts") from last


def _fetch_port(port_id: str, since: date) -> list[dict]:
    """One port's daily rows on or after `since`.

    Pages by date (each request starts after the last date already received)
    rather than by row offset: the service rejects deep offsets on large
    multi-port queries, and one row per port-day makes the date a clean cursor."""
    rows: list[dict] = []
    cursor = since.isoformat()
    op = ">="
    while True:
        payload = _get(
            DAILY_LAYER,
            {
                "where": f"portid = '{port_id}' AND date {op} DATE '{cursor}'",
                "outFields": ",".join(COLS),
                "orderByFields": "date",
                "resultRecordCount": PAGE,
            },
        )
        batch = [f["attributes"] for f in payload.get("features", [])]
        rows.extend(batch)
        if len(batch) < PAGE:
            return rows
        cursor, op = batch[-1]["date"], ">"


def fetch_daily(port_ids: list[str], since: date) -> pd.DataFrame:
    """All daily rows for `port_ids` on or after `since`."""
    rows: list[dict] = []
    for port_id in sorted(port_ids):
        rows.extend(_fetch_port(port_id, since))
    df = pd.DataFrame(rows, columns=COLS)
    if not df.empty:
        df[VALUE_COLS] = df[VALUE_COLS].fillna(0).astype("int64")
    return df


def load_cache(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=COLS)
    return pd.read_csv(path, dtype={"date": str, "portid": str})


def merge(cache: pd.DataFrame, fresh: pd.DataFrame) -> pd.DataFrame:
    """Fresh rows replace cached rows with the same (portid, date)."""
    both = pd.concat([cache, fresh], ignore_index=True)
    both = both.drop_duplicates(subset=["portid", "date"], keep="last")
    return both.sort_values(["portid", "date"]).reset_index(drop=True)


REVISION_BUCKETS = [(0, 6), (7, 13), (14, 27), (28, 10**6)]  # days before the previous latest date


def revision_summary(cache: pd.DataFrame, fresh: pd.DataFrame, run_date: date) -> pd.DataFrame:
    """How much did PortWatch change port-days we already had?

    Compares export tonnage in freshly pulled rows with the cached values for the
    same (port, date), grouped by how recent the day was when it was first cached.
    Returns no rows unless the pull brought a new release (later dates than the
    cache held), so the log gets one entry per PortWatch update, not one per run."""
    cols = ["run_date", "cache_through", "days_back", "port_days", "old_tonnes", "new_tonnes"]
    if cache.empty or fresh.empty or fresh["date"].max() <= cache["date"].max():
        return pd.DataFrame(columns=cols)
    both = cache.merge(fresh, on=["portid", "date"], suffixes=("_old", "_new"))
    through = cache["date"].max()
    age = (pd.Timestamp(through) - pd.to_datetime(both["date"])).dt.days
    rows = []
    for lo, hi in REVISION_BUCKETS:
        sel = both[(age >= lo) & (age <= hi)]
        if sel.empty:
            continue
        rows.append({
            "run_date": run_date.isoformat(),
            "cache_through": through,
            "days_back": f"{lo}-{hi}" if hi < 10**6 else f"{lo}+",
            "port_days": len(sel),
            "old_tonnes": int(sel["export_dry_bulk_old"].sum()),
            "new_tonnes": int(sel["export_dry_bulk_new"].sum()),
        })
    return pd.DataFrame(rows, columns=cols)


def update_cache(path: Path, port_ids: list[str], today: date | None = None,
                 revisions_path: Path | None = None) -> pd.DataFrame:
    """Bring the cache up to date; back-fill full history for ports not yet cached."""
    today = today or date.today()
    cache = load_cache(path)
    cached_ports = set(cache["portid"].unique())
    new_ports = [p for p in port_ids if p not in cached_ports]
    old_ports = [p for p in port_ids if p in cached_ports]

    if new_ports:
        log.info("back-filling %d port(s) from %s", len(new_ports), HISTORY_START)
        cache = merge(cache, fetch_daily(new_ports, HISTORY_START))
    if old_ports:
        last = cache.loc[cache["portid"].isin(old_ports), "date"].max()
        since = date.fromisoformat(last) - timedelta(days=REVISION_WINDOW_DAYS)
        fresh = fetch_daily(old_ports, since)
        log.info("pulled %d rows since %s for %d cached port(s)", len(fresh), since, len(old_ports))
        revisions = revision_summary(cache[cache["portid"].isin(old_ports)], fresh, today)
        if revisions_path is not None and not revisions.empty:
            revisions.to_csv(revisions_path, mode="a", index=False, lineterminator="\n",
                             header=not revisions_path.exists())
            log.info("new PortWatch release: logged revisions to %s", revisions_path.name)
        cache = merge(cache, fresh)

    cache = cache[cache["portid"].isin(port_ids)]
    path.parent.mkdir(parents=True, exist_ok=True)
    cache.to_csv(path, index=False, lineterminator="\n")
    return cache
