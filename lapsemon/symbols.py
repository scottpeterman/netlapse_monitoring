#!/usr/bin/env python3
"""
lapsemon.symbols - resolve MIB::name references to numeric OIDs.

Reads the symbols.db that lnmsc (librenms-mibs-python) writes next to its
compiled MIBs. No pysnmp at runtime: the index already holds each object's
OID, kind, syntax, base type, enum values, units and row index.

The search path follows LibreNMS Mib::directories(): the MIB root, then
root/<os group>, root/<os>, root/<os mib_dir>, then any extra mib_dir a
query names. Each LibreNMS directory maps to one lnmsc group (the root is
'standard'; a nested dir such as 'cambium/600' maps to 'cambium'). Modules
pysnmp ships itself (SNMPv2-MIB, ...) are always on the path.

    from lapsemon.symbols import SymbolIndex
    idx = SymbolIndex("compiled_mibs/symbols.db")
    groups = idx.groups_for("junos", os_group=None, mib_dir="junos")
    sym = idx.resolve("JUNIPER-MIB::jnxOperatingTemp", groups)
    sym.oid       # '1.3.6.1.4.1.2636.3.1.13.1.7'
    idx.explain("FOO-MIB::bar", groups)   # why a reference does not resolve
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

__all__ = ["SymbolIndex", "Symbol", "Explanation", "split_ref", "encode_index"]

STANDARD_GROUP = "standard"
PYSNMP_GROUP = "pysnmp"
_REF_RE = re.compile(r"^([A-Za-z][\w-]*)::([A-Za-z][\w-]*)(.*)$")


def split_ref(ref: str) -> tuple:
    """'IF-MIB::ifDescr.3' -> ('IF-MIB', 'ifDescr', '.3'). Raises ValueError."""
    m = _REF_RE.match(ref.strip())
    if not m:
        raise ValueError(f"not a MIB::name reference: {ref!r}")
    return m.group(1), m.group(2), m.group(3)


_INDEX_PART_RE = re.compile(r'\.(?:"([^"]*)"|\'([^\']*)\'|(\d+))')


def encode_index(suffix: str) -> str:
    """Instance suffix to numeric: '.3' stays, '."distro"' -> '.6.100.105.115.116.114.111'.

    Double quotes are length-prefixed strings, single quotes implied (no length),
    as in net-snmp. Raises ValueError on anything else.
    """
    if not suffix:
        return ""
    out, pos = [], 0
    for m in _INDEX_PART_RE.finditer(suffix):
        if m.start() != pos:
            raise ValueError(f"unsupported index syntax: {suffix!r}")
        pos = m.end()
        if m.group(1) is not None:
            data = m.group(1).encode("utf-8")
            out.append(str(len(data)))
            out.extend(str(b) for b in data)
        elif m.group(2) is not None:
            out.extend(str(b) for b in m.group(2).encode("utf-8"))
        else:
            out.append(m.group(3))
    if pos != len(suffix):
        raise ValueError(f"unsupported index syntax: {suffix!r}")
    return "." + ".".join(out) if out else ""


@dataclass(frozen=True)
class Symbol:
    module: str
    name: str
    oid: str                    # numeric, no leading dot
    kind: str                   # scalar | table | row | column | identifier | notification | ...
    syntax: Optional[str]       # textual convention or base type name
    base_type: Optional[str]    # ASN.1 base: Integer32, OctetString, Counter64, ...
    access: Optional[str]
    units: Optional[str]
    enums: Optional[dict]       # label -> value
    row_index: Optional[list]   # rows: [[implied, module, column], ...]
    group: str                  # lnmsc group the module copy came from
    alias_of: Optional[str] = None   # the name as written in the reference, if it was renamed
    display_hint: Optional[str] = None   # TEXTUAL-CONVENTION DISPLAY-HINT; lnmsc 3.5.0+ indexes

    def numeric(self, suffix: str = "") -> str:
        """OID with an instance suffix ('.0', '.3', ...) appended."""
        return self.oid + suffix


@dataclass(frozen=True)
class Explanation:
    status: str     # ok | alias | outside_path | no_symbol | no_module | bad_ref
    detail: str
    symbol: Optional[Symbol] = None
    found_in: tuple = ()    # groups that do have the module, when it is off the path


class SymbolIndex:
    def __init__(self, path: "str | Path"):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"symbol index not found: {self.path}")
        self._con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self.groups = {r[0] for r in self._con.execute("SELECT DISTINCT grp FROM group_modules")}
        self.meta = dict(self._con.execute("SELECT key, value FROM meta").fetchall())
        # Indexes from lnmsc before 3.5.0 have no display_hint column; Symbol.display_hint is None.
        self.has_display_hints = any(
            r[1] == "display_hint" for r in self._con.execute("PRAGMA table_info(symbols)"))
        self._module_ids: dict = {}
        self._cache: dict = {}

    def close(self) -> None:
        self._con.close()

    # ---- search path ----

    def group_for_dir(self, mib_dir: Optional[str]) -> Optional[str]:
        """LibreNMS mib dir ('', 'junos', 'cambium/600', 'mibs/cisco') -> lnmsc group."""
        if mib_dir is None:
            return None
        d = str(mib_dir).strip().strip("/")
        if d.startswith("mibs/"):
            d = d[5:]
        if d in ("", "mibs"):
            return STANDARD_GROUP
        first = d.split("/", 1)[0]
        return first if first in self.groups else None

    def groups_for(self, os_name: str = "", os_group: Optional[str] = None,
                   mib_dir: Optional[str] = None, extra: Iterable[str] = ()) -> list:
        """Groups to search for an OS, in LibreNMS Mib::directories() order."""
        dirs = [""]
        if os_name:
            if os_group:
                dirs.append(os_group)
            dirs.append(os_name)
            for d in str(mib_dir or "").split(","):
                if d.strip():
                    dirs.append(d.strip())
        dirs.extend(extra or ())
        out = []
        for d in dirs:
            g = self.group_for_dir(d)
            if g and g not in out:
                out.append(g)
            if g == STANDARD_GROUP and PYSNMP_GROUP not in out:
                out.append(PYSNMP_GROUP)
        return out

    def groups_for_os(self, osdef, extra: Iterable[str] = ()) -> list:
        """Same, from a lapsemon.defs.OsDef."""
        return self.groups_for(osdef.name, osdef.group, osdef.mib_dir, extra)

    # ---- lookup ----

    def _module_id(self, group: str, module: str) -> Optional[int]:
        key = (group, module)
        if key not in self._module_ids:
            row = self._con.execute(
                "SELECT module_id FROM group_modules WHERE grp=? AND module=?", key).fetchone()
            self._module_ids[key] = row[0] if row else None
        return self._module_ids[key]

    def _symbol(self, module_id: int, module: str, name: str, group: str) -> Optional[Symbol]:
        row = self._con.execute(
            "SELECT * FROM symbols WHERE module_id=? AND name=?", (module_id, name)).fetchone()
        alias_of = None
        if row is None:
            ali = self._con.execute(
                "SELECT name FROM aliases WHERE module_id=? AND original=?",
                (module_id, name)).fetchone()
            if ali is None:
                return None
            alias_of = name
            row = self._con.execute(
                "SELECT * FROM symbols WHERE module_id=? AND name=?",
                (module_id, ali[0])).fetchone()
            if row is None:
                return None
        return Symbol(
            module=module, name=row["name"], oid=row["oid"], kind=row["kind"],
            syntax=row["syntax"], base_type=row["base_type"], access=row["access"],
            units=row["units"], enums=json.loads(row["enums"]) if row["enums"] else None,
            row_index=json.loads(row["row_index"]) if row["row_index"] else None,
            group=group, alias_of=alias_of,
            display_hint=row["display_hint"] if "display_hint" in row.keys() else None)

    def resolve(self, ref: str, groups: Iterable[str]) -> Optional[Symbol]:
        """First match along the search path, as net-snmp's -M would find it."""
        try:
            module, name, _ = split_ref(ref)
        except ValueError:
            return None
        groups = tuple(groups)
        key = (module, name, groups)
        if key in self._cache:
            return self._cache[key]
        found = None
        for g in groups:
            mid = self._module_id(g, module)
            if mid is not None:
                found = self._symbol(mid, module, name, g)
                break   # net-snmp loads the first copy of a module; it does not keep looking
        self._cache[key] = found
        return found

    def numeric(self, ref: str, groups: Iterable[str]) -> Optional[str]:
        """'IF-MIB::ifDescr.3' -> '1.3.6.1.2.1.2.2.1.2.3', or None.

        String index parts are encoded as net-snmp does: "abc" length-prefixed
        (.3.97.98.99), 'abc' implied (.97.98.99).
        """
        try:
            _, _, suffix = split_ref(ref)
            suffix = encode_index(suffix)
        except ValueError:
            return None
        sym = self.resolve(ref, groups)
        return sym.numeric(suffix) if sym else None

    def name_for(self, oid: str, groups: Iterable[str]) -> Optional[str]:
        """Numeric OID -> 'MODULE::name.suffix' (longest known prefix), as net-snmp prints it.

        Only modules on the search path are considered. None if nothing matches.
        """
        parts = oid.strip().lstrip(".").split(".")
        groups = tuple(groups)
        if not groups or not all(p.isdigit() for p in parts):
            return None
        marks = ",".join("?" * len(groups))
        for n in range(len(parts), 0, -1):
            prefix = ".".join(parts[:n])
            row = self._con.execute(
                f"SELECT m.name, s.name FROM symbols s "
                f"JOIN group_modules g ON g.module_id = s.module_id "
                f"JOIN modules m ON m.id = s.module_id "
                f"WHERE s.oid = ? AND g.grp IN ({marks}) "
                f"ORDER BY CASE s.kind WHEN 'module' THEN 1 ELSE 0 END LIMIT 1",
                (prefix, *groups)).fetchone()
            if row:
                suffix = ".".join(parts[n:])
                return f"{row[0]}::{row[1]}" + (f".{suffix}" if suffix else "")
        return None

    def lookup(self, oid: str, groups: Iterable[str], prefer: Iterable[str] = ()) -> tuple:
        """Numeric OID -> (Symbol of the longest known prefix, instance suffix), or (None, oid).

        The same search as name_for, returning the object's metadata (syntax,
        enums, units, display hint) for value formatting. Results are cached per
        prefix and search path, since a walk asks for many instances of the same column.
        prefer names modules to try first when several define the OID (net-snmp prints
        the module it loaded, and LibreNMS loads the one the query names).
        """
        parts = oid.strip().lstrip(".").split(".")
        groups = tuple(groups)
        if not groups or not all(p.isdigit() for p in parts):
            return None, oid
        prefer = tuple(prefer)
        cache = self._cache.setdefault(("lookup", groups, prefer), {})
        marks = ",".join("?" * len(groups))
        pmarks = ",".join("?" * len(prefer)) or "NULL"
        for n in range(len(parts), 0, -1):
            prefix = ".".join(parts[:n])
            if prefix not in cache:
                row = self._con.execute(
                    f"SELECT m.name AS module, s.*, g.grp AS grp FROM symbols s "
                    f"JOIN group_modules g ON g.module_id = s.module_id "
                    f"JOIN modules m ON m.id = s.module_id "
                    f"WHERE s.oid = ? AND g.grp IN ({marks}) "
                    f"ORDER BY CASE WHEN m.name IN ({pmarks}) THEN 0 ELSE 1 END, "
                    f"CASE s.kind WHEN 'module' THEN 1 ELSE 0 END LIMIT 1",
                    (prefix, *groups, *prefer)).fetchone()
                cache[prefix] = None if row is None else Symbol(
                    module=row["module"], name=row["name"], oid=row["oid"], kind=row["kind"],
                    syntax=row["syntax"], base_type=row["base_type"], access=row["access"],
                    units=row["units"], enums=json.loads(row["enums"]) if row["enums"] else None,
                    row_index=json.loads(row["row_index"]) if row["row_index"] else None,
                    group=row["grp"],
                    display_hint=row["display_hint"] if "display_hint" in row.keys() else None)
            sym = cache[prefix]
            if sym is not None:
                return sym, ".".join(parts[n:])
        return None, oid.strip().lstrip(".")

    def explain(self, ref: str, groups: Iterable[str]) -> Explanation:
        try:
            module, name, _ = split_ref(ref)
        except ValueError as exc:
            return Explanation("bad_ref", str(exc))
        groups = tuple(groups)
        sym = self.resolve(ref, groups)
        if sym is not None:
            if sym.alias_of:
                return Explanation("alias", f"{module}::{name} is {module}::{sym.name} "
                                            "after lnmsc fixups", sym)
            return Explanation("ok", f"{sym.oid} ({sym.group})", sym)
        on_path = [g for g in groups if self._module_id(g, module) is not None]
        if on_path:
            return Explanation("no_symbol", f"{module} (from {on_path[0]}) does not define "
                                            f"{name}", found_in=tuple(on_path))
        elsewhere = tuple(r[0] for r in self._con.execute(
            "SELECT grp FROM group_modules WHERE module=? ORDER BY grp", (module,)))
        if elsewhere:
            alt = None
            for g in elsewhere:
                mid = self._module_id(g, module)
                alt = self._symbol(mid, module, name, g)
                if alt:
                    break
            what = f"defines {name}" if alt else f"does not define {name}"
            return Explanation("outside_path", f"{module} is only in {', '.join(elsewhere[:4])}"
                               + (" ..." if len(elsewhere) > 4 else "")
                               + f" ({what}), not on this OS's MIB path",
                               alt, found_in=elsewhere)
        return Explanation("no_module", f"{module} is not in the symbol index")
