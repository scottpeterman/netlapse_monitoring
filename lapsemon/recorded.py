#!/usr/bin/env python3
"""
lapsemon.recorded - answer SNMP get/walk from snmpsim .snmprec recordings.

A port of LibreNMS's tests/Mocks/SnmprecSnmpBackend (GPL-3.0-or-later): it
reads the recording directly, with no agent and no sockets, and formats
values the way LibreNMS's net-snmp backend returns them. It implements the
pynms-style probe used by lapsemon.defs detection: get(oid, mib_dir, options)
and walk(oid, mib_dir, options).

    from lapsemon.recorded import RecordedProbe
    probe = RecordedProbe.from_file("librenms/tests/snmpsim/junos_ex.snmprec", symbols=idx)
    probe.get("SNMPv2-MIB::sysDescr.0")
    probe.walk("IF-MIB::ifDescr")

.snmprec lines are 'oid|type|value'. Types: 2 integer, 4 string, 4x hex
string, 6 OID, 64 IpAddress, 65 Counter32, 66 Gauge32, 67 TimeTicks,
70 Counter64. Files with '@' in the name hold an SNMP context.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

__all__ = ["RecordedProbe", "parse_snmprec", "oid_key"]

NO_SUCH_INSTANCE = "No Such Instance currently exists at this OID"

# Hex strings LibreNMS shows as MAC addresses (it has no MIB knowledge in the mock).
_MAC_OIDS = ("1.3.6.1.2.1.2.2.1.6", "1.3.6.1.2.1.17.1.1.0", "1.3.6.1.4.1.890.1.5.13.13.8.1.1.20")


def oid_key(oid: str) -> tuple:
    """Sort key: numeric OID order, as an agent walks."""
    return tuple(int(p) for p in oid.split(".") if p.isdigit())


def _mac(hexstr: str) -> str:
    h = re.sub(r"[^0-9A-Fa-f]", "", hexstr).lower().rjust(12, "0")[-12:]
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def parse_snmprec(text: str) -> dict:
    """Parse .snmprec text into {numeric oid: (type, value)}, LibreNMS mock rules."""
    out = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            continue
        oid, typ, data = parts
        oid = oid.strip().lstrip(".")
        if typ == "4":
            data = data.strip()
        elif typ == "6":
            data = data.strip(".")
        elif typ == "4x":
            if oid.startswith(_MAC_OIDS):
                data = _mac(data)
            else:
                h = data.strip()
                if len(h) % 2:
                    h = "0" + h
                try:
                    data = bytes.fromhex(h).decode("latin-1")
                except ValueError:
                    pass
        out[oid] = (typ, data)
    return out


def _numeric_output(options: Optional[str]) -> bool:
    """True when net-snmp output options ask for numeric OIDs (-On, -OnQ, ...)."""
    if not options:
        return False
    for tok in str(options).split():
        if tok.startswith("-O") and "n" in tok[2:]:
            return True
    return False


class RecordedProbe:
    """SnmpProbe over one recording. symbols resolves MIB::name and formats OID values."""

    def __init__(self, records: dict, symbols=None, name: str = ""):
        self.name = name
        self.records = records
        self._sorted = sorted(records, key=oid_key)
        self.symbols = symbols
        self.unresolved: list = []      # MIB::names asked for that could not be translated

    @classmethod
    def from_file(cls, path: "str | Path", symbols=None) -> "RecordedProbe":
        p = Path(path)
        return cls(parse_snmprec(p.read_text(encoding="utf-8", errors="replace")), symbols,
                   name=p.stem)

    # ---- helpers ----

    def _groups(self, mib_dir: Optional[str]) -> list:
        if self.symbols is None:
            return []
        extra = [d.strip() for d in str(mib_dir or "").split(",") if d.strip()]
        return self.symbols.groups_for("", extra=extra)

    def numeric(self, oid: str, mib_dir: Optional[str] = None) -> Optional[str]:
        """OID as written (numeric or MIB::name[.suffix]) -> numeric without leading dot."""
        oid = str(oid).strip()
        if re.fullmatch(r"\.?\d+(\.\d+)*", oid):
            return oid.lstrip(".")
        if self.symbols is not None and "::" in oid:
            num = self.symbols.numeric(oid, self._groups(mib_dir))
            if num:
                return num
        self.unresolved.append(oid)
        return None

    def _format(self, typ: str, data: str, mib_dir: Optional[str], options: Optional[str]) -> str:
        if typ == "6":
            if _numeric_output(options) or self.symbols is None:
                return "." + data
            return self.symbols.name_for(data, self._groups(mib_dir)) or "." + data
        return data

    # ---- SnmpProbe ----

    def get(self, oid: str, mib_dir: Optional[str] = None, options: Optional[str] = None) -> Optional[str]:
        """Value, or None when the OID is absent (LibreNMS: response not valid)."""
        num = self.numeric(oid, mib_dir)
        if num is None or num not in self.records:
            return None
        typ, data = self.records[num]
        return self._format(typ, data, mib_dir, options)

    def walk(self, oid: str, mib_dir: Optional[str] = None, options: Optional[str] = None) -> Iterable[str]:
        """Values of the OID and everything under it, in OID order."""
        num = self.numeric(oid, mib_dir)
        if num is None:
            return []
        prefix = num + "."
        return [self._format(*self.records[k], mib_dir, options)
                for k in self._sorted if k == num or k.startswith(prefix)]

    def walk_items(self, oid: str, mib_dir: Optional[str] = None,
                   options: Optional[str] = None) -> list:
        """(numeric oid, value) pairs, for discovery code that needs the index."""
        num = self.numeric(oid, mib_dir)
        if num is None:
            return []
        prefix = num + "."
        return [(k, self._format(*self.records[k], mib_dir, options))
                for k in self._sorted if k == num or k.startswith(prefix)]

    # ---- detection inputs ----

    def sys_descr(self) -> str:
        v = self.records.get("1.3.6.1.2.1.1.1.0")
        return v[1] if v else ""

    def sys_object_id(self) -> str:
        v = self.records.get("1.3.6.1.2.1.1.2.0")
        return ("." + v[1]) if v and v[1] else ""
