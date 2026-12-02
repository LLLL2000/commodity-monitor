"""The page reads monitor.json by key name. If build.py renames or drops a key the
page silently renders 'n/a', so pin the contract here."""
import json
import re
from pathlib import Path

from monitor import build
from monitor.registry import Registry

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


def _function(name: str) -> str:
    """Source of one top-level `function name(...)` in the page script."""
    start = PAGE.index(f"\nfunction {name}(")
    end = PAGE.find("\nfunction ", start + 1)
    return PAGE[start:end if end != -1 else len(PAGE)]


def _keys_used(source: str, var: str) -> set[str]:
    """Property names read off the object named `var` (e.g. `ev.rmse_ratio`)."""
    return set(re.findall(rf"(?<![\w.]){re.escape(var)}\.([a-z_0-9]+)\b", source))


def test_page_only_reads_keys_the_build_emits(synthetic_doc):
    c = synthetic_doc["corridors"][0]
    tiles, validation, ports = _function("renderTiles"), _function("renderValidation"), _function("renderPorts")
    assert _keys_used(tiles, "k") <= set(c["kpi"])
    assert _keys_used(tiles, "price") <= set(synthetic_doc["prices"]["copper"])
    assert _keys_used(validation, "ev") <= set(c["evaluation"])
    assert _keys_used(validation, "m") <= set(c["monthly"])
    assert _keys_used(validation, "nc") <= set(c["monthly"]["nowcasts"][0])
    assert _keys_used(ports, "p") <= set(c["ports"][0])
    assert _keys_used(_function("renderActivity"), "a") <= set(c["activity"])
    assert _keys_used(PAGE, "DOC") <= set(synthetic_doc)
    overview = _function("renderOverview")
    assert _keys_used(overview, "k") <= set(c["kpi"]) and _keys_used(overview, "ev") <= set(c["evaluation"])
    assert _keys_used(overview, "c") <= set(c)
    assert len(_keys_used(validation, "ev")) >= 8  # the regex really is finding the reads


def test_page_has_no_external_data_dependency():
    """Only the map library and its tiles may come from another origin."""
    hosts = set(re.findall(r"https://([a-z0-9.{}-]+)/", PAGE))
    allowed = {"unpkg.com", "tile.openstreetmap.org", "www.openstreetmap.org", "portwatch.imf.org",
               "comtradeplus.un.org", "github.com", "api.fontshare.com"}
    assert hosts <= allowed, hosts - allowed


def test_generated_document_is_strict_json(synthetic_doc):
    json.dumps(synthetic_doc, allow_nan=False)
    assert Registry  # imported so a broken registry module fails collection here too
    assert build.INTERVAL_Z > 1
