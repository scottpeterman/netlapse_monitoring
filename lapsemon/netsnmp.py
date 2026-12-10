#!/usr/bin/env python3
"""
lapsemon.netsnmp - the values LibreNMS stores, computed from typed SNMP results.

LibreNMS reads SNMP through net-snmp's command-line tools and parses their text
output (LibreNMS/Data/Source/Snmp/RawSnmpResponse.php). Its stored values, and
the expected data in tests/data, are therefore net-snmp's printed form after
that parse. This module reproduces both steps in Python, from a Varbind and the
MIB metadata in symbols.db, without net-snmp:

    print side   ported from net-snmp snmplib/mib.c (sprint_realloc_* and
                 uptimeString), for the output options LibreNMS uses
    parse side   ported from RawSnmpResponse::values() and
                 SnmpResponse::valuesByIndex()

    opts = Options.parse(["-OteQUsab", "-Pu", "-Ih"])
    rows = walk_by_index(probe, "ENTITY-MIB::entPhysicalDescr", opts, groups)
    rows["1"]["entPhysicalDescr"]        # 'Chassis'

Honoured options: -O Q q e t U b a x s S n f T and -Ih. Index suffixes are
printed numerically: -Ob is in every flag set LibreNMS's YAML discovery uses
except two definitions, and without it net-snmp would decode the index from the
MIB's INDEX clause (not done here).

net-snmp prints in the C locale, so bytes >= 0x80 are not printable: in an
ASCII string (-Oa) they become '.', and a guessed string format turns hex.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

from .snmp import (COUNTER32, COUNTER64, GAUGE32, INTEGER, IP_ADDRESS, NULL, OBJECT_IDENTIFIER,
                   OCTET_STRING, OPAQUE, TIMETICKS, Varbind, infer_encoding, is_numeric_oid)

__all__ = ["Options", "render_value", "render_key", "parse_value", "walk", "walk_by_index",
           "get_values", "stripslashes", "php_trim"]

# MIB base type -> the wire type its printer expects. A mismatch prints by wire
# type without enums, hints or units ("Wrong Type", which LibreNMS strips).
_EXPECTED = {
    "Integer32": INTEGER, "Integer": INTEGER, "OctetString": OCTET_STRING,
    "Bits": OCTET_STRING, "ObjectIdentifier": OBJECT_IDENTIFIER, "IpAddress": IP_ADDRESS,
    "Counter32": COUNTER32, "Gauge32": GAUGE32, "Unsigned32": GAUGE32,
    "TimeTicks": TIMETICKS, "Counter64": COUNTER64, "Opaque": OPAQUE,
}

_BAD_VALUE_RE = re.compile(rb"(No Such Instance|No Such Object|at this OID|this MIB View|End of MIB| = NULL$)")
_HEX_LINE = 16      # NETSNMP_DS_LIB_HEX_OUTPUT_LENGTH default


@dataclass
class Options:
    quick: bool = False             # -OQ / -Oq
    numeric_enums: bool = False     # -Oe
    numeric_timeticks: bool = False  # -Ot
    units: bool = True              # cleared by -OU
    numeric_index: bool = False     # -Ob
    string_format: str = "guess"    # -Oa ascii, -Ox hex
    oid_format: str = "module"      # -Os suffix, -OS module, -On numeric, -Of full
    hex_text: bool = False          # -OT
    hints: bool = True              # cleared by -Ih

    @classmethod
    def parse(cls, flags: "str | Iterable[str] | None") -> "Options":
        o = cls()
        if flags is None:
            return o
        if isinstance(flags, str):
            flags = flags.split()
        for tok in flags:
            tok = str(tok)
            if tok.startswith("-O"):
                for ch in tok[2:]:
                    if ch in "Qq":
                        o.quick = True
                    elif ch == "e":
                        o.numeric_enums = True
                    elif ch == "t":
                        o.numeric_timeticks = True
                    elif ch == "U":
                        o.units = False
                    elif ch == "b":
                        o.numeric_index = True
                    elif ch == "a":
                        o.string_format = "ascii"
                    elif ch == "x":
                        o.string_format = "hex"
                    elif ch == "s":
                        o.oid_format = "suffix"
                    elif ch == "S":
                        o.oid_format = "module"
                    elif ch == "n":
                        o.oid_format = "numeric"
                    elif ch == "f":
                        o.oid_format = "full"
                    elif ch == "T":
                        o.hex_text = True
            elif tok.startswith("-I") and "h" in tok[2:]:
                o.hints = False
        return o

    @classmethod
    def quick_print(cls) -> "Options":
        """SnmpQueryOptions::quickPrint(), LibreNMS's default: -OQXUte."""
        return cls(quick=True, numeric_enums=True, numeric_timeticks=True, units=False)


# ---------------------------------------------------------------------------
# print side (net-snmp mib.c). Strings here are bytes, as net-snmp's are.
# ---------------------------------------------------------------------------

def _isprint(b: int) -> bool:
    return 0x20 <= b < 0x7F


def _isspace(b: int) -> bool:
    return b in (0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20)


def _hexstring(data: bytes) -> bytes:
    """sprint_realloc_hexstring: 'AA BB ' per byte, a newline every 16 bytes."""
    lines = [data[i:i + _HEX_LINE] for i in range(0, len(data), _HEX_LINE)] or [b""]
    return b"\n".join(b"".join(b"%02X " % c for c in line) for line in lines)


def _asciistring(data: bytes) -> bytes:
    """sprint_realloc_asciistring: escape \\ and ", '.' for anything unprintable."""
    out = bytearray()
    for c in data:
        if _isprint(c) or _isspace(c):
            if c in (0x5C, 0x22):
                out.append(0x5C)
            out.append(c)
        else:
            out.append(0x2E)
    return bytes(out)


def _hinted_octets(data: bytes, hint: str) -> bytes:
    """The DISPLAY-HINT branch of sprint_realloc_octet_string (RFC 2579 3.1)."""
    out = bytearray()
    cp, ecp, h = 0, len(data), 0
    width, code, separ, term = 1, "d", "", ""
    while cp < ecp:
        repeat = 1
        if h < len(hint):
            if hint[h] == "*":
                repeat = data[cp]
                cp += 1
                h += 1
            width = 0
            has_width = h < len(hint) and hint[h].isdigit()
            while h < len(hint) and hint[h].isdigit():
                width = width * 10 + int(hint[h])
                h += 1
            code = hint[h] if h < len(hint) else ""
            h += 1
            separ = term = ""
            for slot in ("separ", "term"):
                ch = hint[h] if h < len(hint) else ""
                if ch and ch != "*" and not ch.isdigit() and (width != 0 or ch not in "xdo"):
                    if slot == "separ":
                        separ = ch
                    else:
                        term = ch
                    h += 1
                else:
                    break
            if not has_width:
                width = 1
        if width == 0:
            last = h >= len(hint)
            while repeat > 0 and separ:
                repeat -= 1
                if last and repeat == 0:
                    break
                out += separ.encode()
            if term and not last:
                out += term.encode()
            if last:
                break
            continue
        while repeat and cp < ecp:
            value = 0
            if code not in ("a", "t"):
                for _ in range(width):
                    if cp >= ecp:
                        break
                    value = value * 256 + data[cp]
                    cp += 1
            if code == "x":
                if value < 16 and width == 1 and not separ and h >= len(hint):
                    out += b"0%x" % value
                else:
                    out += b"%x" % value
            elif code == "d":
                out += b"%d" % value
            elif code == "o":
                out += b"%o" % value
            elif code in ("a", "t"):
                cnt = min(width, ecp - cp)
                chunk = data[cp:cp + cnt]
                out += chunk if b"\0" not in chunk else _asciistring(chunk)
                cp += cnt
            else:   # bad hint: net-snmp prints the plain string instead
                return b"(Bad hint ignored: " + hint.encode() + b") " + _octets_plain(data, "guess", True)
            if cp < ecp and separ:
                out += separ.encode()
            repeat -= 1
        if term and cp < ecp:
            out += term.encode()
    return bytes(out)


def _octets_plain(data: bytes, string_format: str, quick: bool) -> bytes:
    if string_format == "guess":
        hexed = any((not _isprint(c) or c >= 0x80) and not _isspace(c) for c in data)
    else:
        hexed = string_format == "hex"
    if not data:
        return b'""'
    if hexed:
        body = _hexstring(data)
        return b'"' + body + b'"' if quick else b"Hex-STRING: " + body
    return (b"" if quick else b"STRING: ") + b'"' + _asciistring(data) + b'"'


def _hinted_integer(val: int, hint: str, unsigned: bool) -> Optional[bytes]:
    """sprint_realloc_hinted_integer: d, d-N (decimal point), x, o, b."""
    if not hint:
        return None
    negative = False
    shift = 0
    kind = hint[0]
    if kind == "d":
        if len(hint) > 1 and hint[1] == "-":
            m = re.match(r"-?\d+", hint[2:])
            shift = max(int(m.group(0)), 0) if m else 0
        if val < 0 and not unsigned:
            negative = True
            tmp = str(-val)
        else:
            tmp = str(val)
    elif kind == "x":
        tmp = "%x" % (val & 0xFFFFFFFFFFFFFFFF if val < 0 else val)
    elif kind == "o":
        tmp = "%o" % (val & 0xFFFFFFFFFFFFFFFF if val < 0 else val)
    elif kind == "b":
        tmp = format(val & 0xFFFFFFFF, "032b")
    else:
        return None
    if shift:
        if shift <= len(tmp):
            tmp = tmp[:len(tmp) - shift] + "." + tmp[len(tmp) - shift:]
        else:
            tmp = "." + tmp.rjust(shift, "0")
    return (("-" if negative else "") + tmp).encode()


def _uptime(ticks: int, quick: bool) -> bytes:
    cs = ticks % 100
    t = ticks // 100
    days, t = divmod(t, 86400)
    hours, t = divmod(t, 3600)
    minutes, seconds = divmod(t, 60)
    if quick:
        return b"%d:%d:%02d:%02d.%02d" % (days, hours, minutes, seconds, cs)
    if days == 0:
        return b"%d:%02d:%02d.%02d" % (hours, minutes, seconds, cs)
    return b"%d day%s, %d:%02d:%02d.%02d" % (days, b"" if days == 1 else b"s", hours, minutes, seconds, cs)


def _units(units: Optional[str], opts: Options) -> bytes:
    return (b" " + units.encode()) if units and opts.units else b""


def render_value(vb: Varbind, opts: Options, sym=None, name_for=None) -> Optional[bytes]:
    """The value text net-snmp prints for vb (after LibreNMS removes 'Wrong Type').

    sym is the MIB object (lapsemon.symbols.Symbol) or None; name_for maps a
    numeric OID value to its printed name. Returns None for exceptions.
    """
    if not vb.exists:
        return None
    expected = _EXPECTED.get(sym.base_type) if sym is not None and sym.kind in ("scalar", "column") else None
    mib = sym if expected == vb.type else None      # otherwise: by wire type, no enums/hints/units
    enums = (mib.enums or None) if mib else None
    hint = (mib.display_hint or None) if mib and opts.hints else None
    units = mib.units if mib else None
    v, t, q = vb.value, vb.type, opts.quick

    if t == INTEGER or t in (GAUGE32, COUNTER32, COUNTER64):
        if not isinstance(v, int):
            return str(v).encode()
        label = None
        if t == INTEGER and enums and not opts.numeric_enums:     # gauge/counter printers have no enums
            label = next((k for k, n in enums.items() if n == v), None)
        if label is not None:
            body = label.encode() if q else b"%s(%d)" % (label.encode(), v)
        else:
            body = _hinted_integer(v, hint, t != INTEGER) if hint and t in (INTEGER, GAUGE32) else None
            if body is None:
                body = str(v & 0xFFFFFFFF if t in (GAUGE32, COUNTER32) else v).encode()
        if not q:
            body = {INTEGER: b"INTEGER: ", GAUGE32: b"Gauge32: ", COUNTER32: b"Counter32: ",
                    COUNTER64: b"Counter64: "}[t] + body
        return body + _units(units, opts)
    if t == TIMETICKS:
        if not isinstance(v, int):
            return str(v).encode()
        if opts.numeric_timeticks:
            return str(v).encode()
        prefix = b"" if q else b"Timeticks: (%d) " % v
        return prefix + _uptime(v, q) + _units(units, opts)
    if t == OCTET_STRING:
        data = v if isinstance(v, bytes) else str(v).encode("utf-8", "surrogateescape")
        if mib is not None and mib.base_type == "Bits":
            body = _hexstring(data)
            if q:
                return b'"' + body + b'"'
            bits = []
            for i, c in enumerate(data):
                for bit in range(8):
                    if c & (0x80 >> bit):
                        n = i * 8 + bit
                        lab = next((k for k, x in (enums or {}).items() if x == n), None)
                        bits.append(b"%d " % n if lab is None or opts.numeric_enums
                                    else lab.encode() + b"(%d) " % n)
            return b"BITS: " + body + b"".join(bits)
        if hint:
            body = _hinted_octets(data, hint)
            return (b"" if q else b"STRING: ") + body + _units(units, opts)
        return _octets_plain(data, opts.string_format, q)
    if t == OBJECT_IDENTIFIER:
        name = None
        if opts.oid_format != "numeric" and name_for is not None:
            name = name_for(str(v))
        body = (name or "." + str(v)).encode()
        if name and opts.oid_format == "suffix" and "::" in name:
            body = name.split("::", 1)[1].encode()
        return (b"" if q else b"OID: ") + body + _units(units, opts)
    if t == IP_ADDRESS:
        return (b"" if q else b"IpAddress: ") + str(v).encode()
    if t == OPAQUE:
        data = v if isinstance(v, bytes) else str(v).encode()
        return (b"" if q else b"OPAQUE: ") + _hexstring(data) + _units(units, opts)
    if t == NULL:
        return b"NULL"
    return str(v).encode()


def render_key(oid: str, opts: Options, sym=None, suffix: str = "") -> str:
    """The OID as net-snmp prints it before ' = '."""
    if opts.oid_format == "numeric" or sym is None:
        return "." + oid.lstrip(".")
    label = sym.name if opts.oid_format == "suffix" else f"{sym.module}::{sym.name}"
    return label + ("." + suffix if suffix else "")


# ---------------------------------------------------------------------------
# parse side (RawSnmpResponse::values)
# ---------------------------------------------------------------------------

def stripslashes(b: bytes) -> bytes:
    """PHP stripslashes: drop each backslash, '\\0' becomes NUL."""
    out = bytearray()
    i = 0
    while i < len(b):
        c = b[i]
        if c == 0x5C:
            i += 1
            if i < len(b):
                out.append(0 if b[i] == 0x30 else b[i])
        else:
            out.append(c)
        i += 1
    return bytes(out)


def php_trim(b: bytes, chars: bytes = b" \t\n\r\0\x0b") -> bytes:
    return b.strip(chars)


def parse_value(text: bytes) -> bytes:
    if text.startswith(b'"') and text.endswith(b'"'):
        return php_trim(stripslashes(text), b'" \n\r')
    return php_trim(text)


def _decode(values: dict) -> dict:
    """inferEncoding applies only when the whole response is not valid UTF-8."""
    blob = b"\n".join(values.values())
    try:
        blob.decode("utf-8")
        return {k: v.decode("utf-8") for k, v in values.items()}
    except UnicodeDecodeError:
        return {k: infer_encoding(v) for k, v in values.items()}


# ---------------------------------------------------------------------------
# queries
# ---------------------------------------------------------------------------

# The MIBs LibreNMS always loads (SnmpQueryOptions::$mibs).
BASE_MIBS = ("SNMPv2-TC", "SNMPv2-MIB", "IF-MIB", "IP-MIB", "TCP-MIB", "UDP-MIB", "NET-SNMP-VACM-MIB")


def _lines(vbs: Iterable[Varbind], opts: Options, symbols, groups, prefer=()) -> dict:
    name_for = (lambda num: symbols.name_for(num, groups)) if symbols is not None else None
    prefer = tuple(prefer) + BASE_MIBS
    out = {}
    for vb in vbs:
        sym, suffix = symbols.lookup(vb.oid, groups, prefer) if symbols is not None else (None, vb.oid)
        text = render_value(vb, opts, sym, name_for)
        if text is None:
            continue
        key = render_key(vb.oid, opts, sym, suffix)
        if _BAD_VALUE_RE.search(key.encode() + b" = " + text):
            continue
        out[key] = parse_value(text)
    return out


def walk(probe, oid: str, opts: Options, groups=(), context: Optional[str] = None,
         mib_dir: Optional[str] = None) -> dict:
    """{printed key: stored string} for a walk, as RawSnmpResponse::values() gives it."""
    groups = list(groups) or (probe._groups(mib_dir) if probe.symbols is not None else [])
    vbs = probe.walk_items(oid, mib_dir, context=context)
    prefer = (oid.split("::", 1)[0],) if "::" in oid else ()
    return _decode(_lines(vbs, opts, probe.symbols, groups, prefer))


def get_values(probe, oids: list, opts: Options, groups=(), context: Optional[str] = None) -> dict:
    groups = list(groups) or (probe._groups(None) if probe.symbols is not None else [])
    vbs = probe.get_items(oids, context=context)
    prefer = tuple(dict.fromkeys(o.split("::", 1)[0] for o in oids if "::" in o))
    return _decode(_lines(vbs, opts, probe.symbols, groups, prefer))


def by_index(values: dict, into: Optional[dict] = None) -> dict:
    """SnmpResponse::valuesByIndex: {index: {name: value}}, name = text before the first '.'."""
    into = {} if into is None else into
    for key, value in values.items():
        parts = re.findall(r"[^[\]]+", key) if "[" in key else key.split(".")
        name, index = parts[0], ".".join(parts[1:])
        into.setdefault(index, {})[name] = value
    return into


def walk_by_index(probe, oid: str, opts: Options, groups=(), context=None, into=None) -> dict:
    return by_index(walk(probe, oid, opts, groups, context), into)


def numeric(probe, oid: str, groups=()) -> Optional[str]:
    """Oid::toNumeric: '.1.3.6...' for a name, the OID itself when already numeric."""
    if is_numeric_oid(oid):
        return oid
    if probe.symbols is None:
        return None
    num = probe.symbols.numeric(oid, list(groups))
    return "." + num if num else None
