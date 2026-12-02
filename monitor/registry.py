"""The only reader of registry.json. Everything else gets its domain knowledge here."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


SOURCES = {
    "comtrade": "UN Comtrade (national customs)",
    "bcrp": "Banco Central de Reserva del Peru (customs records)",
}


@dataclass(frozen=True)
class Port:
    id: str
    name: str
    country: str
    lat: float
    lon: float
    cargo: str


@dataclass(frozen=True)
class Corridor:
    id: str
    label: str
    title: str
    country: str
    commodity: str
    ports: tuple[str, ...]
    source: str               # "comtrade" or "bcrp"
    codes: tuple[str, ...]    # HS codes (comtrade) or one series code (bcrp)
    tonnes_per_unit: float    # bcrp only: tonnes per reported unit
    customs_label: str
    note: str


@dataclass(frozen=True)
class Registry:
    countries: dict[str, dict]
    prices: dict[str, dict]
    ports: dict[str, Port]
    corridors: tuple[Corridor, ...]

    @classmethod
    def load(cls, path: Path) -> "Registry":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        ports = {pid: Port(id=pid, **spec) for pid, spec in raw["ports"].items()}
        corridors = tuple(
            Corridor(
                id=c["id"],
                label=c["label"],
                title=c["title"],
                country=c["country"],
                commodity=c["commodity"],
                ports=tuple(c["ports"]),
                source=c["customs"].get("source", "comtrade"),
                codes=tuple(c["customs"].get("hs") or [c["customs"]["series"]]),
                tonnes_per_unit=float(c["customs"].get("tonnes_per_unit", 1.0)),
                customs_label=c["customs"]["label"],
                note=c.get("note", ""),
            )
            for c in raw["corridors"]
        )
        reg = cls(raw["countries"], raw["prices"], ports, corridors)
        reg.validate()
        return reg

    def validate(self) -> None:
        ids = [c.id for c in self.corridors]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate corridor id in registry")
        for c in self.corridors:
            if c.country not in self.countries:
                raise ValueError(f"{c.id}: unknown country {c.country}")
            if c.commodity not in self.prices:
                raise ValueError(f"{c.id}: no price series for commodity {c.commodity}")
            if not c.ports or not c.codes:
                raise ValueError(f"{c.id}: needs at least one port and one official series")
            if c.source not in SOURCES:
                raise ValueError(f"{c.id}: unknown customs source {c.source}")
            if c.source == "comtrade" and "comtrade_reporter" not in self.countries[c.country]:
                raise ValueError(f"{c.id}: {c.country} has no comtrade_reporter")
            for pid in c.ports:
                if pid not in self.ports:
                    raise ValueError(f"{c.id}: unknown port {pid}")
                if self.ports[pid].country != c.country:
                    raise ValueError(f"{c.id}: port {pid} is not in {c.country}")

    def port_ids(self) -> list[str]:
        """Every port used by at least one corridor."""
        return sorted({pid for c in self.corridors for pid in c.ports})

    def customs_requests(self) -> dict[str, list[str]]:
        """Comtrade reporter code -> HS codes needed."""
        out: dict[str, set[str]] = {}
        for c in self.corridors:
            if c.source == "comtrade":
                out.setdefault(self.countries[c.country]["comtrade_reporter"], set()).update(c.codes)
        return {rep: sorted(hs) for rep, hs in out.items()}

    def bcrp_requests(self) -> dict[str, float]:
        """BCRP series code -> tonnes per reported unit."""
        return {c.codes[0]: c.tonnes_per_unit for c in self.corridors if c.source == "bcrp"}

    def reporter(self, corridor: Corridor) -> str:
        """Key under which the corridor's official series sits in the customs cache."""
        if corridor.source == "bcrp":
            return "BCRP"
        return self.countries[corridor.country]["comtrade_reporter"]

    def source_name(self, corridor: Corridor) -> str:
        return SOURCES[corridor.source]
