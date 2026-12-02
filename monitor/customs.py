"""Official customs export volumes from UN Comtrade (public preview endpoint, no key).

The keyless endpoint serves one period per request and rate-limits bursts, so
requests are spaced out and a 429 is retried with back-off. A month that cannot
be fetched today is simply tried again on the next run; the cache
(`data/customs_monthly.csv`) is never overwritten with a gap.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

import pandas as pd

log = logging.getLogger("monitor.customs")

URL = "https://comtradeapi.un.org/public/v1/preview/C/M/HS"
HISTORY_START = "2019-01"
REFRESH_MONTHS = 8   # re-request this many trailing months per run (new releases + revisions)
PAUSE_S = 2.5        # spacing between requests
COLS = ["reporter", "period", "hs", "net_kg", "value_usd"]


def months_between(first: str, last: str) -> list[str]:
    """Inclusive list of 'YYYY-MM' strings."""
    y, m = map(int, first.split("-"))
    y1, m1 = map(int, last.split("-"))
    out = []
    while (y, m) <= (y1, m1):
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def shift_month(period: str, k: int) -> str:
    y, m = map(int, period.split("-"))
    idx = y * 12 + (m - 1) + k
    return f"{idx // 12}-{idx % 12 + 1:02d}"


def parse_rows(payload: dict) -> list[dict]:
    """Comtrade JSON -> cache rows. World-total, all-customs-procedure rows only."""
    rows = []
    for rec in payload.get("data") or []:
        if rec.get("partnerCode") != 0 or rec.get("flowCode") != "X":
            continue
        net = rec.get("netWgt")
        rows.append(
            {
                "reporter": str(rec["reporterCode"]),
                "period": f"{str(rec['period'])[:4]}-{str(rec['period'])[4:6]}",
                "hs": str(rec["cmdCode"]),
                "net_kg": float(net) if net else 0.0,
                "value_usd": float(rec.get("primaryValue") or 0.0),
            }
        )
    return rows


class QuotaExhausted(Exception):
    """The keyless endpoint answered HTTP 403: its call quota for the hour is used up."""


def fetch_month(reporter: str, period: str, hs_codes: list[str], retries: int = 4) -> list[dict] | None:
    """Rows for one reporter-month, [] if not yet published, None if the request failed.
    Raises QuotaExhausted on HTTP 403, where retrying only wastes time."""
    params = {
        "reporterCode": reporter,
        "period": period.replace("-", ""),
        "cmdCode": ",".join(sorted(hs_codes)),
        "flowCode": "X",
        "partnerCode": "0",
        "partner2Code": "0",
        "customsCode": "C00",
        "motCode": "0",
    }
    url = URL + "?" + urllib.parse.urlencode(params)
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return parse_rows(json.load(r))
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise QuotaExhausted(f"Comtrade quota exhausted at {reporter} {period}") from exc
            wait = 15 * (attempt + 1) if exc.code == 429 else 4 * (attempt + 1)
            log.warning("Comtrade %s %s -> HTTP %s; retrying in %ss", reporter, period, exc.code, wait)
            time.sleep(wait)
        except Exception as exc:
            log.warning("Comtrade %s %s failed: %s", reporter, period, exc)
            time.sleep(4 * (attempt + 1))
    return None


def load_cache(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=COLS)
    return pd.read_csv(path, dtype={"reporter": str, "period": str, "hs": str})


def _months_to_request(seen: dict[str, set], hs_codes: list[str], last_complete: str) -> list[str]:
    """Which months to ask for, given what the cache already holds for one reporter.

    * a reporter or HS code new to the cache: the whole history;
    * otherwise the trailing REFRESH_MONTHS (new releases and revisions), plus every
      month after the last cached one, which resumes a back-fill that was cut short.

    Months missing from the middle of the cached range are not asked for again: some
    countries leave permanent gaps in their monthly reporting."""
    history = months_between(HISTORY_START, last_complete)
    known = set().union(*seen.values()) if seen else set()
    if not set(hs_codes) <= known:
        return history
    refresh_from = shift_month(last_complete, -(REFRESH_MONTHS - 1))
    last_cached = max(seen)
    return [p for p in history if p >= refresh_from or p > last_cached]


def update_cache(path: Path, wanted: dict[str, list[str]], today: date | None = None) -> pd.DataFrame:
    """`wanted` maps Comtrade reporter code -> HS codes. Fetches what `_months_to_request`
    asks for, merges it into the cache and writes it back after every reporter, so a
    long back-fill survives an interruption. Stops quietly when the quota runs out;
    the next run picks up where this one stopped."""
    today = today or date.today()
    last_complete = shift_month(f"{today.year}-{today.month:02d}", -1)
    refresh_from = shift_month(last_complete, -(REFRESH_MONTHS - 1))
    cache = load_cache(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out_of_quota = False
    for reporter, hs_codes in sorted(wanted.items()):
        if out_of_quota:
            break
        fresh: list[dict] = []
        have = cache[cache["reporter"] == reporter]
        seen = have.groupby("period")["hs"].agg(set).to_dict() if not have.empty else {}
        todo = _months_to_request(seen, hs_codes, last_complete)
        log.info("Comtrade reporter %s: requesting %d month(s)", reporter, len(todo))
        for period in todo:
            try:
                rows = fetch_month(reporter, period, hs_codes)
            except QuotaExhausted as exc:
                log.warning("%s; keeping what was fetched and stopping for this run", exc)
                out_of_quota = True
                break
            if rows is None and period < refresh_from:
                # A failed request inside a back-fill: stop here rather than leave a hole
                # that would later be mistaken for a month the country never reported.
                log.warning("Comtrade %s: back-fill interrupted at %s", reporter, period)
                break
            if rows:
                # A published month with no trade in a code gets an explicit zero, so
                # "nothing exported" is distinguishable from "not fetched yet".
                got = {r["hs"] for r in rows}
                rows += [
                    {"reporter": reporter, "period": period, "hs": h, "net_kg": 0.0, "value_usd": 0.0}
                    for h in hs_codes
                    if h not in got
                ]
                fresh.extend(rows)
            time.sleep(PAUSE_S)
        if fresh:
            new = pd.DataFrame(fresh, columns=COLS)
            cache = new if cache.empty else pd.concat([cache, new], ignore_index=True)
            cache = cache.drop_duplicates(subset=["reporter", "period", "hs"], keep="last")
        cache = cache.sort_values(["reporter", "hs", "period"]).reset_index(drop=True)
        cache.to_csv(path, index=False, lineterminator="\n")
    return cache
