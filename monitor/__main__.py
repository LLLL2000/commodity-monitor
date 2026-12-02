"""Command line: `python -m monitor update` refreshes the caches and rebuilds the
page data; `python -m monitor build` rebuilds from the caches without any network;
`python -m monitor report` prints the scoreboard of the last build as Markdown."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from . import build as build_mod
from . import bcrp, customs, portwatch, prices
from .registry import Registry

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "web" / "data" / "monitor.json"


def report(doc: dict) -> str:
    """The out-of-sample scoreboard as a Markdown table (this is the table in the README)."""
    def pct(x):
        return "n/a" if x is None else f"{x * 100:.1f}%"

    def ratio(r, p):
        if r is None:
            return "n/a"
        if p is None:
            return f"{r:.2f}"
        return f"{r:.2f} (p < 0.001)" if p < 0.001 else f"{r:.2f} (p = {p:.3f})"

    lines = [
        "| Corridor | Months scored | Nowcast error (MAPE) | 12-month-mean rule (MAPE) | RMSE ratio vs 12-month mean "
        "| RMSE ratio vs same month last year | Customs volume attributed to covered ports |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in doc["corridors"]:
        e = c["evaluation"]
        lines.append(
            f"| {c['title'].replace(' - ', ', ')} | {e['n']} | {pct(e['mape_model'])} | {pct(e['mape_benchmark'])} "
            f"| {ratio(e['rmse_ratio'], e['dm_p_benchmark'])} | {ratio(e['rmse_ratio_seasonal'], e['dm_p_seasonal'])} "
            f"| {pct(e['coverage_12m'])} |"
        )
    lines.append("")
    lines.append(f"Port data through {doc['data_through']}. A ratio below 1 means the port-based nowcast had the smaller error; "
                 "p is a one-sided Diebold-Mariano test.")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(prog="monitor")
    parser.add_argument("command", choices=["update", "build", "report"])
    parser.add_argument("--skip-customs", action="store_true",
                        help="do not query UN Comtrade (it is slow and rate-limited)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    log = logging.getLogger("monitor")

    if args.command == "report":
        print(report(json.loads(OUT.read_text(encoding="utf-8"))))
        return

    reg = Registry.load(ROOT / "registry.json")
    paths = {
        "daily": DATA / "portwatch_daily.csv",
        "customs": DATA / "customs_monthly.csv",
        "prices": DATA / "prices_monthly.csv",
    }
    if args.command == "update":
        daily = portwatch.update_cache(paths["daily"], reg.port_ids(),
                                       revisions_path=DATA / "portwatch_revisions.csv")
        if not args.skip_customs:
            customs.update_cache(paths["customs"], reg.customs_requests())
        cust = bcrp.update_cache(paths["customs"], reg.bcrp_requests())  # one quick call per series
        px = prices.update_cache(paths["prices"], {k: v["fred_series"] for k, v in reg.prices.items()})
    else:
        daily = portwatch.load_cache(paths["daily"])
        cust = customs.load_cache(paths["customs"])
        px = prices.load_cache(paths["prices"])

    doc = build_mod.build(reg, daily, cust, px)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    log.info("wrote %s (%d corridors, port data through %s)", OUT, len(doc["corridors"]), doc["data_through"])


if __name__ == "__main__":
    main()
