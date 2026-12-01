"""Command line: `python -m monitor update` refreshes the caches and rebuilds the
page data; `python -m monitor build` rebuilds from the caches without any network."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from . import build as build_mod
from . import customs, portwatch, prices
from .registry import Registry

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "web" / "data" / "monitor.json"


def main() -> None:
    parser = argparse.ArgumentParser(prog="monitor")
    parser.add_argument("command", choices=["update", "build"])
    parser.add_argument("--skip-customs", action="store_true",
                        help="do not query UN Comtrade (it is slow and rate-limited)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    log = logging.getLogger("monitor")

    reg = Registry.load(ROOT / "registry.json")
    paths = {
        "daily": DATA / "portwatch_daily.csv",
        "customs": DATA / "customs_monthly.csv",
        "prices": DATA / "prices_monthly.csv",
    }
    if args.command == "update":
        daily = portwatch.update_cache(paths["daily"], reg.port_ids())
        if args.skip_customs:
            cust = customs.load_cache(paths["customs"])
        else:
            cust = customs.update_cache(paths["customs"], reg.customs_requests())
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
