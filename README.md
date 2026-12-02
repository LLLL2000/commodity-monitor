# Seaborne Export Monitor

**Live:** https://llll2000.github.io/commodity-monitor/

Customs data on commodity exports arrive one to three months late. Ships are visible the same
week. This project asks how much of the official monthly export figure can be known early from
ship movements alone, answers it corridor by corridor with an out-of-sample test, and keeps the
answer on a live page that refreshes itself every day.

It covers eight export corridors (iron ore, coal and copper concentrate from Australia, South Africa, Peru and Chile)
and 25 ports.

## What it does

1. **Activity monitor.** Daily dry-bulk export tonnage and vessel calls for the ports of each
   corridor, from IMF PortWatch (satellite AIS). Read as a 28-day rolling sum and compared with
   the corridor's own previous two years (median and MAD), flagged beyond two robust standard
   deviations. Each port gets the same treatment.
2. **Bridge to customs.** Monthly official export volume is regressed on the monthly tonnage of
   each port by non-negative least squares. The model also estimates what share of a month's
   loadings customs books one month later, since ships sail before declarations are final.
3. **Out-of-sample score.** Every month from the fourth year on is nowcast by a model that was
   estimated only on customs data already published at that time (two-month publication lag).
   The nowcast is compared with two naive rules built from the same information: the mean of the
   last 12 published months, and the same month one year earlier. Differences are tested with a
   one-sided Diebold-Mariano test (Harvey-Leybourne-Newbold correction).
4. **Honest reporting.** The page prints the score for every corridor and says so in words when
   the port signal does not help.

## Results

<!-- SCOREBOARD:START -->
| Corridor | Months scored | Nowcast error (MAPE) | 12-month-mean rule (MAPE) | RMSE ratio vs 12-month mean | RMSE ratio vs same month last year | Customs volume attributed to covered ports |
|---|---|---|---|---|---|---|
| Australia, iron ore | 48 | 2.6% | 6.1% | 0.48 (p = 0.001) | 0.73 (p = 0.090) | 96.0% |
| Australia, coal | 53 | 2.6% | 8.0% | 0.33 (p < 0.001) | 0.32 (p < 0.001) | 93.4% |
| South Africa, coal | 18 | 6.2% | 8.2% | 0.72 (p < 0.001) | 0.94 (p = 0.309) | 73.9% |
| South Africa, iron ore | 25 | 9.1% | 11.2% | 0.74 (p = 0.016) | 0.93 (p = 0.382) | 55.7% |
| Chile, copper concentrate | 55 | 10.4% | 10.2% | 1.04 (p = 0.700) | 0.88 (p = 0.110) | 41.6% |
| Chile, iron ore | 55 | 24.4% | 24.0% | 1.07 (p = 0.711) | 0.97 (p = 0.422) | 49.2% |
| Peru, copper concentrate | 55 | 10.6% | 12.7% | 0.86 (p = 0.071) | 0.67 (p = 0.005) | 65.4% |
| Peru, iron ore | 55 | 20.4% | 42.0% | 0.77 (p = 0.155) | 0.63 (p = 0.038) | 86.7% |

Port data through 2026-11-27. A ratio below 1 means the port-based nowcast had the smaller error; p is a one-sided Diebold-Mariano test.
<!-- SCOREBOARD:END -->

Reproduce the table with `python -m monitor report`.

Three things stand out.

- **It works where ports are single-purpose.** For Australian coal and iron ore the nowcast
  error is a half to a third of the naive rules', and the estimated weights for Port Hedland,
  Newcastle and Hay Point are close to one: a tonne that PortWatch sees leaving is a tonne in the
  customs data. For Peru's copper ports the weight on Matarani is about 0.23 tonnes of contained
  copper per tonne loaded, which is what a typical concentrate grade implies.
- **It fails where ports are mixed or missing, and the page says so.** In Chile, copper
  concentrate shares its bays with salt, iron ore, coal and acid, customs records it by copper
  content, and two important loaders (Los Vilos for copper, Huasco for iron ore) are not in
  PortWatch. The model attributes under half of the customs volume to the covered ports and
  does not beat the 12-month mean. Chile is kept as a documented hard case, not dropped.
- **Official data needed cleaning before it could be a benchmark.** UN Comtrade carries a trade
  value but no weight for Australian iron ore in several months; read naively those are months
  of zero exports and they wreck the score. They are treated as missing, never imputed. Peru
  has multi-year gaps in its monthly Comtrade reporting, so its benchmark comes from the central bank.

## How it is built

```
registry.json          corridors, ports, countries, price series: the only place with domain knowledge
monitor/
  portwatch.py         IMF PortWatch client and daily cache (re-pulls a 45-day revision window)
  customs.py           UN Comtrade client and monthly cache (keyless endpoint, rate-limit aware)
  bcrp.py              Banco Central de Reserva del Peru export-volume series
  prices.py            IMF commodity prices via FRED
  stats.py             rolling activity, robust z-score, NNLS bridge, pseudo-real-time scoring, DM test
  build.py             caches -> web/data/monitor.json
tests/                 offline unit tests (no network)
web/index.html         one static page: vanilla JS, hand-written SVG charts, Leaflet map
.github/workflows/update.yml   test -> refresh data -> commit caches -> deploy to GitHub Pages
```

No server, no database, no API keys. A scheduled GitHub Actions job runs the tests, refreshes
the three caches, rebuilds the page data and deploys. If port data ever go more than three weeks
stale, the page shows a banner instead of pretending to be live.

Two rules keep the score honest:

- **Ports are assigned on prior knowledge, never on fit.** A candidate port is any PortWatch
  port that serves a mine or terminal of the corridor's commodity. The regression then decides
  how much of each port's tonnage is the commodity; a port that carries none gets a weight of zero.
- **The scoring never sees the future.** `tests/test_stats.py` tampers with customs values at
  and after the cut-off and checks that the nowcast does not move.

Adding a corridor is an edit to `registry.json` and nothing else; the pipeline back-fills the
history on its next run.

## Run it

```bash
pip install -r requirements-dev.txt
python -m pytest -q
python -m monitor build                     # rebuild page data from the committed caches, no network
python -m monitor report                    # print the scoreboard
python -m monitor update --skip-customs     # refresh port data, Peru's official series and prices
python -m monitor update                    # also refresh UN Comtrade (slow: one month per request)
python -m http.server 8000 --directory web
```

## Data and limits

- **IMF PortWatch**: daily port calls and trade-volume estimates from satellite AIS (Cerdeiro,
  Komaromi, Liu and Saeed, "World Seaborne Trade in Real Time", IMF WP/20/57). Tonnage is modelled
  from vessel size and draught, not read from manifests. Published weekly, about a week behind;
  the most recent weeks are revised, so the pipeline re-pulls them on every run and logs how much
  each release changed days it already had (`data/portwatch_revisions.csv`).
- **UN Comtrade**: monthly net weight by HS code as reported by national customs, one to three
  months behind. The month is the declaration date, not the sailing date.
- **Banco Central de Reserva del Peru**: monthly export volumes by product, from customs records.
- **Prices**: IMF Primary Commodity Prices, monthly averages, via FRED.
- Only bulk cargo is covered. Copper cathodes and lithium products move in containers and
  cannot be told apart from other boxes.
- The evaluation sample is short (about four and a half years of monthly nowcasts). The
  p-values are there to show which gains are distinguishable from noise and which are not.

## Design history

Version 1 collected AIS positions itself from a free terrestrial feed and matched them to
hand-drawn berth polygons. In four months it logged 74 port-call events at 2 of its 11
terminals: coverage, not code, was the binding constraint, and it needed an always-on machine.
Version 2 keeps the registry-driven design and the anomaly logic, takes port activity from
PortWatch (full coverage, history back to 2019) and adds the customs validation. Version 1 is
preserved at tag `v1-ais-collector`.

Built by Lucas Leturia with Claude Code.
