# CLAUDE.md

Guidance for working on this repo with Claude Code. `README.md` has the method and results.

## What this is

A static site plus a small Python pipeline. The pipeline pulls daily port activity from IMF
PortWatch, monthly official export volumes (UN Comtrade; Peru's central bank for Peru) and monthly
prices from FRED, then
writes one JSON document that `web/index.html` renders. A GitHub Actions cron runs it daily and
deploys to GitHub Pages. No server, no API keys, no secrets.

The public URL is cited on the author's CV: https://llll2000.github.io/commodity-monitor/ .
Do not rename the repository and do not leave the page showing sample, simulated or stale data.

## The rule that governs the design

**Coverage grows by editing `registry.json` only.** A corridor is a list of ports, a country and
one official series (`customs.source` is `comtrade` with HS codes, or `bcrp` with a series code). Never hardcode a port, commodity, country or HS code in Python or in the
page. `monitor/registry.py` is the only reader of `registry.json`.

Ports go into a corridor on prior knowledge of what they ship. Do not add or drop a port
because it improves the fit; the out-of-sample score is only honest if the port list is not tuned.

## Layout

```
registry.json          corridors, ports, countries, price series
monitor/
  registry.py          loads and validates the registry
  portwatch.py         IMF PortWatch client + daily cache (re-pulls a 45-day revision window)
  customs.py           UN Comtrade keyless client + monthly cache (one period per request, rate-limited)
  bcrp.py              Peru central bank client; writes into the same cache as reporter "BCRP"
  prices.py            FRED CSV client + cache
  stats.py             pure functions: rolling activity, robust z, NNLS bridge with registration lag,
                       pseudo-real-time scoring, Diebold-Mariano test
  build.py             caches -> web/data/monitor.json
  __main__.py          `python -m monitor update|build`
tests/                 offline unit tests (no network)
data/                  the three caches plus portwatch_revisions.csv (one entry per PortWatch release); committed, refreshed by the workflow
web/index.html         the page (vanilla JS, hand-written SVG charts, Leaflet map)
web/data/monitor.json  generated, not committed
.github/workflows/update.yml   test -> refresh -> commit caches -> deploy Pages
```

## Commands

```bash
pip install -r requirements-dev.txt
python -m pytest -q
python -m monitor build                    # rebuild web/data/monitor.json from the caches, no network
python -m monitor update --skip-customs    # refresh port data and prices
python -m monitor update                   # also refresh customs (slow: Comtrade rate limit)
python -m http.server 8000 --directory web # preview
```

## Gotchas

- `monitor.json` must be strict JSON (`allow_nan=False`); route every number through `build._num`.
- The Comtrade keyless endpoint serves one period per call and returns HTTP 429 in bursts. A
  full back-fill for a new country takes 5 to 15 minutes; it happens automatically the first time
  a reporter or HS code appears in the registry, and the cache is checkpointed per country. After
  that only the trailing 8 months are re-requested.
- PortWatch rejects deep row offsets on multi-port queries; `portwatch.py` pages one port at a
  time with a date cursor. Do not go back to `resultOffset`.
- Before adding a corridor, check that the country reports monthly to Comtrade for the whole
  sample (Peru does not, hence `bcrp.py`). An official series with gaps cannot be scored.
- FRED stalls requests that send a browser User-Agent from a script; keep the honest one in `prices.py`.
- Pseudo-real-time scoring must never see unpublished customs data. `tests/test_stats.py` has a
  tamper test for this; keep it passing if the model changes.
- The page must say so when a corridor has no out-of-sample skill, and must show the stale-data
  banner when port data are more than 21 days old. Both are deliberate.
- v1 (a self-hosted AIS collector) is preserved at git tag `v1-ais-collector`.
