import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from monitor import bcrp, build, customs, portwatch, prices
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


def test_bcrp_parse_converts_units_and_skips_unpublished():
    payload = {"periods": [
        {"name": "Jan.2019", "values": ["197.9"]},
        {"name": "Feb.2019", "values": ["n.d."]},
        {"name": "Dec.2025", "values": ["240.5"]},
    ]}
    rows = bcrp.parse(payload, "PN38783BM", tonnes_per_unit=1000)
    assert [r["period"] for r in rows] == ["2019-01", "2025-12"]
    assert rows[0]["net_kg"] == pytest.approx(197.9 * 1000 * 1000)
    assert {r["reporter"] for r in rows} == {"BCRP"} and {r["hs"] for r in rows} == {"PN38783BM"}


def test_registry_routes_each_corridor_to_its_official_source():
    reg = Registry.load(ROOT / "registry.json")
    for c in reg.corridors:
        if c.source == "bcrp":
            assert reg.reporter(c) == "BCRP" and c.codes[0] in reg.bcrp_requests()
        else:
            assert set(c.codes) <= set(reg.customs_requests()[reg.reporter(c)])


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


def test_customs_series_treats_value_without_weight_as_missing_not_zero():
    cust = pd.DataFrame({
        "reporter": ["36"] * 3, "period": ["2025-04", "2025-05", "2025-06"], "hs": ["2601"] * 3,
        "net_kg": [73e9, 0.0, 85e9], "value_usd": [6.1e9, 6.6e9, 7.0e9],
    })
    s = build.customs_series(cust, "36", ("2601",))
    assert list(s.index) == ["2025-04", "2025-06"]          # May has a value but no weight
    explicit_zero = cust.assign(value_usd=[6.1e9, 0.0, 7.0e9])
    assert build.customs_series(explicit_zero, "36", ("2601",)).loc["2025-05"] == 0.0  # a true zero stays


def test_report_prints_one_row_per_corridor(synthetic_doc):
    from monitor.__main__ import report
    text = report(synthetic_doc)
    rows = [line for line in text.splitlines() if line.startswith("| C |")]
    assert len(rows) == 1 and "(p = " in rows[0]


def _row(reporter, period, hs="2601"):
    return {"reporter": reporter, "period": period, "hs": hs, "net_kg": 1.0, "value_usd": 1.0}


def test_customs_backfill_stops_on_quota_and_resumes_after_the_last_cached_month(tmp_path, monkeypatch):
    monkeypatch.setattr(customs, "PAUSE_S", 0)
    path = tmp_path / "customs.csv"
    calls = []

    def quota_after_three(reporter, period, hs_codes, retries=4):
        calls.append((reporter, period))
        if len(calls) > 3:
            raise customs.QuotaExhausted("out")
        return [_row(reporter, period)]

    monkeypatch.setattr(customs, "fetch_month", quota_after_three)
    cache = customs.update_cache(path, {"36": ["2601"], "76": ["2601"]}, today=date(2019, 12, 15))
    assert set(cache["period"]) == {"2019-01", "2019-02", "2019-03"}      # kept what was fetched
    assert {r for r, _ in calls} == {"36"}                                 # never moved on to the next reporter

    calls.clear()
    monkeypatch.setattr(customs, "fetch_month", lambda r, p, h, retries=4: calls.append((r, p)) or [_row(r, p)])
    cache = customs.update_cache(path, {"36": ["2601"], "76": ["2601"]}, today=date(2019, 12, 15))
    assert [p for r, p in calls if r == "36"][0] == "2019-04"             # resumed, did not start over
    assert len(cache[cache["reporter"] == "76"]) == 11                     # the new reporter got its full history


def test_customs_does_not_rerequest_permanent_gaps():
    seen = {p: {"2601"} for p in ["2019-01", "2019-02", "2024-01", "2025-04"]}
    todo = customs._months_to_request(seen, ["2601"], last_complete="2026-10")
    assert todo[0] == "2025-05" and todo[-1] == "2026-10"                  # only what follows the last cached month


def _pw(rows):
    return pd.DataFrame([[d, "port1", 1, tonnes, 0, 1, tonnes] for d, tonnes in rows], columns=portwatch.COLS)


def test_revision_summary_measures_changes_to_days_already_cached():
    cache = _pw([("2026-01-01", 100), ("2026-01-20", 100), ("2026-01-30", 100)])
    fresh = _pw([("2026-01-20", 100), ("2026-01-30", 150), ("2026-02-05", 80)])   # new release, one day revised up
    rev = portwatch.revision_summary(cache, fresh, date(2026, 2, 10)).set_index("days_back")
    assert rev.loc["0-6", ["old_tonnes", "new_tonnes"]].tolist() == [100, 150]
    assert rev.loc["7-13", ["old_tonnes", "new_tonnes"]].tolist() == [100, 100]
    assert "28+" not in rev.index                                                  # 2026-01-01 was not re-pulled


def test_revision_summary_is_silent_without_a_new_release():
    cache = _pw([("2026-01-29", 100), ("2026-01-30", 100)])
    same_release = _pw([("2026-01-29", 120), ("2026-01-30", 100)])
    assert portwatch.revision_summary(cache, same_release, date(2026, 2, 1)).empty
