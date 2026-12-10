#!/usr/bin/env python3
"""
lnmsc - LibreNMS MIB compiler for PySNMP.

Compiles the LibreNMS MIB collection (or any tree laid out the same way:
standard MIBs at the root, one folder per vendor) into PySNMP-loadable
Python modules, in parallel.

Layout produced:
    OUT/<vendor>/<MODULE>.py     the vendor's modules plus every dependency
                                 they need, so one DirMibSource per vendor
                                 is enough to load anything in it
    OUT/<vendor>/_manifest.json  per-module role (own/dep), source file,
                                 status, fixups applied
    OUT/standard/                the root-level (IETF/IEEE) MIBs
    OUT/compilation_report.json  everything, including root-cause chains

Usage:
    lnmsc.py /path/to/librenms/mibs --all -o ./compiled_mibs
    lnmsc.py /path/to/librenms/mibs --vendor cisco,juniper -o ./compiled_mibs
    lnmsc.py /path/to/librenms/mibs/cisco -o ./compiled_mibs
    lnmsc.py /path/to/librenms/mibs --all -o ./compiled_mibs -j 8 --validate
"""

from __future__ import annotations

import argparse
import bisect
import json
import multiprocessing as mp
import os
import re
import sys
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime
from pathlib import Path

try:
    import pysmi
    from pysmi import error as smi_error
    from pysmi.codegen import PySnmpCodeGen
    from pysmi.codegen.symtable import SymtableCodeGen
    from pysmi.parser import SmiStarParser
except ImportError:
    print("ERROR: pysmi is required: pip install 'pysmi>=1.6.2'")
    sys.exit(1)

VERSION = "3.5.0"
STANDARD_GROUP = "standard"
# spawn everywhere: the macOS default, and identical behaviour on Linux.
MP = mp.get_context("spawn")
HERE = Path(__file__).resolve().parent
DEFAULT_OVERRIDES = HERE / "overrides"
OVERRIDE_PREFIX = "override:"

MODULE_RE = re.compile(r"^[ \t]*([A-Za-z][\w-]*)\s+DEFINITIONS\s*::=\s*BEGIN", re.M)
IDENT_RE = re.compile(r"[A-Za-z][\w-]*")


# ---------------------------------------------------------------------------
# Source text helpers
# ---------------------------------------------------------------------------

def read_text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Vendor MIBs with cp1252/latin-1 quotes in DESCRIPTIONs. latin-1
        # never fails and keeps every byte, unlike utf-8 'ignore'.
        return data.decode("latin-1")


_TOKEN_RE = re.compile(r'"[^"]*"|--[^\r\n]*')


def strip_comments(text: str) -> str:
    """Remove comments ('--' to end of line, pysmi's own rule), keep strings.

    pysmi's lark front end strips MACRO..END with a regex *before* lexing, so
    a commented-out macro definition (common in vendor TC files) swallows
    real code up to the next END. Removing comments first avoids that and is
    otherwise invisible: pysmi drops comments anyway. Newlines are kept, so
    line numbers in errors still match the source file.
    """
    return _TOKEN_RE.sub(lambda m: m.group(0) if m.group(0)[0] == '"' else "", text)


def mask_asn1(text: str) -> str:
    """Blank comments and string contents, preserving offsets and newlines."""
    def blank(m):
        s = m.group(0)
        if s[0] == '"':
            return '"' + re.sub(r"[^\n]", " ", s[1:-1]) + '"' if len(s) > 1 else s
        return " " * len(s)
    return _TOKEN_RE.sub(blank, text)


# ---------------------------------------------------------------------------
# Fixups: lenient repairs for common vendor MIB defects
# ---------------------------------------------------------------------------

_SMIV2 = {
    "SNMPv2-SMI": ("MODULE-IDENTITY", "OBJECT-IDENTITY", "OBJECT-TYPE", "NOTIFICATION-TYPE",
                   "Integer32", "Unsigned32", "Counter32", "Counter64", "Gauge32", "TimeTicks",
                   "IpAddress", "Opaque", "enterprises", "mib-2", "experimental", "private",
                   "mgmt", "internet", "snmpModules", "zeroDotZero"),
    "SNMPv2-TC": ("TEXTUAL-CONVENTION", "DisplayString", "PhysAddress", "MacAddress",
                  "TruthValue", "TestAndIncr", "AutonomousType", "InstancePointer",
                  "VariablePointer", "RowPointer", "RowStatus", "TimeStamp", "TimeInterval",
                  "DateAndTime", "StorageType", "TDomain", "TAddress"),
    "SNMPv2-CONF": ("MODULE-COMPLIANCE", "OBJECT-GROUP", "NOTIFICATION-GROUP",
                    "AGENT-CAPABILITIES"),
}
_SMIV1 = {
    "RFC1155-SMI": ("Counter", "Gauge", "IpAddress", "TimeTicks", "Opaque", "NetworkAddress",
                    "enterprises", "internet", "mgmt", "private", "experimental"),
    "RFC-1212": ("OBJECT-TYPE",),
    "RFC-1215": ("TRAP-TYPE",),
    "RFC1213-MIB": ("DisplayString", "PhysAddress", "mib-2"),
}


def _symbol_map(smiv2: bool) -> dict[str, str]:
    primary, secondary = (_SMIV2, _SMIV1) if smiv2 else (_SMIV1, _SMIV2)
    table: dict[str, str] = {}
    for mapping in (secondary, primary):  # primary wins
        for module, syms in mapping.items():
            for s in syms:
                table[s] = module
    return table


_SYM_MAPS = {True: _symbol_map(True), False: _symbol_map(False)}


# Module names vendors import that the tree only has under another name.
MODULE_ALIASES = {
    "RFC-1213": "RFC1213-MIB", "RFC1213": "RFC1213-MIB",
    "RFC1212": "RFC-1212", "RFC1212-MIB": "RFC-1212",
    "RFC1215": "RFC-1215", "RFC1215-MIB": "RFC-1215",
    "RFC1155": "RFC1155-SMI", "RFC1155-MIB": "RFC1155-SMI",
    "RFC1315-MIB": "FRAME-RELAY-DTE-MIB",
}

# Misspelled SMI type names some vendors use (RADLAN, Linksys, Cisco SB).
TYPE_ALIASES = {"Unsigned-32": "Unsigned32", "Counter-32": "Counter32",
                "Integer-32": "Integer32", "Gauge-32": "Gauge32", "Counter-64": "Counter64",
                # net-snmp display hints vendors put in SYNTAX
                "Hex-STRING": "OCTET STRING"}

_DEF_KEYWORDS = (r"OBJECT\s+IDENTIFIER|OBJECT-TYPE|OBJECT-IDENTITY|NOTIFICATION-TYPE|TRAP-TYPE|"
                 r"OBJECT-GROUP|NOTIFICATION-GROUP|MODULE-COMPLIANCE|AGENT-CAPABILITIES|"
                 r"MODULE-IDENTITY")
_DEF_RE = re.compile(rf"(?m)^[ \t]*([A-Za-z][\w-]*)(?:\s+(?:{_DEF_KEYWORDS})\b|[ \t]*::=)")
_NOT_NAMES = {"SYNTAX", "WRITE-SYNTAX", "OBJECT", "MODULE", "VARIATION", "INDEX", "DEFVAL",
              "REFERENCE", "STATUS", "DESCRIPTION", "UNITS", "MAX-ACCESS", "ACCESS",
              "MIN-ACCESS", "CREATION-REQUIRES", "IMPORTS", "EXPORTS", "SEQUENCE", "TYPE",
              "VALUE"}
_ENUM_RE = re.compile(r"\b(?:INTEGER|BITS)\s*\{")
_ENUM_ITEM_RE = re.compile(r"^(\s*)(.*?)(\s*\(\s*-?\d+\s*\)\s*)$", re.S)
_VALID_LABEL = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _blank(s: str) -> str:
    return re.sub(r"[^\n]", " ", s)


def _parse_imports(clause: str) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for syms, mod in re.findall(r"(.*?)\bFROM\s+([A-Za-z][\w-]*)", clause, re.S):
        names = [s for s in IDENT_RE.findall(syms) if s != "FROM"]
        bucket = groups.setdefault(mod, [])
        bucket.extend(n for n in names if n not in bucket)
    return groups


def _fix_duplicates(text: str, masked: str, end_pos: int, applied: list) -> str:
    opens = [i for i, c in enumerate(masked) if c == "{"]
    closes = [i for i, c in enumerate(masked) if c == "}"]
    depth = lambda p: bisect.bisect(opens, p) - bisect.bisect(closes, p)
    # Top level only: SEQUENCE members ("ifSpecific OBJECT IDENTIFIER") are
    # not definitions.
    defs = [(m.start(1), m.group(1), "type" if m.group(0).rstrip().endswith("::=") else "value")
            for m in _DEF_RE.finditer(masked)
            if m.group(1) not in _NOT_NAMES and depth(m.start(1)) == 0]
    seen, spans = set(), []
    for i, (pos, name, kind) in enumerate(defs):
        if (name, kind) in seen:
            line_start = masked.rfind("\n", 0, pos) + 1
            stop = defs[i + 1][0] if i + 1 < len(defs) else end_pos
            stop = masked.rfind("\n", 0, stop) + 1 if i + 1 < len(defs) else stop
            if stop > line_start:
                spans.append((line_start, stop, name, text.count("\n", 0, pos) + 1))
        seen.add((name, kind))
    for start, stop, name, line in reversed(spans):
        text = text[:start] + _blank(text[start:stop]) + text[stop:]
    applied.extend(f"dropped duplicate definition of {n} (line {ln})"
                   for _, _, n, ln in spans)
    return text


_ENUM_TOKEN_RE = re.compile(r'("[^"]*"|[^\s(),{}"]+)\s*\(\s*(-?\d+)\s*\)')


def _clean_label(label: str, num: str) -> str:
    new = re.sub(r"[^A-Za-z0-9-]+", "-", label.strip('"').strip())
    new = re.sub(r"-{2,}", "-", new).strip("-")
    if not new:
        new = f"v{num.lstrip('-')}"
    if not new[0].isalpha():
        new = "v" + new
    return new


def _fix_enum_labels(text: str, masked: str, applied: list) -> str:
    """Rewrite enum blocks with invalid labels or missing commas.

    Handles "0:00"(0), 100(1), speed_10(2), g723High-(3) and
    'a(1)  b(2)' (no comma). Line count of the block is preserved.
    """
    edits = []
    for m in _ENUM_RE.finditer(masked):
        close = masked.find("}", m.end())
        if close < 0:
            continue
        region = text[m.end():close]
        items = _ENUM_TOKEN_RE.findall(region)
        if not items:
            continue
        leftover = _ENUM_TOKEN_RE.sub("", region)
        if re.sub(r"[\s,]", "", leftover):
            continue  # something we do not understand; leave it to pysmi
        bad_labels = [l for l, _ in items
                      if not (_VALID_LABEL.match(l) and "_" not in l
                              and not l.endswith("-") and "--" not in l)]
        commas_ok = region.count(",") >= len(items) - 1
        nums = [n for _, n in items]
        dup_nums = len(set(nums)) != len(nums)
        if not bad_labels and commas_ok and not dup_nums:
            continue
        used, out, seen_nums = set(), [], set()
        for label, num in items:
            if num in seen_nums:
                applied.append(f"dropped enum {label}({num}): value already used")
                continue
            seen_nums.add(num)
            new = label if label not in bad_labels else _clean_label(label, num)
            base, k = new, 2
            while new in used:
                new = f"{base}-{k}"
                k += 1
            used.add(new)
            if new != label:
                applied.append(f"enum label {label} -> {new}")
            out.append(f"{new}({num})")
        if not commas_ok:
            applied.append("added missing comma(s) in enumeration")
        edits.append((m.end(), close, " " + ", ".join(out) + " " + "\n" * region.count("\n")))
    for start, stop, new in reversed(edits):
        text = text[:start] + new + text[stop:]
    return text


def _fix_trailing_commas(text: str, masked: str, applied: list) -> str:
    """'{ a, b, }' -> '{ a, b }' (OBJECTS/INDEX lists, enums)."""
    hits = [m.start() for m in re.finditer(r",(?=\s*\})", masked)]
    for pos in reversed(hits):
        text = text[:pos] + " " + text[pos + 1:]
    if hits:
        applied.append(f"removed {len(hits)} trailing comma(s) before '}}'")
    return text


def _fix_capitalized_values(text: str, masked: str, applied: list,
                            renames_out: dict | None = None) -> str:
    """'RspanVlanid OBJECT-TYPE' -> 'rspanVlanid' and every reference to it.

    Skipped when the lowercased name is already taken or the capitalized name
    is also a type in this module (references would be ambiguous).
    """
    opens = [i for i, c in enumerate(masked) if c == "{"]
    closes = [i for i, c in enumerate(masked) if c == "}"]
    depth = lambda p: bisect.bisect(opens, p) - bisect.bisect(closes, p)
    values, types = set(), set()
    for m in _DEF_RE.finditer(masked):
        name = m.group(1)
        if name in _NOT_NAMES or depth(m.start(1)) != 0:
            continue
        (types if m.group(0).rstrip().endswith("::=") else values).add(name)
    renames = {}
    for name in sorted(values):
        if not name[0].isupper():
            continue
        new = name[0].lower() + name[1:]
        if name in types or new in values or new in types:
            continue
        renames[name] = new
    if not renames:
        return text
    if renames_out is not None:
        renames_out.update(renames)
    pattern = re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, renames)) + r")(?![\w-])")
    out, last = [], 0
    for m in pattern.finditer(masked):
        out.append(text[last:m.start()])
        out.append(renames[m.group(0)])
        last = m.end()
    out.append(text[last:])
    names = list(renames)
    applied.append("lowercased object name(s): " + ", ".join(names[:6])
                   + (f" (+{len(names) - 6} more)" if len(names) > 6 else ""))
    return "".join(out)


def _fix_integer32_enums(text: str, masked: str, applied: list) -> str:
    """'Integer32 { a(1) }' -> 'INTEGER { a(1) }' (SMIv2 allows named numbers on INTEGER only)."""
    hits = [m.start() for m in re.finditer(r"\bInteger32(?=\s*\{)", masked)]
    for pos in reversed(hits):
        text = text[:pos] + "INTEGER" + text[pos + len("Integer32"):]
    if hits:
        applied.append(f"enumerated Integer32 -> INTEGER ({len(hits)}x)")
    return text


def _fix_lowercase_types(text: str, masked: str, applied: list) -> str:
    """'fooEntry ::= SEQUENCE {' / 'SEQUENCE OF fooEntry' -> 'FooEntry' (types start uppercase).

    The object 'fooEntry OBJECT-TYPE' keeps its name: types and values are
    separate namespaces. Skipped if the capitalized type already exists.
    """
    defined = set(re.findall(r"(?m)^[ \t]*([a-z][\w-]*)\s*::=\s*SEQUENCE\s*\{", masked))
    refs = set(re.findall(r"\bSEQUENCE\s+OF\s+([a-z][\w-]*)", masked))
    renames = {}
    for name in sorted(defined | refs):
        new = name[0].upper() + name[1:]
        cap_defined = re.search(rf"(?m)^[ \t]*{re.escape(new)}\s*::=", masked)
        if name in defined and not cap_defined:
            renames[name] = new
        elif name in refs and cap_defined and name not in defined:
            renames[name] = new
    if not renames:
        return text
    alt = "|".join(map(re.escape, renames))
    edits = []
    for m in re.finditer(rf"\b(?:SEQUENCE\s+OF|SYNTAX)\s+({alt})(?![\w-])", masked):
        edits.append((m.start(1), m.end(1)))
    for m in re.finditer(rf"(?m)^[ \t]*({alt})(?=\s*::=\s*SEQUENCE\s*\{{)", masked):
        edits.append((m.start(1), m.end(1)))
    for start, stop in sorted(set(edits), reverse=True):
        text = text[:start] + renames[text[start:stop]] + text[stop:]
    applied.append("capitalized SEQUENCE type name(s): " + ", ".join(list(renames)[:6])
                   + (f" (+{len(renames) - 6} more)" if len(renames) > 6 else ""))
    return text


_UNDERSCORE_ID_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9-]*_[\w-]*\b")


def _fix_underscores(text: str, masked: str, module_names: set, applied: list,
                     renames: dict | None = None) -> str:
    """pysmi rejects '_' in identifiers; use '-' (pysnmp maps it back to '_').

    Applied to every module the same way, so imports between modules stay
    consistent. Module names are left alone so resolution still works.
    """
    hits = sorted({m.group(0) for m in _UNDERSCORE_ID_RE.finditer(masked)} - module_names)
    if not hits:
        return text
    if renames is not None:
        renames.update({h: h.replace("_", "-") for h in hits})
    pattern = re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, hits)) + r")(?![\w-])")
    out, last = [], 0
    for m in pattern.finditer(masked):
        out.append(text[last:m.start()])
        out.append(m.group(0).replace("_", "-"))
        last = m.end()
    out.append(text[last:])
    applied.append("renamed identifiers with '_' to '-': " + ", ".join(hits[:8])
                   + (f" (+{len(hits) - 8} more)" if len(hits) > 8 else ""))
    return "".join(out)


def apply_fixups(text: str, module: str, known_modules=None,
                 redirects: dict | None = None,
                 renames: dict | None = None) -> tuple[str, list[str]]:
    """Lenient source repairs; returns (text, list of what was changed).

    Input should already have comments stripped. Line count is preserved.
      - drop later duplicate definitions (first one wins)
      - rewrite invalid enum labels ("0:00"(0), 100(1), foo-(2))
      - map aliased module names in IMPORTS (RFC-1213 -> RFC1213-MIB, ...)
      - move symbols per `redirects` {(symbol, from_module): to_module}
      - import standard SMI symbols that are used but never imported
    """
    if module in BASE_MIBS:
        return text, []
    applied: list[str] = []
    masked = mask_asn1(text)
    hdr = MODULE_RE.search(masked)
    if not hdr:
        return text, []
    for bad, good in TYPE_ALIASES.items():
        if re.search(rf"(?<![\w-]){re.escape(bad)}(?![\w-])", masked) and \
                not re.search(rf"(?m)^\s*{re.escape(bad)}\s*::=", masked):
            hits = [m.start() for m in re.finditer(
                rf"(?<![\w-]){re.escape(bad)}(?![\w-])", masked)]
            for pos in reversed(hits):
                text = text[:pos] + good + text[pos + len(bad):]
            masked = mask_asn1(text)
            applied.append(f"type {bad} -> {good}")
    hdr = MODULE_RE.search(masked)
    if "_" in masked:
        mod_names = set(known_modules or ()) | {hdr.group(1)}
        mod_names |= set(re.findall(r"\bFROM\s+([A-Za-z][\w-]*)", masked))
        text = _fix_underscores(text, masked, mod_names, applied, renames)
        masked = mask_asn1(text)
        hdr = MODULE_RE.search(masked)
    end_m = list(re.finditer(r"\bEND\b", masked))
    end_pos = end_m[-1].start() if end_m else len(masked)

    imp = re.search(r"\bIMPORTS\b(.*?);", masked[hdr.end():], re.S)
    body_start = hdr.end() + (imp.end() if imp else 0)

    # Body edits first (they sit after IMPORTS, so import offsets stay valid).
    body = text[body_start:]
    mbody = masked[body_start:]
    body = _fix_duplicates(body, mbody, end_pos - body_start, applied)
    body = _fix_trailing_commas(body, mask_asn1(body), applied)
    body = _fix_integer32_enums(body, mask_asn1(body), applied)
    body = _fix_lowercase_types(body, mask_asn1(body), applied)
    body = _fix_enum_labels(body, mask_asn1(body), applied)
    body = _fix_capitalized_values(body, mask_asn1(body), applied, renames)
    text = text[:body_start] + body
    masked = mask_asn1(text)

    groups = _parse_imports(imp.group(1)) if imp else {}
    orig_groups = {m: list(s) for m, s in groups.items()}

    known = known_modules
    for mod in list(groups):
        canon = MODULE_ALIASES.get(mod)
        if canon and (known is None or mod not in known):
            groups.setdefault(canon, [])
            groups[canon].extend(s for s in groups.pop(mod) if s not in groups[canon])
            applied.append(f"import module {mod} -> {canon}")

    for (sym, src_mod), dst_mod in sorted((redirects or {}).items()):
        src_mod = MODULE_ALIASES.get(src_mod, src_mod) if src_mod not in groups else src_mod
        if sym in groups.get(src_mod, []):
            groups[src_mod].remove(sym)
            if not groups[src_mod]:
                del groups[src_mod]
            if not dst_mod:
                applied.append(f"dropped import of builtin {sym} from {src_mod}")
                continue
            bucket = groups.setdefault(dst_mod, [])
            if sym not in bucket:
                bucket.append(sym)
            applied.append(f"{sym} imported from {dst_mod} instead of {src_mod}")

    imported = {s for syms in groups.values() for s in syms}
    smiv2 = ("MAX-ACCESS" in masked or "MODULE-IDENTITY" in masked or "SNMPv2-SMI" in groups)
    table = _SYM_MAPS[smiv2]
    mbody = masked[body_start:]
    used = set(IDENT_RE.findall(mbody))
    for sym in sorted(used & table.keys()):
        if sym in imported:
            continue
        esc = re.escape(sym)
        if re.search(rf"(?m)^\s*{esc}\b[^\n]*::=", mbody) or \
           re.search(rf"(?m)^\s*{esc}\s+OBJECT\s+IDENTIFIER\b", mbody):
            continue  # defined locally
        bucket = groups.setdefault(table[sym], [])
        bucket.append(sym)
        applied.append(f"{sym} FROM {table[sym]}")

    if groups != orig_groups:
        clause = "IMPORTS " + " ".join(f"{', '.join(s)} FROM {m}"
                                       for m, s in groups.items() if s) + ";"
        if imp:
            start = hdr.end() + imp.start()
            stop = hdr.end() + imp.end()
            text = text[:start] + clause + "\n" * text.count("\n", start, stop) + text[stop:]
        else:
            text = text[:hdr.end()] + " " + clause + text[hdr.end():]
    return text, applied


# ---------------------------------------------------------------------------
# Index: one scan of the tree, module name -> candidate files
# ---------------------------------------------------------------------------

def _builtin_modules() -> frozenset[str]:
    names = set(PySnmpCodeGen.baseMibs)
    try:
        import pysnmp.smi.mibs as shipped
        for p in Path(shipped.__file__).parent.glob("*.py"):
            if not p.name.startswith("_"):
                names.add(p.stem)
    except ImportError:
        pass
    return frozenset(names - set(PySnmpCodeGen.fakeMibs))


BASE_MIBS = frozenset(PySnmpCodeGen.baseMibs)
BUILTIN = _builtin_modules()  # never written: pysnmp ships them or pysmi stubs them


def _shipped_modules() -> frozenset[str]:
    try:
        import pysnmp.smi.mibs as shipped
        return frozenset(p.stem for p in Path(shipped.__file__).parent.glob("*.py")
                         if not p.name.startswith("_"))
    except ImportError:
        return frozenset()


SHIPPED = _shipped_modules()  # what actually exists at load time
FAKE_MIBS = frozenset(PySnmpCodeGen.fakeMibs)


def _scan_file(args):
    root, rel = args
    try:
        text = read_text(Path(root) / rel)
    except OSError:
        return rel, []
    return rel, MODULE_RE.findall(mask_asn1(text[:200000]))


def build_index(root: Path, jobs: int) -> tuple[dict, dict, list]:
    """Return (modules, groups, skipped).

    modules: name -> [(rel_path, group), ...]
    groups:  group -> sorted list of module names defined in it
    """
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for f in sorted(filenames):
            if f.startswith("."):
                continue
            files.append(os.path.relpath(os.path.join(dirpath, f), root))

    modules: dict[str, list] = defaultdict(list)
    groups: dict[str, set] = defaultdict(set)
    skipped = []
    with ProcessPoolExecutor(max_workers=jobs, mp_context=MP) as pool:
        for rel, names in pool.map(_scan_file, [(str(root), r) for r in files], chunksize=64):
            if not names:
                skipped.append(rel)
                continue
            parts = Path(rel).parts
            group = parts[0] if len(parts) > 1 else STANDARD_GROUP
            for name in names:
                modules[name].append((rel, group))
                groups[group].add(name)
    return dict(modules), {g: sorted(n) for g, n in groups.items()}, skipped


def scan_overrides(path: Path | None) -> dict[str, str]:
    out = {}
    if path and path.is_dir():
        for f in sorted(path.iterdir()):
            if f.is_file() and not f.name.startswith((".", "README")):
                for name in MODULE_RE.findall(mask_asn1(read_text(f))):
                    out[name] = str(f.resolve())
    return out


# ---------------------------------------------------------------------------
# Worker: parse cache + per-vendor resolution + codegen
# ---------------------------------------------------------------------------

_W: dict = {}


def _install_template_cache() -> bool:
    """Reuse pysmi's jinja2 Environment across gen_code calls.

    PySnmpCodeGen.gen_code builds a new Environment per call, which
    recompiles the pysnmp template every time: ~85% of codegen wall time.
    The shim returns one cached Environment per (search path, options);
    jinja2 then caches the compiled template inside it. Output is unchanged.
    """
    try:
        import jinja2
        import pysmi.codegen.pysnmp as pg
    except ImportError:
        return False
    if getattr(pg, "jinja2", None) is not jinja2:
        return False  # already patched, or pysmi stopped using jinja2 this way

    envs: dict = {}

    class _Shim:
        def __getattr__(self, attr):
            return getattr(jinja2, attr)

        @staticmethod
        def Environment(*args, **kwargs):
            loader = kwargs.get("loader")
            paths = tuple(getattr(loader, "searchpath", ()) or ())
            key = (paths, args, tuple(sorted((k, repr(v)) for k, v in kwargs.items()
                                              if k != "loader")))
            env = envs.get(key)
            if env is None:
                env = envs[key] = jinja2.Environment(*args, **kwargs)
            return env

    pg.jinja2 = _Shim()
    return True


def _worker_init(root, modules, overrides, out_dir, texts, fixups, template_cache=True):
    if template_cache:
        _install_template_cache()
    _W.update(
        root=Path(root), modules=modules, overrides=overrides, out=Path(out_dir),
        texts=texts, fixups=fixups,
        parser=SmiStarParser(), symgen=SymtableCodeGen(), codegen=PySnmpCodeGen(),
        known=frozenset(modules) | frozenset(overrides),
        redirects={},  # (group, module) -> {(symbol, from_module): to_module}
        parsed={},   # source key -> ("ok", info) | ("err", stage, msg)
        gen={},      # (group, name) -> ("ok", code) | ("err", msg)
        pysmi_ver=getattr(pysmi, "__version__", "?"),
    )


def resolve(name: str, group: str) -> str | None:
    """Pick the source for a module as seen from a vendor group.

    Order: bundled override, the vendor's own copy (shallowest path), the
    root-level standard copy, then other vendors alphabetically.
    """
    if name in _W["overrides"]:
        return OVERRIDE_PREFIX + _W["overrides"][name]
    cands = _W["modules"].get(name)
    if not cands:
        return None
    key = lambda c: (len(Path(c[0]).parts), c[0])
    own = [c for c in cands if c[1] == group]
    if own:
        return min(own, key=key)[0]
    std = [c for c in cands if c[1] == STANDARD_GROUP]
    if std:
        return min(std, key=key)[0]
    return min(cands, key=lambda c: (c[1],) + key(c))[0]


def source_path(src: str) -> Path:
    if src.startswith(OVERRIDE_PREFIX):
        return Path(src[len(OVERRIDE_PREFIX):])
    return _W["root"] / src


def display_source(src: str) -> str:
    if src.startswith(OVERRIDE_PREFIX):
        return "overrides/" + Path(src[len(OVERRIDE_PREFIX):]).name
    return src


def parse_source(src: str, name: str, redirects: dict | None = None):
    cache = _W["parsed"]
    key = (src, name, tuple(sorted((redirects or {}).items())))
    if key in cache:
        return cache[key]
    try:
        raw = strip_comments(read_text(source_path(src)))
    except OSError as exc:
        cache[key] = ("err", "read", str(exc))
        return cache[key]

    attempts = []
    renames: dict = {}
    if _W["fixups"]:
        fixed, applied = apply_fixups(raw, name, _W["known"], redirects, renames)
        if applied:
            attempts.append((fixed, applied))
    attempts.append((raw, []))

    result = first_err = None
    for text, applied in attempts:
        try:
            trees = _W["parser"].parse(text)
            for tree in trees:
                info, symtable = _W["symgen"].gen_code(tree, {})
                if info.name == name or len(trees) == 1:
                    imports = tree[2] if isinstance(tree[2], dict) else {}
                    result = ("ok", {
                        "name": info.name,
                        "imports": {m: list(v) for m, v in imports.items()},
                        "imported": tuple(m for m in info.imported if m not in FAKE_MIBS),
                        "symtable": symtable, "tree": tree, "fixups": applied,
                        "renames": dict(renames) if applied else {},
                    })
                    break
            else:
                result = ("err", "parse", f"module {name} not found in parsed file")
        except smi_error.PySmiError as exc:
            result = ("err", "parse", _clean_err(exc))
        except Exception as exc:  # pysmi can raise plain errors on odd input
            result = ("err", "parse", f"{type(exc).__name__}: {exc}")
        if result[0] == "ok":
            break
        first_err = first_err or result
    if result[0] != "ok":
        result = first_err  # the fixed-up attempt got furthest; report that
    cache[key] = result
    return result


def _clean_err(exc) -> str:
    msg = str(exc)
    return re.sub(r"\s+at MIB \S+$", "", msg).strip()


def closure(target: str, group: str):
    """BFS the import graph. Returns (nodes, failures, parent)."""
    nodes: dict[str, tuple] = {}   # name -> (src, info)
    failures: dict[str, dict] = {}
    parent: dict[str, str | None] = {target: None}
    queue = deque([target])
    while queue:
        name = queue.popleft()
        if name in nodes or name in failures:
            continue
        src = resolve(name, group)
        if src is None:
            failures[name] = {"stage": "missing", "error": "not found in source tree or overrides"}
            continue
        res = parse_source(src, name, _W["redirects"].get((group, name)))
        if res[0] != "ok":
            failures[name] = {"stage": res[1], "error": res[2], "source": display_source(src)}
            continue
        info = res[1]
        nodes[name] = (src, info)
        for dep in info["imported"]:
            if dep not in parent:
                parent[dep] = name
            queue.append(dep)
    return nodes, failures, parent


def _chain(name: str, parent: dict) -> list[str]:
    out = [name]
    while parent.get(out[-1]):
        out.append(parent[out[-1]])
    return list(reversed(out))


def unresolved_imports(info: dict, symmap: dict) -> list[str]:
    """Imported symbols the source module does not define.

    pysmi does not check this; the module compiles and then fails at load
    with 'No symbol X::y'. Builtin modules and macro names are skipped.
    """
    bad = []
    for mod, syms in info.get("imports", {}).items():
        if mod in BUILTIN or mod in FAKE_MIBS or mod not in symmap:
            continue
        table = symmap[mod]
        for sym in syms:
            if sym in table or sym.replace("-", "_") in table:
                continue
            if sym.isupper() and not (sym in _SYM_MAPS[True] or sym in _SYM_MAPS[False]):
                continue  # vendor-defined macro; not in symbol tables
            bad.append((mod, sym))
    return bad


def redirect_target(mod: str, sym: str, nodes: dict) -> str | None:
    """Where an unresolvable import should come from, if we can tell.

    1. the named module itself imports the symbol from somewhere (re-export,
       e.g. BRIDGE-MIB imports MacAddress from SNMPv2-TC)
    2. it is a standard SMI symbol (Unsigned32 -> SNMPv2-SMI, ...)
    """
    if mod in nodes:
        for src_mod, syms in nodes[mod][1].get("imports", {}).items():
            if sym in syms and src_mod != mod:
                return src_mod
    return _SYM_MAPS[True].get(sym) or _SYM_MAPS[False].get(sym)


def generate(name: str, group: str, src: str, info: dict, symmap: dict):
    key = (group, name)
    if key in _W["gen"]:
        return _W["gen"][key]
    comments = [f"ASN.1 source {display_source(src)}",
                f"Produced by lnmsc-{VERSION} with pysmi-{_W['pysmi_ver']}"]
    if info["fixups"]:
        comments.append("lnmsc fixups: " + re.sub(r"\s+", " ", "; ".join(info["fixups"])))
    try:
        _, code = _W["codegen"].gen_code(info["tree"], symmap, comments=comments,
                                         genTexts=_W["texts"])
        res = ("ok", code)
    except smi_error.PySmiError as exc:
        res = ("err", _clean_err(exc))
    except Exception as exc:
        res = ("err", f"{type(exc).__name__}: {exc}")
    _W["gen"][key] = res
    return res


def write_module(group: str, name: str, code: str) -> bool:
    """Atomic write; returns True if content changed."""
    d = _W["out"] / group
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{name}.py"
    try:
        if dest.read_text(encoding="utf-8") == code:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    tmp = d / f".{name}.{os.getpid()}.tmp"
    tmp.write_text(code, encoding="utf-8")
    os.replace(tmp, dest)
    return True


ASN1_BUILTINS = frozenset({"INTEGER", "OCTET", "STRING", "OBJECT", "IDENTIFIER", "BITS",
                           "SEQUENCE", "NULL", "BOOLEAN", "CHOICE"})
_PREFERRED_HOMES = ("SNMPv2-SMI", "SNMPv2-TC", "SNMPv2-CONF", "RFC1213-MIB", "SNMPv2-MIB")
_IMPORT_CALL_RE = re.compile(r'importSymbols\(\s*"([^"]+)"\s*,((?:\s*"[^"]*"\s*,?)*)\s*\)')


def pysnmp_exports(module: str) -> frozenset | None:
    """Symbols a pysnmp-shipped module exports, or None if pysnmp lacks it."""
    cache = _W.setdefault("exports", {})
    if module not in cache:
        exported = None
        if module in SHIPPED:
            import warnings
            warnings.simplefilter("ignore")
            from pysnmp.smi import builder
            try:
                mb = _W.get("mb") or builder.MibBuilder()
                _W["mb"] = mb
                mb.load_modules(module)
                exported = frozenset(mb.mibSymbols.get(module, {}))
            except Exception:
                exported = None
        cache[module] = exported
    return cache[module]


def check_generated_imports(code: str, writable: set) -> list[tuple[str, str]]:
    """(module, symbol) imports in generated code that cannot load.

    Modules we write in this vendor dir were already checked against their
    symbol tables; everything else must be shipped by pysnmp and export the
    symbol.
    """
    bad = []
    for mod, syms in _IMPORT_CALL_RE.findall(code):
        if mod in writable:
            continue
        exported = pysnmp_exports(mod)
        for sym in re.findall(r'"([^"]*)"', syms):
            if exported is None or sym not in exported:
                bad.append((mod, sym))
    return bad


def builtin_home(sym: str) -> str | None:
    """Shipped module that exports sym; '' means drop it (ASN.1 builtin)."""
    if sym in ASN1_BUILTINS:
        return ""
    for mod in _PREFERRED_HOMES:
        exp = pysnmp_exports(mod)
        if exp and sym in exp:
            return mod
    return None


def import_cycles(nodes: dict) -> dict[str, list[str]]:
    """Modules in import cycles (Tarjan SCC). pysnmp cannot load mutual imports."""
    graph = {n: [d for d in info["imported"] if d in nodes and d not in BUILTIN]
             for n, (_, info) in nodes.items() if n not in BUILTIN}
    index, low, stack, on, out = {}, {}, [], set(), {}
    counter = [0]

    def visit(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                for w in comp:
                    out[w] = sorted(comp)

    for v in graph:
        if v not in index:
            visit(v)
    return out


def _add_redirects(group: str, name: str, pairs) -> bool:
    cur = _W["redirects"].setdefault((group, name), {})
    added = False
    for mod, sym, dst in pairs:
        if dst is None or dst == mod or (sym, mod) in cur:
            continue
        cur[(sym, mod)] = dst
        added = True
    return added


def compile_one(group: str, target: str) -> dict:
    rec = {"module": target, "group": group}
    if target in BUILTIN:
        rec.update(status="builtin")
        return rec

    for _ in range(6):  # each pass may add import redirects and retry
        nodes, failures, parent = closure(target, group)
        if target in failures:
            f = failures[target]
            rec.update(status="failed", stage=f["stage"], error=f["error"],
                       source=f.get("source"))
            return rec

        src, info = nodes[target]
        rec.update(source=display_source(src))
        if info["fixups"]:
            rec["fixups"] = info["fixups"]
        else:
            rec.pop("fixups", None)
        if info.get("renames"):
            rec["renames"] = info["renames"]
        else:
            rec.pop("renames", None)

        blockers = [{"module": n, "chain": _chain(n, parent), **f} for n, f in failures.items()]
        if blockers:
            rec.update(status="dep_failed", blockers=blockers)
            return rec

        symmap = {n: i["symtable"] for n, (_, i) in nodes.items()}

        # 1. Source-level imports against the symbol tables we parsed.
        retry = False
        problems: dict[str, tuple[str, str]] = {}
        for name, (nsrc, ninfo) in nodes.items():
            bad = unresolved_imports(ninfo, symmap)
            if not bad:
                continue
            if _W["fixups"] and _add_redirects(
                    group, name, [(m, s, redirect_target(m, s, nodes)) for m, s in bad]):
                retry = True
                continue
            problems[name] = ("imports", "imports undefined symbol(s): "
                              + ", ".join(f"{m}::{s}" for m, s in bad))
        if retry:
            continue

        for name, comp in import_cycles(nodes).items():
            problems.setdefault(name, ("cycle", "circular import between "
                                       + ", ".join(comp) + " (pysnmp cannot load these)"))

        # 2. Code generation, then check what the generated code imports.
        writable = {n for n in nodes if n not in BUILTIN}
        generated = {}
        if not problems:
            for name in sorted(nodes, key=lambda n: n == target):
                if name in BUILTIN:
                    continue
                nsrc, ninfo = nodes[name]
                res = generate(name, group, nsrc, ninfo, symmap)
                if res[0] != "ok":
                    problems[name] = ("codegen", res[1])
                    continue
                bad = check_generated_imports(res[1], writable)
                if bad:
                    if _W["fixups"] and _add_redirects(
                            group, name, [(m, s, builtin_home(s)) for m, s in bad]):
                        _W["gen"].pop((group, name), None)
                        retry = True
                        continue
                    problems[name] = ("imports", "generated code imports symbol(s) pysnmp "
                                      "does not provide: "
                                      + ", ".join(f"{m}::{s}" for m, s in bad))
                    continue
                generated[name] = (nsrc, ninfo, res[1])
        if retry:
            continue

        if problems:
            if target in problems:
                stage, err = problems[target]
                rec.update(status="failed", stage=stage, error=err)
                return rec
            rec.update(status="dep_failed", blockers=[
                {"module": n, "chain": _chain(n, parent), "stage": st, "error": err,
                 "source": display_source(nodes[n][0])}
                for n, (st, err) in problems.items()])
            return rec

        written = []
        for name, (nsrc, ninfo, code) in generated.items():
            changed = write_module(group, name, code)
            written.append({"module": name, "source": display_source(nsrc),
                            "fixups": ninfo["fixups"], "renames": ninfo.get("renames") or {},
                            "changed": changed})
        rec.update(status="compiled", written=written)
        return rec

    rec.update(status="failed", stage="internal", error="import redirects did not converge")
    return rec


def compile_chunk(group: str, targets: list[str]) -> list[dict]:
    out = []
    for t in targets:
        t0 = time.perf_counter()
        try:
            rec = compile_one(group, t)
        except Exception as exc:  # never lose a whole chunk to one module
            rec = {"module": t, "group": group, "status": "failed", "stage": "internal",
                   "error": f"{type(exc).__name__}: {exc}"}
        rec["seconds"] = round(time.perf_counter() - t0, 3)
        out.append(rec)
    return out


# ---------------------------------------------------------------------------
# Validation: load every own module with PySNMP
# ---------------------------------------------------------------------------

def validate_chunk(vendor_dir: str, names: list[str]) -> list[tuple[str, bool, str]]:
    import warnings
    warnings.simplefilter("ignore")
    from pysnmp.smi import builder
    mb = builder.MibBuilder()
    mb.add_mib_sources(builder.DirMibSource(vendor_dir))
    results = []
    for name in names:
        try:
            mb.load_modules(name)
            results.append((name, True, ""))
        except Exception as exc:
            results.append((name, False, load_error(exc)))
    return results


def load_error(exc: Exception) -> str:
    """Reduce pysnmp's nested traceback-in-a-string to the innermost cause."""
    msg = str(exc)
    mods = re.findall(r"MIB module '[^']*?([^/\\']+)\.py' load error", msg)
    causes = re.findall(r"caused by <class '([\w.]+)'>: (.*?)(?= caused by <class|$)", msg, re.S)
    if causes:
        cls, text = causes[-1]
        text = re.sub(r"\s+at <[^>]+>", "", text)
        text = re.sub(r"(\\n|['\"\],\s])+$", "", text.strip())
        msg = f"{cls.rsplit('.', 1)[-1]}: {text}"
        if mods:
            msg += f" (in {mods[-1]})"
    return msg[:400]


def own_modules(vendor_dir: Path) -> list[str]:
    """Modules to validate: own ones from the manifest, else every .py."""
    man = vendor_dir / "_manifest.json"
    if man.exists():
        try:
            data = json.loads(man.read_text())
            return sorted(m for m, v in data["modules"].items()
                          if v.get("role") == "own" and v.get("status") == "compiled")
        except (OSError, ValueError, KeyError):
            pass
    return sorted(p.stem for p in vendor_dir.glob("*.py") if not p.name.startswith("_"))


def validate_tree(out_dir: Path, groups: list[str] | None, jobs: int, chunk: int = 40,
                  verbose: bool = False) -> dict:
    out_dir = Path(out_dir).resolve()
    if groups is None:
        groups = sorted(d.name for d in out_dir.iterdir()
                        if d.is_dir() and not d.name.startswith((".", "_")) and any(d.glob("*.py")))
    tasks = []
    for g in groups:
        names = own_modules(out_dir / g)
        for i in range(0, len(names), chunk):
            tasks.append((g, names[i:i + chunk]))
    tasks.sort(key=lambda t: -len(t[1]))
    total = sum(len(t[1]) for t in tasks)

    per: dict[str, dict] = {g: {"vendor": g, "total": 0, "passed": 0, "failed": 0, "errors": []}
                            for g in groups}
    prog = Progress(total, "validate")
    with ProcessPoolExecutor(max_workers=jobs, mp_context=MP) as pool:
        futs = {pool.submit(validate_chunk, str(out_dir / g), names): g for g, names in tasks}
        for fut in as_completed(futs):
            g = futs[fut]
            for name, ok, err in fut.result():
                r = per[g]
                r["total"] += 1
                if ok:
                    r["passed"] += 1
                else:
                    r["failed"] += 1
                    r["errors"].append({"mib": name, "error": err})
                    prog.note(f"LOAD-FAIL {g}/{name}: {err[:160]}")
                if verbose and ok:
                    prog.note(f"ok        {g}/{name}")
                prog.step()
    prog.finish()

    overall = {"total_vendors": 0, "total_mibs": 0, "total_passed": 0, "total_failed": 0,
               "vendors_100_percent": 0, "vendors_90_percent_plus": 0,
               "vendors_with_failures": 0}
    for r in per.values():
        r["errors"].sort(key=lambda e: e["mib"])
        r["success_rate"] = (r["passed"] / r["total"] * 100) if r["total"] else 0.0
        if not r["total"]:
            continue
        overall["total_vendors"] += 1
        overall["total_mibs"] += r["total"]
        overall["total_passed"] += r["passed"]
        overall["total_failed"] += r["failed"]
        if r["success_rate"] == 100.0:
            overall["vendors_100_percent"] += 1
        elif r["success_rate"] >= 90.0:
            overall["vendors_90_percent_plus"] += 1
        if r["failed"]:
            overall["vendors_with_failures"] += 1
    return {"timestamp": datetime.now().isoformat(), "input_directory": str(out_dir),
            "overall_stats": overall,
            "vendor_results": {g: r for g, r in sorted(per.items()) if r["total"]}}


# ---------------------------------------------------------------------------
# Symbol index: OUT/symbols.db, so consumers resolve MIB::name without pysnmp
# ---------------------------------------------------------------------------

INDEX_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE modules(id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL,
                     UNIQUE(name, source));
-- Which module copy each vendor directory holds (own modules and dependencies).
-- grp 'pysnmp' = modules pysnmp ships; available to every group.
CREATE TABLE group_modules(grp TEXT NOT NULL, module TEXT NOT NULL, module_id INTEGER NOT NULL,
                           role TEXT NOT NULL, PRIMARY KEY(grp, module));
CREATE TABLE symbols(module_id INTEGER NOT NULL, name TEXT NOT NULL, oid TEXT NOT NULL,
                     kind TEXT NOT NULL, syntax TEXT, base_type TEXT, access TEXT, units TEXT,
                     enums TEXT, row_index TEXT, display_hint TEXT,
                     PRIMARY KEY(module_id, name));
CREATE INDEX symbols_oid ON symbols(oid);
CREATE INDEX symbols_name ON symbols(name);
-- Names as written in the vendor source, for symbols lnmsc fixups renamed.
CREATE TABLE aliases(module_id INTEGER NOT NULL, original TEXT NOT NULL, name TEXT NOT NULL,
                     PRIMARY KEY(module_id, original));
"""

_KINDS = {"MibScalar": "scalar", "MibTable": "table", "MibTableRow": "row",
          "MibTableColumn": "column", "MibIdentifier": "identifier",
          "ObjectIdentity": "identifier", "ModuleIdentity": "module",
          "NotificationType": "notification", "ObjectGroup": "group",
          "NotificationGroup": "group", "ModuleCompliance": "compliance",
          "AgentCapabilities": "capabilities"}
_BASE_TYPES = ("Integer32", "Unsigned32", "Counter32", "Counter64", "Gauge32", "TimeTicks",
               "IpAddress", "Opaque", "Bits", "OctetString", "ObjectIdentifier", "Integer",
               "Null")


def _describe(obj) -> tuple | None:
    kind = _KINDS.get(type(obj).__name__)
    if kind is None or not hasattr(obj, "getName"):
        return None
    oid = ".".join(str(x) for x in obj.getName())
    syntax = base = access = units = enums = row_index = hint = None
    if kind in ("scalar", "column"):
        sx = obj.getSyntax()
        syntax = type(sx).__name__
        base = next((c.__name__ for c in type(sx).__mro__ if c.__name__ in _BASE_TYPES), None)
        # TEXTUAL-CONVENTION DISPLAY-HINT ('1x:', '255a', '2d-1m-1d,...'); pysnmp keeps it
        # on the syntax class. Empty for plain types.
        hint = getattr(sx, "displayHint", None) or None
        nv = getattr(sx, "namedValues", None)
        if nv:
            enums = json.dumps({k: int(v) for k, v in dict(nv).items()}, separators=(",", ":"))
        try:
            access = obj.getMaxAccess()
        except Exception:
            pass
        try:
            units = obj.getUnits() or None
        except Exception:
            pass
    elif kind == "row":
        try:
            row_index = json.dumps([[int(i), m, n] for i, m, n in obj.getIndexNames()],
                                   separators=(",", ":"))
        except Exception:
            pass
    return (oid, kind, syntax, base, access, units, enums, row_index, hint)


def index_chunk(vendor_dir: str | None, names: list[str]) -> dict:
    """Load modules with pysnmp and describe every OID-bearing symbol they export."""
    import warnings
    warnings.simplefilter("ignore")
    from pysnmp.smi import builder
    mb = builder.MibBuilder()
    if vendor_dir:
        mb.add_mib_sources(builder.DirMibSource(vendor_dir))
    out: dict = {}
    for name in names:
        try:
            mb.load_modules(name)
        except Exception as exc:
            out[name] = {"error": load_error(exc)}
            continue
        rows = []
        for sym, obj in mb.mibSymbols.get(name, {}).items():
            d = _describe(obj)
            if d:
                rows.append((sym,) + d)
        out[name] = {"symbols": rows}
    return out


def build_symbol_index(out_dir: Path, jobs: int, chunk: int = 60) -> Path:
    import sqlite3
    out_dir = Path(out_dir).resolve()
    groups = sorted(d.name for d in out_dir.iterdir()
                    if d.is_dir() and (d / "_manifest.json").exists())

    # (module, source) -> owner group; every group's view of its modules.
    owner: dict = {}
    views: dict = {}
    renames: dict = {}
    for g in groups:
        mods = json.loads((out_dir / g / "_manifest.json").read_text())["modules"]
        for name, m in mods.items():
            if m.get("status") != "compiled" or not (out_dir / g / f"{name}.py").exists():
                continue
            key = (name, m.get("source") or "?")
            views.setdefault(g, {})[name] = (key, m.get("role", "own"))
            if key not in owner or m.get("role") == "own" and views[owner[key]][name][1] != "own":
                owner[key] = g
            if m.get("renames"):
                renames[key] = m["renames"]

    tasks = []
    by_group: dict = defaultdict(list)
    for (name, _src), g in owner.items():
        by_group[g].append(name)
    for g, names in by_group.items():
        names.sort()
        for i in range(0, len(names), chunk):
            tasks.append((str(out_dir / g), g, names[i:i + chunk]))
    shipped = sorted(SHIPPED)
    tasks.append((None, "pysnmp", shipped))
    tasks.sort(key=lambda t: -len(t[2]))

    results: dict = {}
    errors = []
    prog = Progress(sum(len(t[2]) for t in tasks), "index")
    with ProcessPoolExecutor(max_workers=jobs, mp_context=MP) as pool:
        futs = {pool.submit(index_chunk, d, names): (g, names) for d, g, names in tasks}
        for fut in as_completed(futs):
            g, names = futs[fut]
            for name, res in fut.result().items():
                if "error" in res:
                    errors.append((g, name, res["error"]))
                else:
                    results[(g, name)] = res["symbols"]
            prog.step(len(names))
    prog.finish()

    db_path = out_dir / "symbols.db"
    tmp = out_dir / ".symbols.db.tmp"
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.executescript(INDEX_SCHEMA)
    ids: dict = {}

    def module_id(name, source):
        key = (name, source)
        if key not in ids:
            cur = con.execute("INSERT INTO modules(name, source) VALUES(?, ?)", key)
            ids[key] = cur.lastrowid
        return ids[key]

    for (name, src), g in sorted(owner.items()):
        rows = results.get((g, name))
        if rows is None:
            continue
        mid = module_id(name, src)
        con.executemany("INSERT OR IGNORE INTO symbols VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        [(mid,) + r for r in rows])
        exported = {r[0] for r in rows}
        for orig, new in (renames.get((name, src)) or {}).items():
            target = new if new in exported else new.replace("-", "_")
            if target in exported:
                con.execute("INSERT OR IGNORE INTO aliases VALUES(?,?,?)", (mid, orig, target))
    for name in shipped:
        rows = results.get(("pysnmp", name))
        if rows is None:
            continue
        mid = module_id(name, "pysnmp")
        con.executemany("INSERT OR IGNORE INTO symbols VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        [(mid,) + r for r in rows])
        con.execute("INSERT INTO group_modules VALUES('pysnmp', ?, ?, 'builtin')", (name, mid))
    for g, mods in views.items():
        for name, (key, role) in mods.items():
            if key in ids:
                con.execute("INSERT OR REPLACE INTO group_modules VALUES(?,?,?,?)",
                            (g, name, ids[key], role))
    meta = {"lnmsc": VERSION, "pysmi": getattr(pysmi, "__version__", "?"),
            "generated": datetime.now().isoformat(timespec="seconds"),
            "standard_group": STANDARD_GROUP, "index_errors": json.dumps(errors)}
    con.executemany("INSERT INTO meta VALUES(?, ?)", meta.items())
    con.commit()
    n_sym = con.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    n_mod = con.execute("SELECT COUNT(*) FROM modules").fetchone()[0]
    n_ali = con.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
    con.execute("VACUUM")
    con.close()
    os.replace(tmp, db_path)
    print(f"Symbol index: {n_sym:,} symbols in {n_mod:,} modules, {n_ali} aliases, "
          f"{len(errors)} load errors -> {db_path}")
    return db_path


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------

def _fmt(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 \
        else f"{sec // 60}:{sec % 60:02d}"


class Progress:
    def __init__(self, total: int, label: str, every: float = 2.0):
        self.total, self.label, self.every = total, label, every
        self.done = 0
        self.t0 = time.monotonic()
        self.last = 0.0
        self.tty = sys.stdout.isatty()

    def note(self, line: str):
        if self.tty:
            sys.stdout.write("\r\033[K")
        print(line, flush=True)

    def step(self, n: int = 1):
        self.done += n
        now = time.monotonic()
        if now - self.last >= self.every or self.done == self.total:
            self.last = now
            self._line(now)

    def _line(self, now):
        el = now - self.t0
        pct = self.done / self.total * 100 if self.total else 100
        eta = el / self.done * (self.total - self.done) if self.done else 0
        msg = (f"[{self.label}] {self.done}/{self.total} {pct:5.1f}%  "
               f"elapsed {_fmt(el)}  eta {_fmt(eta)}")
        if self.tty:
            sys.stdout.write("\r\033[K" + msg)
            sys.stdout.flush()
        else:
            print(msg, flush=True)

    def finish(self):
        if self.tty:
            sys.stdout.write("\n")
        print(f"[{self.label}] done in {_fmt(time.monotonic() - self.t0)}", flush=True)


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def run(args) -> int:
    src = Path(args.source).resolve()
    if not src.is_dir():
        print(f"ERROR: source directory does not exist: {src}")
        return 2

    if args.all or args.vendor:
        root = src
        wanted = None if args.all else [v.strip() for v in args.vendor.split(",") if v.strip()]
    else:
        root = src.parent  # SOURCE is a single vendor folder
        wanted = [src.name]

    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    args._t0 = time.monotonic()
    jobs = args.jobs or os.cpu_count() or 1
    overrides = scan_overrides(Path(args.overrides) if args.overrides else None)

    t_index = time.monotonic()
    modules, groups, skipped = build_index(root, jobs)
    dupes = {n: [c[0] for c in v] for n, v in modules.items() if len(v) > 1}
    print(f"Indexed {sum(len(v) for v in groups.values())} modules in {len(groups)} groups "
          f"under {root} ({time.monotonic() - t_index:.1f}s); "
          f"{len(dupes)} names defined in more than one file; "
          f"{len(overrides)} override(s)")

    if wanted is None:
        selected = sorted(groups)
    else:
        missing = [w for w in wanted if w not in groups]
        if missing:
            print(f"ERROR: no MIB modules found for: {', '.join(missing)}")
            return 2
        selected = wanted

    # Stale .py files from earlier runs in the groups being rebuilt.
    preexisting = {}
    if not args.keep_stale:
        for g in selected:
            d = out_dir / g
            if d.is_dir():
                preexisting[g] = {p.stem for p in d.glob("*.py")}

    tasks = []
    for g in selected:
        names = groups[g]
        for i in range(0, len(names), args.chunk):
            tasks.append((g, names[i:i + args.chunk]))
    # Biggest groups first so the long poles start early.
    size = {g: len(groups[g]) for g in selected}
    tasks.sort(key=lambda t: (-size[t[0]], t[0]))
    total = sum(len(t[1]) for t in tasks)
    print(f"Compiling {total} modules from {len(selected)} group(s) with {jobs} worker(s) "
          f"-> {out_dir}")

    results: list[dict] = []
    prog = Progress(total, "compile")
    interrupted = False
    pool = ProcessPoolExecutor(
        max_workers=jobs, mp_context=MP, initializer=_worker_init,
        initargs=(str(root), modules, overrides, str(out_dir), not args.no_texts,
                  not args.no_fixups))
    try:
        futs = {pool.submit(compile_chunk, g, names): (g, names) for g, names in tasks}
        for fut in as_completed(futs):
            g, names = futs[fut]
            try:
                chunk = fut.result()
            except BrokenProcessPool:
                raise
            except Exception as exc:
                chunk = [{"module": n, "group": g, "status": "failed", "stage": "internal",
                          "error": f"worker: {exc}"} for n in names]
            for rec in chunk:
                results.append(rec)
                st = rec["status"]
                if st == "failed":
                    prog.note(f"FAIL  {g}/{rec['module']}: [{rec['stage']}] {rec['error'][:200]}")
                elif st == "dep_failed":
                    b = rec["blockers"][0]
                    more = f" (+{len(rec['blockers']) - 1} more)" if len(rec["blockers"]) > 1 else ""
                    prog.note(f"DEP   {g}/{rec['module']}: {' <- '.join(reversed(b['chain']))}"
                              f" [{b['stage']}] {b['error'][:150]}{more}")
                elif args.verbose:
                    fx = f"  (fixups: {', '.join(rec['fixups'])})" if rec.get("fixups") else ""
                    prog.note(f"ok    {g}/{rec['module']}{fx}")
            prog.step(len(chunk))
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted; writing partial report")
        pool.shutdown(wait=False, cancel_futures=True)
    except BrokenProcessPool as exc:
        interrupted = True
        print(f"\nERROR: a worker process died ({exc}); writing partial report. "
              f"Try fewer workers (-j) if memory is tight.")
    else:
        pool.shutdown()
    prog.finish()

    summary = write_reports(out_dir, root, selected, results, preexisting, dupes,
                            skipped, interrupted, args)
    print_summary(summary, out_dir)

    if args.validate and not interrupted:
        print()
        report = validate_tree(out_dir, [g for g in selected if (out_dir / g).is_dir()],
                               jobs, verbose=args.verbose)
        path = out_dir / "validation_report.json"
        path.write_text(json.dumps(report, indent=2))
        o = report["overall_stats"]
        rate = o["total_passed"] / o["total_mibs"] * 100 if o["total_mibs"] else 0
        print(f"Validation: {o['total_passed']}/{o['total_mibs']} own modules load "
              f"({rate:.2f}%), {o['vendors_with_failures']} group(s) with failures -> {path}")

    if args.index and not interrupted:
        print()
        build_symbol_index(out_dir, jobs)

    if interrupted:
        return 130
    return 1 if args.strict and summary["stats"]["failed"] + summary["stats"]["dep_failed"] else 0


_FIXUP_KINDS = (
    ("dropped duplicate definition", "duplicate definitions dropped"),
    ("enum label", "enum labels rewritten"),
    ("dropped enum", "repeated enum values dropped"),
    ("added missing comma", "missing enum commas added"),
    ("trailing comma", "trailing commas removed"),
    ("enumerated Integer32", "enumerated Integer32 -> INTEGER"),
    ("capitalized SEQUENCE type", "lowercase SEQUENCE types capitalized"),
    ("renamed identifiers", "underscores renamed"),
    ("lowercased object name", "capitalized object names lowercased"),
    ("import module", "module aliases mapped"),
    ("type ", "misspelled SMI types fixed"),
    ("dropped import of builtin", "builtin imports dropped"),
    (" instead of ", "imports redirected"),
    (" FROM ", "missing standard imports added"),
)


def fixup_kind(text: str) -> str:
    for needle, label in _FIXUP_KINDS:
        if needle in text:
            return label
    return "other"


def write_reports(out_dir, root, selected, results, preexisting, dupes, skipped,
                  interrupted, args) -> dict:
    by_group: dict[str, list] = defaultdict(list)
    for r in results:
        by_group[r["group"]].append(r)

    pruned = 0
    for g in selected:
        recs = by_group.get(g, [])
        manifest = {}
        for r in sorted(recs, key=lambda x: x["module"]):
            entry = {k: v for k, v in r.items() if k not in ("group", "written", "module")}
            entry["role"] = "own"
            manifest[r["module"]] = entry
        for r in recs:
            for w in r.get("written", []):
                if w["module"] in manifest:
                    continue
                manifest[w["module"]] = {"role": "dep", "status": "compiled",
                                         "source": w["source"], "needed_by": []}
                if w["fixups"]:
                    manifest[w["module"]]["fixups"] = w["fixups"]
                if w.get("renames"):
                    manifest[w["module"]]["renames"] = w["renames"]
            for w in r.get("written", []):
                m = manifest[w["module"]]
                if m["role"] == "dep":
                    m["needed_by"].append(r["module"])
        for m in manifest.values():
            if m["role"] == "dep":
                m["needed_by"] = sorted(set(m["needed_by"]))

        d = out_dir / g
        written = {n for n, m in manifest.items()
                   if m["role"] == "dep" or m.get("status") == "compiled"}
        if not interrupted and g in preexisting:
            for stale in preexisting[g] - written:
                (d / f"{stale}.py").unlink(missing_ok=True)
                pruned += 1
        if written:
            d.mkdir(parents=True, exist_ok=True)
            (d / "_manifest.json").write_text(json.dumps(
                {"group": g, "generated": datetime.now().isoformat(),
                 "lnmsc": VERSION, "modules": manifest}, indent=1, sort_keys=True))

    stats = Counter(r["status"] for r in results)
    blocked_by = Counter()
    for r in results:
        if r["status"] == "dep_failed":
            for b in r["blockers"]:
                blocked_by[b["module"]] += 1
    root_errors = {}
    for r in results:
        for b in r.get("blockers", []):
            root_errors.setdefault(b["module"], {"stage": b["stage"], "error": b["error"],
                                                 "source": b.get("source")})
    changed = sum(1 for r in results for w in r.get("written", []) if w["changed"])

    per_group = {}
    for g in selected:
        c = Counter(r["status"] for r in by_group.get(g, []))
        per_group[g] = {"total": sum(c.values()), "compiled": c["compiled"],
                        "builtin": c["builtin"], "failed": c["failed"],
                        "dep_failed": c["dep_failed"],
                        "fixed_up": sum(1 for r in by_group.get(g, []) if r.get("fixups"))}

    kinds = Counter()
    for r in results:
        for k in {fixup_kind(f) for f in r.get("fixups", [])}:
            kinds[k] += 1
    stages = Counter(r.get("stage") for r in results if r["status"] == "failed")

    summary = {
        "timestamp": datetime.now().isoformat(),
        "lnmsc": VERSION,
        "pysmi": getattr(pysmi, "__version__", "?"),
        "source": str(root),
        "output_dir": str(out_dir),
        "interrupted": interrupted,
        "options": {"jobs": args.jobs or os.cpu_count(), "texts": not args.no_texts,
                    "fixups": not args.no_fixups, "chunk": args.chunk},
        "stats": {"total": len(results), "compiled": stats["compiled"],
                  "builtin": stats["builtin"], "failed": stats["failed"],
                  "dep_failed": stats["dep_failed"], "files_changed": changed,
                  "stale_pruned": pruned,
                  "fixed_up": sum(1 for r in results if r.get("fixups"))},
        "fixup_kinds": dict(kinds.most_common()),
        "failed_by_stage": dict(stages.most_common()),
        "elapsed_seconds": round(time.monotonic() - args._t0, 1),
        "top_blockers": [{"module": m, "blocks": n, **root_errors.get(m, {})}
                         for m, n in blocked_by.most_common(50)],
        "groups": per_group,
        "failures": sorted(
            [{k: r.get(k) for k in ("group", "module", "status", "stage", "error",
                                     "source", "blockers") if r.get(k) is not None}
             for r in results if r["status"] in ("failed", "dep_failed")],
            key=lambda x: (x["group"], x["module"])),
        "duplicate_modules": dupes,
        "skipped_files": skipped,
    }
    (out_dir / "compilation_report.json").write_text(json.dumps(summary, indent=1))
    return summary


def print_summary(summary: dict, out_dir: Path):
    s = summary["stats"]
    ok = s["compiled"] + s["builtin"]
    rate = ok / s["total"] * 100 if s["total"] else 0
    print("\n" + "=" * 72)
    print("COMPILATION SUMMARY")
    print("=" * 72)
    print(f"Modules:          {s['total']}")
    print(f"Compiled:         {s['compiled']}  (+{s['builtin']} provided by pysnmp)  {rate:.1f}%")
    print(f"Failed (own):     {s['failed']}")
    print(f"Failed (deps):    {s['dep_failed']}")
    print(f"Auto-fixed:       {s['fixed_up']}")
    print(f"Files changed:    {s['files_changed']}   stale pruned: {s['stale_pruned']}")
    if summary["top_blockers"]:
        print("\nTop blocking modules (fixing these unblocks the most):")
        for b in summary["top_blockers"][:15]:
            print(f"  {b['blocks']:5d}  {b['module']}: [{b.get('stage')}] "
                  f"{(b.get('error') or '')[:110]}")
    print(f"\nReport: {out_dir / 'compilation_report.json'}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Compile LibreNMS MIBs for PySNMP (parallel)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
SOURCE is the LibreNMS mibs/ root with --all or --vendor, otherwise a single
vendor folder (its parent is used to resolve dependencies).

Examples:
  %(prog)s librenms/mibs --all -o compiled_mibs
  %(prog)s librenms/mibs --vendor cisco,juniper -o compiled_mibs --validate
  %(prog)s librenms/mibs/cisco -o compiled_mibs -j 4
  %(prog)s librenms/mibs --all -o compiled_mibs --validate --index
  %(prog)s --index-only -o compiled_mibs
""")
    p.add_argument("source", nargs="?", help="LibreNMS mibs/ directory, or one vendor folder")
    p.add_argument("-o", "--output", required=True, help="output directory")
    p.add_argument("--all", action="store_true",
                   help=f"compile every vendor folder plus the root MIBs (as '{STANDARD_GROUP}')")
    p.add_argument("--vendor", help=f"comma-separated vendor folders ('{STANDARD_GROUP}' = root MIBs)")
    p.add_argument("-j", "--jobs", type=int, default=0, help="worker processes (default: all CPUs)")
    p.add_argument("--chunk", type=int, default=12, help="modules per work unit (default: 12)")
    p.add_argument("--validate", action="store_true", help="load every compiled module with PySNMP afterwards")
    p.add_argument("--index", action="store_true",
                   help="build OUT/symbols.db (MIB::name -> OID, type, enums) afterwards")
    p.add_argument("--index-only", action="store_true",
                   help="only (re)build OUT/symbols.db from an existing output directory")
    p.add_argument("--no-texts", action="store_true",
                   help="omit DESCRIPTION/REFERENCE texts (smaller, faster to load)")
    p.add_argument("--no-fixups", action="store_true",
                   help="do not auto-import standard SMI symbols that a MIB uses but never imports")
    p.add_argument("--overrides", default=str(DEFAULT_OVERRIDES),
                   help="directory of replacement MIB sources that win over the tree (default: ./overrides)")
    p.add_argument("--keep-stale", action="store_true",
                   help="keep .py files from earlier runs that this run did not produce")
    p.add_argument("--strict", action="store_true", help="exit 1 if any module failed")
    p.add_argument("--offline", action="store_true", help=argparse.SUPPRESS)  # always offline now
    p.add_argument("-v", "--verbose", action="store_true", help="print every module, not just failures")
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = p.parse_args(argv)
    if args.chunk < 1:
        p.error("--chunk must be >= 1")
    if args.index_only:
        build_symbol_index(Path(args.output), args.jobs or os.cpu_count() or 1)
        return 0
    if not args.source:
        p.error("source is required (unless --index-only)")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())