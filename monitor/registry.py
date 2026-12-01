"""The only reader of registry.json. Everything else gets its domain knowledge here."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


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
    hs: tuple[str, ...]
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
                hs=tuple(c["customs"]["hs"]),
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
            if not c.ports or not c.hs:
                raise ValueError(f"{c.id}: needs at least one port and one HS code")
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
            out.setdefault(self.countries[c.country]["comtrade_reporter"], set()).update(c.hs)
        return {rep: sorted(hs) for rep, hs in out.items()}

    def reporter(self, corridor: Corridor) -> str:
        return self.countries[corridor.country]["comtrade_reporter"]
