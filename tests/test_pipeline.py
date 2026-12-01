import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from monitor import build, customs, portwatch, prices
from monitor.registry import Registry

ROOT = Path(__file__).resolve().parent.parent


# --- registry -------------------------------------------------------------
def test_shipped_registry_is_consistent():
    reg = Registry.load(ROOT / "registry.json")
    assert reg.corridors
    assert set(reg.port_ids()) <= set(reg.ports)
    for rep, hs in reg.customs_requests().items():
        assert rep.isdigit() and hs


def test_registry_rejects_port_from_another_country(tmp_path):
    raw = json.loads((ROOT / "registry.json").read_text(encoding="utf-8"))
    corridor = raw["corridors"][0]
    foreign = next(p for p, s in raw["ports"].items() if s["country"] != corridor["country"])
    corridor["ports"].append(foreign)
    bad = tmp_path / "registry.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match=f"is not in {corridor['country']}"):
        Registry.load(bad)


# --- customs --------------------------------------------------------------
def test_month_helpers():
    assert customs.months_between("2019-11", "2020-02") == ["2019-11", "2019-12", "2020-01", "2020-02"]
    assert customs.shift_month("2020-01", -1) == "2019-12"
    assert customs.shift_month("2019-12", 2) == "2020-02"


def test_parse_rows_keeps_world_export_totals_only():
    payload = {"data": [
        {"reporterCode": 152, "period": "202501", "cmdCode": "2603", "flowCode": "X",
         "partnerCode": 0, "netWgt": 3.0e8, "primaryValue": 2.8e9},
        {"reporterCode": 152, "period": "202501", "cmdCode": "2603", "flowCode": "X",
         "partnerCode": 156, "netWgt": 2.0e8, "primaryValue": 1.9e9},
        {"reporterCode": 152, "period": "202501", "cmdCode": "2603", "flowCode": "M",
         "partnerCode": 0, "netWgt": 1.0, "primaryValue": 1.0},
    ]}
    rows = customs.parse_rows(payload)
    assert rows == [{"reporter": "152", "period": "2025-01", "hs": "2603",
                     "net_kg": 3.0e8, "value_usd": 2.8e9}]


def test_customs_cache_fills_gaps_and_writes_explicit_zeros(tmp_path, monkeypatch):
    calls = []

    def fake_fetch(reporter, period, hs_codes, retries=4):
        calls.append(period)
        if period > "2019-03":
            return []  # not published yet
        return [{"reporter": reporter, "period": period, "hs": "2603", "net_kg": 5.0, "value_usd": 1.0}]

    monkeypatch.setattr(customs, "fetch_month", fake_fetch)
    monkeypatch.setattr(customs, "PAUSE_S", 0)
    path = tmp_path / "customs.csv"
    cache = customs.update_cache(path, {"152": ["2601", "2603"]}, today=date(2019, 6, 15))
    assert calls == ["2019-01", "2019-02", "2019-03", "2019-04", "2019-05"]
    assert set(cache["period"]) == {"2019-01", "2019-02", "2019-03"}
    zeros = cache[cache["hs"] == "2601"]
    assert len(zeros) == 3 and (zeros["net_kg"] == 0).all()


# --- portwatch cache ------------------------------------------------------
def test_merge_lets_fresh_rows_replace_revised_days():
    cols = portwatch.COLS
    old = pd.DataFrame([["2026-01-01", "port1", 1, 100, 0, 1, 100],
                        ["2026-01-02", "port1", 0, 0, 0, 0, 0]], columns=cols)
    new = pd.DataFrame([["2026-01-02", "port1", 2, 500, 0, 2, 500],
                        ["2026-01-03", "port1", 1, 50, 0, 1, 50]], columns=cols)
    merged = portwatch.merge(old, new)
    assert merged["date"].tolist() == ["2026-01-01", "2026-01-02", "2026-01-03"]
    assert merged["export_dry_bulk"].tolist() == [100, 500, 50]


# --- prices ---------------------------------------------------------------
def test_parse_fred_csv_drops_missing_and_old_rows():
    text = "observation_date,PCOPPUSDM\n2018-12-01,6000\n2019-01-01,5939.1\n2019-02-01,.\n2019-03-01,6439.5\n"
    df = prices.parse_fred_csv(text, "copper")
    assert df["period"].tolist() == ["2019-01", "2019-03"]
    assert df["price"].tolist() == [5939.1, 6439.5]


# --- build ----------------------------------------------------------------
def test_build_end_to_end(synthetic_doc):
    doc = synthetic_doc

    assert doc["data_through"] == "2026-11-20"
    c = doc["corridors"][0]
    weights = {p["id"]: p["weight"] for p in c["ports"]}
    assert weights["A"] == pytest.approx(0.25, abs=0.01)
    assert weights["B"] == pytest.approx(0.0, abs=0.01)

    m = c["monthly"]
    assert m["periods"][-1] == "2026-10"          # November is partial, so not a complete month
    assert m["last_published"] == "2026-08"
    notes = {n["period"]: n["note"] for n in m["nowcasts"]}
    assert set(notes) == {"2026-09", "2026-10", "2026-11"}
    assert notes["2026-11"] == "run rate from 20 of 30 days"
    assert c["evaluation"]["rmse_ratio"] < 0.2
    assert c["kpi"]["status"] in {"normal", "elevated", "depressed"}
    assert len(c["activity"]["dates"]) == len(c["activity"]["tonnes"])
    assert doc["prices"]["copper"]["last_period"] == "2026-10"


def test_customs_series_requires_every_hs_code():
    cust = pd.DataFrame({
        "reporter": ["152"] * 3, "period": ["2025-01", "2025-01", "2025-02"],
        "hs": ["2603", "2601", "2603"], "net_kg": [1000.0, 2000.0, 5000.0], "value_usd": 1.0,
    })
    s = build.customs_series(cust, "152", ("2601", "2603"))
    assert s.to_dict() == {"2025-01": 3.0}
