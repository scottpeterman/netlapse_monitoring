#!/usr/bin/env python3
"""
lapsemon.snmp - the SNMP probe protocol: typed transport, string formatting on top.

Two layers, so discovery and detection behave the same whichever library sends
the packets:

    SnmpTransport   numeric OIDs in, Varbind(oid, type, value) out, optional
                    SNMP context. RecordedTransport (lapsemon.recorded) answers
                    from snmpsim recordings; a pysnmp transport comes next.
    Probe           wraps a transport and a SymbolIndex. Resolves MIB::name to
                    numeric, passes typed results through (get_items /
                    walk_items), and formats values as strings for detection
                    rules (get / walk), the way LibreNMS's test backend does.

    from lapsemon.recorded import RecordedTransport
    from lapsemon.snmp import Probe
    probe = Probe(RecordedTransport.from_file("tests/snmpsim/ios_c3560.snmprec"), symbols=idx)
    probe.walk_items("IF-MIB::ifDescr")              # [Varbind('1.3.6.1.2.1.2.2.1.2.1', 'OCTET STRING', b'Fa0/1'), ...]
    probe.walk_items("BRIDGE-MIB::dot1dTpFdbPort", context="10")
    probe.get("SNMPv2-MIB::sysObjectID.0")          # 'CISCO-PRODUCTS-MIB::...' or '.1.3.6...' with -On

Value types in a Varbind:

    INTEGER, Counter32, Gauge32, TimeTicks, Counter64   int
    OCTET STRING, Opaque                                 bytes
    OBJECT IDENTIFIER                                    str, numeric, no leading dot
    IpAddress                                            str, dotted quad
    NULL, noSuchObject, noSuchInstance, endOfMibView     None

A transport that cannot parse a value keeps it as str rather than failing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Protocol, Sequence

__all__ = [
    "Varbind", "SnmpTransport", "Probe", "oid_key", "format_value", "infer_encoding", "is_numeric_oid",
    "INTEGER", "OCTET_STRING", "NULL", "OBJECT_IDENTIFIER", "IP_ADDRESS", "COUNTER32",
    "GAUGE32", "TIMETICKS", "OPAQUE", "COUNTER64", "NO_SUCH_OBJECT", "NO_SUCH_INSTANCE",
    "END_OF_MIB_VIEW", "EXCEPTIONS",
]

INTEGER = "INTEGER"
OCTET_STRING = "OCTET STRING"
NULL = "NULL"
OBJECT_IDENTIFIER = "OBJECT IDENTIFIER"
IP_ADDRESS = "IpAddress"
COUNTER32 = "Counter32"
GAUGE32 = "Gauge32"
TIMETICKS = "TimeTicks"
OPAQUE = "Opaque"
COUNTER64 = "Counter64"
NO_SUCH_OBJECT = "noSuchObject"
NO_SUCH_INSTANCE = "noSuchInstance"
END_OF_MIB_VIEW = "endOfMibView"

EXCEPTIONS = frozenset({NO_SUCH_OBJECT, NO_SUCH_INSTANCE, END_OF_MIB_VIEW})
INTEGER_TYPES = frozenset({INTEGER, COUNTER32, GAUGE32, TIMETICKS, COUNTER64})

_NUMERIC_RE = re.compile(r"\.?\d+(\.\d+)*")

# Hex strings LibreNMS's test backend shows as MAC addresses. It has no MIB
# knowledge, so these stand in for the PhysAddress / MacAddress display hints.
_MAC_OIDS = ("1.3.6.1.2.1.2.2.1.6",                  # IF-MIB::ifPhysAddress
             "1.3.6.1.2.1.17.1.1.0",                 # BRIDGE-MIB::dot1dBaseBridgeAddress.0
             "1.3.6.1.4.1.890.1.5.13.13.8.1.1.20")   # IES5206-MIB::slotModuleMacAddress


@dataclass(frozen=True)
class Varbind:
    oid: str            # numeric, no leading dot
    type: str           # one of the type names above
    value: Any          # int, bytes, str or None; see the module docstring

    @property
    def exists(self) -> bool:
        return self.type not in EXCEPTIONS

    def index(self, base: str) -> str:
        """Instance suffix below base ('1.3.6.1.2.1.2.2.1.2' -> '10'), '' if none."""
        base = base.lstrip(".")
        return self.oid[len(base) + 1:] if self.oid.startswith(base + ".") else ""


class SnmpTransport(Protocol):
    """What a probe needs from a packet sender. OIDs are numeric, without a leading dot."""

    def get_items(self, oids: Sequence[str], context: Optional[str] = None) -> list:
        """One Varbind per requested OID, in order; absent OIDs come back as noSuchInstance."""
        ...

    def walk_items(self, oid: str, context: Optional[str] = None) -> list:
        """The OID and everything under it, in OID order. Exceptions are not returned."""
        ...


def oid_key(oid: str) -> tuple:
    """Sort key: numeric OID order, as an agent walks."""
    return tuple(int(p) for p in oid.split(".") if p.isdigit())


def is_numeric_oid(oid: str) -> bool:
    return bool(_NUMERIC_RE.fullmatch(str(oid).strip()))


def numeric_output(options: Optional[str]) -> bool:
    """True when net-snmp output options ask for numeric OIDs (-On, -OnQ, ...)."""
    if not options:
        return False
    for tok in str(options).split():
        if tok.startswith("-O") and "n" in tok[2:]:
            return True
    return False


_GB_PAIR = re.compile(rb"[\xA1-\xF7][\xA1-\xFE]|[\x81-\xA0][\x40-\x7E\x80-\xFE]", re.S)


def infer_encoding(raw: bytes) -> str:
    """Bytes -> str the way LibreNMS's StringHelpers::inferEncoding treats net-snmp output.

    Valid UTF-8 is used as is. Otherwise 0xDA (a line separator some agents
    use) becomes a newline, then GB18030/GBK/GB2312 is tried when the bytes
    show two or more GB pairs, then Windows-1252, then CP850. Upstream's first
    attempt converts from app.charset, which is UTF-8 by default and so fails
    on these bytes; it is not repeated here.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    raw = raw.replace(b"\xda", b"\n")
    encodings = ["cp1252", "cp850"]
    if len(_GB_PAIR.findall(raw)) >= 2:
        encodings[:0] = ["gb18030", "gbk", "gb2312"]
    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _printable(raw: bytes) -> bool:
    """Would snmpsim have recorded these bytes as a plain string (type 4, not 4x)?"""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return all(c.isprintable() or c in "\t\r\n" for c in text)


def _mac(raw: bytes) -> str:
    h = raw.hex().rjust(12, "0")[-12:]
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def format_value(vb: Varbind, options: Optional[str] = None, name_for=None) -> Optional[str]:
    """A Varbind as the string LibreNMS's test backend returns for it.

    OID values are '.'-prefixed numeric with -On or when name_for (numeric ->
    MIB::name, or None) is not given or finds nothing. That backend honours no
    other output option, so neither does this. Returns None for exceptions.
    """
    if not vb.exists:
        return None
    v = vb.value
    if vb.type == OBJECT_IDENTIFIER and isinstance(v, str):
        if not numeric_output(options) and name_for is not None:
            name = name_for(v)
            if name:
                return name
        return "." + v
    if isinstance(v, bytes):
        text = infer_encoding(v)
        # snmpsim records printable values as plain strings and the backend passes
        # those through; only binary values at the MAC OIDs are shown as MACs.
        if vb.type == OCTET_STRING and vb.oid.startswith(_MAC_OIDS) and not _printable(v):
            return _mac(v)
        return text
    if v is None:
        return ""
    return str(v)


class Probe:
    """Name resolution and formatting over a transport.

    Implements lapsemon.defs.SnmpProbe (get / walk return strings) for detection
    rules, and passes typed results through get_items / walk_items. MIB::name
    references resolve through symbols (a SymbolIndex) on the search path the
    caller's mib_dir gives; names that cannot resolve are collected in
    .unresolved and answer as absent.
    """

    def __init__(self, transport: SnmpTransport, symbols=None, name: str = "", groups=None):
        self.transport = transport
        self.symbols = symbols
        self.name = name or getattr(transport, "name", "")
        self.unresolved: list = []
        # MIB search path for name resolution (SymbolIndex.groups_for_os); None = standard only.
        # Discovery sets it once the OS is known, as LibreNMS adds the OS's mib_dir to -M.
        self.groups = list(groups) if groups else None

    # ---- resolution ----

    def _groups(self, mib_dir: Optional[str]) -> list:
        if self.symbols is None:
            return []
        extra = [d.strip() for d in str(mib_dir or "").split(",") if d.strip()]
        base = self.symbols.groups_for("", extra=extra)
        if self.groups:
            base = list(self.groups) + [g for g in base if g not in self.groups]
        return base

    def numeric(self, oid: str, mib_dir: Optional[str] = None) -> Optional[str]:
        """OID as written (numeric or MIB::name[.suffix]) -> numeric without leading dot."""
        oid = str(oid).strip()
        if is_numeric_oid(oid):
            return oid.lstrip(".")
        if self.symbols is not None and "::" in oid:
            num = self.symbols.numeric(oid, self._groups(mib_dir))
            if num:
                return num
        self.unresolved.append(oid)
        return None

    def format(self, vb: Varbind, mib_dir: Optional[str] = None,
               options: Optional[str] = None) -> Optional[str]:
        name_for = None
        if self.symbols is not None:
            groups = self._groups(mib_dir)
            name_for = lambda num: self.symbols.name_for(num, groups)  # noqa: E731
        return format_value(vb, options, name_for)

    # ---- typed ----

    def get_items(self, oids: "str | Sequence[str]", mib_dir: Optional[str] = None,
                  context: Optional[str] = None) -> list:
        """Varbinds for each OID, in order. Unresolvable names come back as noSuchObject."""
        if isinstance(oids, str):
            oids = [oids]
        nums = [self.numeric(o, mib_dir) for o in oids]
        asked = [n for n in nums if n is not None]
        got = iter(self.transport.get_items(asked, context=context) if asked else [])
        return [next(got) if n is not None else Varbind(str(o), NO_SUCH_OBJECT, None)
                for o, n in zip(oids, nums)]

    def walk_items(self, oid: str, mib_dir: Optional[str] = None,
                   context: Optional[str] = None) -> list:
        num = self.numeric(oid, mib_dir)
        if num is None:
            return []
        return self.transport.walk_items(num, context=context)

    # ---- formatted (lapsemon.defs.SnmpProbe) ----

    def get(self, oid: str, mib_dir: Optional[str] = None, options: Optional[str] = None,
            context: Optional[str] = None) -> Optional[str]:
        """Value as a string, or None when the OID is absent (LibreNMS: response not valid)."""
        vb = self.get_items([oid], mib_dir, context)[0]
        return self.format(vb, mib_dir, options)

    def walk(self, oid: str, mib_dir: Optional[str] = None, options: Optional[str] = None,
             context: Optional[str] = None) -> Iterable[str]:
        """Values of the OID and everything under it, in OID order."""
        return [self.format(vb, mib_dir, options) for vb in self.walk_items(oid, mib_dir, context)]

    # ---- detection inputs ----

    def sys_descr(self) -> str:
        return self.get("1.3.6.1.2.1.1.1.0") or ""

    def sys_object_id(self) -> str:
        return self.get("1.3.6.1.2.1.1.2.0", options="-On") or ""
