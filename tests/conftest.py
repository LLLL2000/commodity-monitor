"""Shared fixtures: a small synthetic world with a known answer, so the whole
pipeline can be exercised without the network."""
import json

import numpy as np
import pandas as pd
import pytest

from monitor import build
from monitor.registry import Registry


@pytest.fixture
def synthetic():
    """Two-port, one-corridor world where customs = 0.25 * port A + 0.0 * port B."""
    reg_raw = {
        "countries": {"CHL": {"name": "Chile", "comtrade_reporter": "152"}},
        "prices": {"copper": {"label": "Copper", "fred_series": "X", "unit": "USD/t"}},
        "ports": {
            "A": {"name": "A", "country": "CHL", "lat": -23.0, "lon": -70.0, "cargo": "copper"},
            "B": {"name": "B", "country": "CHL", "lat": -20.0, "lon": -70.0, "cargo": "salt"},
        },
        "corridors": [{"id": "c", "label": "C", "title": "C", "country": "CHL", "commodity": "copper",
                       "ports": ["A", "B"], "customs": {"hs": ["2603"], "label": "x", "unit": "t"}}],
    }
    rng = np.random.default_rng(7)
    days = pd.date_range("2019-01-01", "2026-11-20", freq="D")
    rows = []
    for pid, mean in [("A", 9000), ("B", 20000)]:
        t = rng.poisson(mean, len(days))
        rows.append(pd.DataFrame({"date": days.strftime("%Y-%m-%d"), "portid": pid,
                                  "portcalls_dry_bulk": rng.poisson(0.5, len(days)),
                                  "export_dry_bulk": t, "import_dry_bulk": 0,
                                  "portcalls": 1, "export": t}))
    daily = pd.concat(rows, ignore_index=True)
    a_month = daily[daily.portid == "A"].groupby(daily["date"].str[:7])["export_dry_bulk"].sum()
    published = a_month.loc[:"2026-08"]
    cust = pd.DataFrame({"reporter": "152", "period": published.index, "hs": "2603",
                         "net_kg": 0.25 * published.to_numpy() * 1000, "value_usd": 1.0})
    px = pd.DataFrame({"commodity": "copper",
                       "period": [str(p) for p in pd.period_range("2019-01", "2026-10", freq="M")],
                       "price": np.linspace(6000, 10000, 94)})
    return reg_raw, daily, cust, px


@pytest.fixture
def synthetic_doc(synthetic, tmp_path):
    reg_raw, daily, cust, px = synthetic
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(reg_raw), encoding="utf-8")
    return build.build(Registry.load(path), daily, cust, px)
