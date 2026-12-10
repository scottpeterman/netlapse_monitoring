#!/usr/bin/env python3
"""
lapsemon.ports - the device's ports as other discovery modules look them up.

LibreNMS modules match interfaces through PortCache (by ifName or ifIndex) and
transceivers through the device's transceivers table, i.e. what the ports and
transceivers modules stored earlier. lapsemon does not store ports yet, so:

    Ports.from_rows(rows)      the stored rows, e.g. a fixture's ports test data
    Ports.from_snmp(probe)     IF-MIB ifName/ifDescr, walked on first use
    Ports.none()               no ports (as LibreNMS before the ports module ran)
"""

from __future__ import annotations

from typing import Callable, Iterable, Optional

__all__ = ["Ports"]


class Ports:
    def __init__(self, loader: Optional[Callable[[], list]] = None, rows: Optional[list] = None,
                 transceivers: Iterable = ()):
        self._loader = loader
        self._rows = rows
        self.transceivers = {str(t) for t in transceivers}

    @classmethod
    def from_rows(cls, rows: list, transceivers: Iterable = ()) -> "Ports":
        return cls(rows=[r for r in rows if isinstance(r, dict)], transceivers=transceivers)

    @classmethod
    def none(cls) -> "Ports":
        return cls(rows=[])

    @classmethod
    def from_snmp(cls, probe) -> "Ports":
        def load() -> list:
            from .netsnmp import Options, walk
            opts = Options(quick=True, numeric_enums=True, numeric_timeticks=True, units=False,
                           oid_format="suffix")
            rows: dict = {}
            for col in ("ifName", "ifDescr"):
                for key, value in walk(probe, f"IF-MIB::{col}", opts).items():
                    idx = key.split(".", 1)[1] if "." in key else ""
                    rows.setdefault(idx, {"ifIndex": idx})[col] = value
            return list(rows.values())
        return cls(loader=load)

    @property
    def rows(self) -> list:
        if self._rows is None:
            self._rows = self._loader() if self._loader else []
        return self._rows

    def by_name(self, name: str) -> Optional[str]:
        """PortCache::getByIfName -> ifIndex."""
        for r in self.rows:
            if str(r.get("ifName")) == name:
                return str(r.get("ifIndex"))
        return None

    def by_index(self, ifindex) -> Optional[dict]:
        """PortCache::getByIfIndex."""
        for r in self.rows:
            if str(r.get("ifIndex")) == str(ifindex):
                return r
        return None
