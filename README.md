# Seaborne Export Monitor

**Live:** https://llll2000.github.io/commodity-monitor/

How much copper concentrate and iron ore is leaving Chile and Peru by sea, read from ship
movements before customs data are published, and an honest test of how far that signal can
be trusted.

- **Activity monitor.** Daily dry-bulk export tonnage and vessel calls for the mining ports of
  each corridor (IMF PortWatch, satellite AIS), as a 28-day rolling sum compared with the
  corridor's own previous two years (median and MAD, flagged beyond two robust standard deviations).
- **Bridge to customs.** Monthly customs export volume (UN Comtrade) regressed on the monthly
  tonnage of each port by non-negative least squares, with an estimated registration lag.
- **Out-of-sample score.** Every month from the fourth year on is nowcast by a model that only
  saw customs data already published at the time, and compared with two naive rules (12-month
  mean, same month last year). The page shows the result for each corridor, including when
  the port signal does not help.

The pipeline runs daily on GitHub Actions and deploys to GitHub Pages. No server, no API keys.

## What the test says so far

| Corridor | Months scored | RMSE vs 12-month mean | RMSE vs same month last year | Reading |
|---|---|---|---|---|
| Chile, copper concentrate | 55 | 1.04 | 0.88 | Mixed: no gain over the 12-month mean |
| Chile, iron ore | 55 | 1.07 | 0.97 | No usable monthly signal |
| Peru, copper and iron ore | n/a | n/a | n/a | Activity only: Peru's monthly customs series on Comtrade is incomplete |

A ratio below 1 means the port-based nowcast had the smaller error. The Chilean corridors are
hard cases for known reasons: copper concentrate is a minority of the bulk tonnage at mixed
ports (salt, iron ore, coal and acid use the same bays), Chilean customs records concentrate by
copper content rather than gross weight, and two important loaders (Los Vilos for copper,
Huasco for iron ore) are not in PortWatch. So the tool is currently reliable as an activity
monitor and not as a customs nowcast, and the page says so.

Next step: add single-commodity corridors where the same method should have real power
(Pilbara and Brazilian iron ore, Australian and South African coal). That is a `registry.json`
edit plus a data back-fill; no code changes.

## How it is built

```
registry.json          corridors, ports, countries, price series (the only place with domain knowledge)
monitor/
  portwatch.py         IMF PortWatch client and daily cache (re-pulls a 45-day revision window)
  customs.py           UN Comtrade client and monthly cache (keyless endpoint, rate-limit aware)
  prices.py            IMF commodity prices via FRED
  stats.py             rolling activity, robust z-score, NNLS bridge, pseudo-real-time scoring
  build.py             caches -> web/data/monitor.json
tests/                 offline unit tests, including a look-ahead tamper test for the scoring
web/index.html         one static page: vanilla JS, hand-written SVG charts, Leaflet map
.github/workflows/update.yml   test -> refresh data -> commit caches -> deploy
```

Ports are assigned to a corridor on prior knowledge of what they ship, never on fit; the
regression then estimates how much of each port's tonnage is the commodity. The intercept
stands for cargo loaded at ports PortWatch does not cover.

## Run it

```bash
pip install -r requirements-dev.txt
python -m pytest -q
python -m monitor build                     # rebuild page data from the committed caches (no network)
python -m monitor update --skip-customs     # refresh port data and prices
python -m http.server 8000 --directory web
```

## Data and limits

- **IMF PortWatch**: daily port calls and trade-volume estimates from satellite AIS (Cerdeiro,
  Komaromi, Liu and Saeed, IMF WP/20/57). Tonnage is modelled from vessel size and draught,
  not read from manifests. Published weekly, about a week behind; recent weeks are revised.
- **UN Comtrade**: monthly net weight by HS code as reported by national customs, two to three
  months behind. The month is the declaration date, not the sailing date.
- Only bulk cargo is covered. Copper cathodes and lithium products move in containers and
  cannot be told apart from other boxes.

## Design history

Version 1 collected AIS positions itself from a free terrestrial feed and matched them to
hand-drawn berth polygons. In four months it logged 74 port-call events at 2 of its 11
terminals: coverage, not code, was the binding constraint, and it needed an always-on machine.
Version 2 keeps the registry-driven design and the anomaly logic but takes port activity from
PortWatch, which has full coverage and history back to 2019, and adds the customs validation.
Version 1 is preserved at tag `v1-ais-collector`.

Built by Lucas Leturia with Claude Code.
