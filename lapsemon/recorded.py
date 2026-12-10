#!/usr/bin/env python3
"""
lapsemon.recorded - an SNMP transport that answers from snmpsim .snmprec recordings.

A port of the reading half of LibreNMS's tests/Mocks/SnmprecSnmpBackend
(GPL-3.0-or-later): no agent, no sockets. It returns typed Varbinds
(lapsemon.snmp); lapsemon.snmp.Probe resolves names and formats strings on top.

    from lapsemon.recorded import RecordedProbe, RecordedTransport
    probe = RecordedProbe.from_file("librenms/tests/snmpsim/junos_ex.snmprec", symbols=idx)
    probe.get("SNMPv2-MIB::sysDescr.0")
    probe.walk_items("IF-MIB::ifDescr")

.snmprec lines are 'oid|type|value'. Types: 2 integer, 4 string, 5 null,
6 OID, 64 IpAddress, 65 Counter32, 66 Gauge32, 67 TimeTicks, 68 Opaque,
70 Counter64; an 'x' suffix means the value is hex. Like the LibreNMS backend,
4 strings are trimmed and 6 OIDs lose their dots at either end.

Contexts: a recording 'stem' with context 'ctx' is read from 'stem@ctx.snmprec'
(snmpsim's community@context, the names in LibreNMS tests/snmpsim), or
'stem_ctx.snmprec' (the name LibreNMS's mock builds) when that is absent. A
context with no recording answers as an empty agent.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Optional, Sequence

from .snmp import (COUNTER32, COUNTER64, GAUGE32, INTEGER, IP_ADDRESS, NO_SUCH_INSTANCE, NULL,
                   OBJECT_IDENTIFIER, OCTET_STRING, OPAQUE, TIMETICKS, Probe, Varbind, oid_key)

__all__ = ["RecordedTransport", "RecordedProbe", "parse_snmprec", "oid_key"]

_TYPES = {"2": INTEGER, "4": OCTET_STRING, "5": NULL, "6": OBJECT_IDENTIFIER, "64": IP_ADDRESS,
          "65": COUNTER32, "66": GAUGE32, "67": TIMETICKS, "68": OPAQUE, "70": COUNTER64}
_INTS = {"2", "65", "66", "67", "70"}


def _unhex(h: str) -> Optional[bytes]:
    h = h.strip()
    if len(h) % 2:
        h = "0" + h
    try:
        return bytes.fromhex(h)
    except ValueError:
        return None


def _value(code: str, data: str):
    """(type name, value) for one snmprec entry. Unparseable values stay str."""
    hexed = code.endswith("x")
    base = code[:-1] if hexed else code
    typ = _TYPES.get(base, base)
    if base in ("4", "68"):
        if hexed:
            raw = _unhex(data)
            return typ, raw if raw is not None else data
        if base == "4":
            data = data.strip()
        return typ, data.encode("utf-8", errors="surrogateescape")
    if base == "6":
        return typ, data.strip().strip(".")
    if base == "64":
        if hexed:
            raw = _unhex(data)
            if raw is not None and len(raw) == 4:
                return typ, str(ipaddress.IPv4Address(raw))
        return typ, data.strip()
    if base == "5":
        return typ, None
    if base in _INTS:
        try:
            return typ, int(data.strip(), 16 if hexed else 10)
        except ValueError:
            return typ, data
    return typ, data


def parse_snmprec(text: str) -> dict:
    """Parse .snmprec text into {numeric oid: Varbind}, LibreNMS mock rules."""
    out = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            continue
        oid, code, data = parts
        oid = oid.strip().lstrip(".")
        typ, value = _value(code.strip(), data)
        out[oid] = Varbind(oid, typ, value)
    return out


def _read(path: Path) -> dict:
    # surrogateescape keeps undecodable bytes intact through to the OCTET STRING value
    return parse_snmprec(path.read_bytes().decode("utf-8", errors="surrogateescape"))


class _Recording:
    def __init__(self, records: dict):
        self.records = records
        self.sorted = sorted(records, key=oid_key)


class RecordedTransport:
    """SnmpTransport over one recording, plus its context recordings when given a path."""

    def __init__(self, records: dict, name: str = "", path: Optional[Path] = None):
        self.name = name
        self.path = path
        self._by_context = {None: _Recording(records)}

    @classmethod
    def from_file(cls, path: "str | Path") -> "RecordedTransport":
        p = Path(path)
        return cls(_read(p), name=p.stem, path=p)

    @property
    def records(self) -> dict:
        return self._by_context[None].records

    def _recording(self, context: Optional[str]) -> _Recording:
        context = context or None
        rec = self._by_context.get(context)
        if rec is None:
            records = {}
            if self.path is not None:
                for cand in (f"{self.path.stem}@{context}", f"{self.path.stem}_{context}"):
                    f = self.path.with_name(cand + self.path.suffix)
                    if f.is_file():
                        records = _read(f)
                        break
            rec = self._by_context[context] = _Recording(records)
        return rec

    def get_items(self, oids: Sequence[str], context: Optional[str] = None) -> list:
        records = self._recording(context).records
        out = []
        for oid in oids:
            oid = oid.lstrip(".")
            out.append(records.get(oid) or Varbind(oid, NO_SUCH_INSTANCE, None))
        return out

    def walk_items(self, oid: str, context: Optional[str] = None) -> list:
        rec = self._recording(context)
        num = oid.lstrip(".")
        prefix = num + "."
        return [rec.records[k] for k in rec.sorted if k == num or k.startswith(prefix)]


class RecordedProbe(Probe):
    """Probe over a RecordedTransport. Kept as the one-line entry point for tests and tools."""

    def __init__(self, records: dict, symbols=None, name: str = "", path: Optional[Path] = None,
                 groups=None):
        super().__init__(RecordedTransport(records, name=name, path=path), symbols, name=name,
                         groups=groups)

    @classmethod
    def from_file(cls, path: "str | Path", symbols=None) -> "RecordedProbe":
        p = Path(path)
        return cls(_read(p), symbols, name=p.stem, path=p)

    @property
    def records(self) -> dict:
        return self.transport.records
