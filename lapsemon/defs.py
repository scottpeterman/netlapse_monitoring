#!/usr/bin/env python3
"""
lapsemon.defs - load LibreNMS OS definitions (detection + discovery YAML).

The definitions are vendored under lapsemon/definitions (see UPSTREAM.md there).
The detection logic is a port of LibreNMS\\Modules\\Core::detectOS /
checkDiscovery and LibreNMS\\Util\\Compare (GPL-3.0-or-later).

    from lapsemon.defs import DefinitionStore
    store = DefinitionStore.load()                       # bundled definitions
    store = DefinitionStore.load("librenms")             # a checkout, a definitions dir, or a cache .json
    os_name = store.detect(sys_descr, sys_object_id)     # fast rules only
    os_name = store.detect(sys_descr, sys_object_id, probe=my_snmp)   # plus snmpget/snmpwalk rules
    disc = store.discovery("junos")
    disc.tables()      # OIDs/tables the discovery definitions walk
    disc.symbols()     # every MIB::object referenced, for numeric pre-resolution
    for item in disc.sensors: ...
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Protocol

import yaml

__all__ = [
    "BUNDLED_DEFINITIONS", "DefinitionStore", "OsDef", "Discovery", "DiscoveryItem", "SnmpProbe",
    "compare_values", "php_regex", "render_template", "template_refs",
]

BUNDLED_DEFINITIONS = Path(__file__).resolve().parent / "definitions"

GENERIC_OS = ("airos", "freebsd", "linux")      # checked last, as upstream
FALLBACK_OS = "generic"


# --------------------------------------------------------------------------
# YAML 1.2 loader
#
# LibreNMS parses these files with Symfony YAML (YAML 1.2). PyYAML is YAML 1.1,
# where bare on/off/yes/no are booleans and 1:30 is the integer 90. State
# definitions use those words as labels, so resolve scalars the 1.2 way.
# --------------------------------------------------------------------------

_BaseLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _Yaml12Loader(_BaseLoader):
    pass


_Yaml12Loader.yaml_implicit_resolvers = {}
_Yaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))
_Yaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""])
_Yaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:int", re.compile(r"^(?:[-+]?(?:0|[1-9][0-9]*)|0o[0-7]+|0x[0-9a-fA-F]+)$"), list("-+0123456789"))
_Yaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"),
    list("-+0123456789."))
_Yaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:merge", re.compile(r"^(?:<<)$"), ["<"])


def _load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.load(fh, Loader=_Yaml12Loader)


# --------------------------------------------------------------------------
# PHP (PCRE) regex -> Python re
# --------------------------------------------------------------------------

_PCRE_FLAGS = {"i": re.I, "m": re.M, "s": re.S, "x": re.X, "u": 0, "D": 0}
_BRACKET_DELIMS = {"(": ")", "{": "}", "[": "]", "<": ">"}
_POSIX_CLASSES = {
    "[:alnum:]": "a-zA-Z0-9", "[:alpha:]": "a-zA-Z", "[:digit:]": "0-9", "[:xdigit:]": "0-9A-Fa-f",
    "[:upper:]": "A-Z", "[:lower:]": "a-z", "[:space:]": r"\s", "[:blank:]": r" \t",
    "[:punct:]": r"!-/:-@\[-`{-~", "[:word:]": r"\w",
}


def php_regex(pattern: str) -> re.Pattern:
    """Compile a PHP preg pattern ('/body/flags') as a Python regex. Use .search()."""
    pattern = pattern.strip()
    if len(pattern) < 2:
        raise ValueError(f"not a delimited PHP regex: {pattern!r}")
    delim = pattern[0]
    if delim.isalnum() or delim == "\\" or delim.isspace():
        raise ValueError(f"not a delimited PHP regex: {pattern!r}")
    closing = _BRACKET_DELIMS.get(delim, delim)
    end = pattern.rfind(closing)
    if end <= 0:
        raise ValueError(f"unterminated PHP regex: {pattern!r}")
    body, mods = pattern[1:end], pattern[end + 1:]

    flags = 0
    for m in mods:
        if m not in _PCRE_FLAGS:
            raise ValueError(f"unsupported PCRE modifier {m!r} in {pattern!r}")
        flags |= _PCRE_FLAGS[m]

    # named groups: (?<name>...) -> (?P<name>...); leave lookbehinds (?<= (?<! alone
    body = re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", body)
    body = re.sub(r"\(\?'([A-Za-z_]\w*)'", r"(?P<\1>", body)
    body = re.sub(r"\\k<([A-Za-z_]\w*)>", r"(?P=\1)", body)
    body = re.sub(r"\\k\{([A-Za-z_]\w*)\}", r"(?P=\1)", body)
    for posix, repl in _POSIX_CLASSES.items():
        body = body.replace(posix, repl)
    body = body.replace(r"\h", r"[ \t]").replace(r"\R", r"(?:\r\n|\n|\r)")
    if closing != delim:
        pass
    elif delim not in r".^$*+?()[]{}|\-":
        body = body.replace("\\" + delim, delim)
    return re.compile(body, flags)


def _is_match(patterns: Any, value: Any) -> bool:
    """Port of Illuminate Str::isMatch: any pattern matches."""
    value = "" if value is None else str(value)
    if isinstance(patterns, (str, re.Pattern)):
        patterns = [patterns]
    for p in patterns or []:
        rx = p if isinstance(p, re.Pattern) else php_regex(str(p))
        if rx.search(value):
            return True
    return False


# --------------------------------------------------------------------------
# Compare::values
# --------------------------------------------------------------------------

def _is_numeric(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            float(v.strip())
            return v.strip() != ""
        except ValueError:
            return False
    return False


def _cast(v: Any) -> Any:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    if isinstance(v, str) and _is_numeric(v):
        s = v.strip()
        try:
            return int(s)
        except ValueError:
            return float(s)
    return v


def _loose_eq(a: Any, b: Any) -> bool:
    if isinstance(b, (list, tuple, dict)) or isinstance(a, (list, tuple, dict)):
        return a == b
    if _is_numeric(a) and _is_numeric(b):
        return float(a) == float(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return _truthy(a) == _truthy(b)
    if a is None or b is None:
        return (a or "") == (b or "") or (a in (None, 0, "0", "") and b in (None, 0, "0", "") and not (a == "0" or b == "0"))
    return str(a) == str(b)


def _truthy(v: Any) -> bool:
    return v not in (None, False, 0, 0.0, "", "0", [], {})


def _order(a: Any, b: Any) -> int:
    if _is_numeric(a) and _is_numeric(b):
        x, y = float(a), float(b)
    else:
        x, y = ("" if a is None else str(a)), ("" if b is None else str(b))
    return (x > y) - (x < y)


def _str_any(a: Any, b: Any, fn: Callable[[str, str], bool]) -> bool:
    a = "" if a is None else str(a)
    needles = b if isinstance(b, (list, tuple)) else [b]
    return any(n not in (None, "") and fn(a, str(n)) for n in needles)


def compare_values(a: Any, b: Any, op: str = "=") -> bool:
    """Port of LibreNMS\\Util\\Compare::values."""
    if op in ("=", "!=", "==", "!==", ">=", "<=", ">", "<"):
        if _is_numeric(a) or _is_numeric(b):
            a = _cast(a)
            b = b if isinstance(b, (list, tuple, dict)) else _cast(b)
    if op == "=":
        return _loose_eq(a, b)
    if op == "!=":
        return not _loose_eq(a, b)
    if op == "==":
        return type(a) is type(b) and a == b
    if op == "!==":
        return not (type(a) is type(b) and a == b)
    if op == ">=":
        return _order(a, b) >= 0
    if op == "<=":
        return _order(a, b) <= 0
    if op == ">":
        return _order(a, b) > 0
    if op == "<":
        return _order(a, b) < 0
    if op == "contains":
        return _str_any(a, b, lambda s, n: n in s)
    if op == "not_contains":
        return not _str_any(a, b, lambda s, n: n in s)
    if op == "starts":
        return _str_any(a, b, str.startswith)
    if op == "not_starts":
        return not _str_any(a, b, str.startswith)
    if op == "ends":
        return _str_any(a, b, str.endswith)
    if op == "not_ends":
        return not _str_any(a, b, str.endswith)
    if op == "regex":
        return _is_match(b, a)
    if op == "not_regex":
        return not _is_match(b, a)
    if op == "in_array":
        return any(_loose_eq(a, x) for x in (b or []))
    if op == "not_in_array":
        return not any(_loose_eq(a, x) for x in (b or []))
    if op == "exists":
        return (a is not None) == _truthy(b)
    return False


# --------------------------------------------------------------------------
# Templates: '{{ $index }}', '{{ MIB::object }}', '{{ MIB::object:0-1 }}'
# --------------------------------------------------------------------------

_TEMPLATE_RE = re.compile(r"\{\{ \$?([a-zA-Z0-9\-_.:]+)(\|[^}]+)? \}\}")
_SYMBOL_RE = re.compile(r"\b[A-Za-z][\w-]+::[A-Za-z][\w-]*")


def template_refs(template: Any) -> list:
    """Names referenced by a definition template, in order, without the leading $."""
    if not isinstance(template, str):
        return []
    return [m.group(1) for m in _TEMPLATE_RE.finditer(template)]


def render_template(
    template: str,
    index: str,
    count: int = 1,
    resolver: Optional[Callable[[str], Optional[str]]] = None,
    filters: Optional[dict] = None,
) -> str:
    """
    Render a definition template for one table row.

    Built in: index, count, subindex0..N (dot-split index). Every other name
    (walked column values, 'MIB::object:0-1' sub-index lookups, index_string)
    goes to resolver(name); None renders as ''. A '|filter(...)' suffix is
    passed to filters[name](value, raw_args) and raises if there is no handler.
    """
    index = str(index)
    variables = {"index": index, "count": str(count)}
    for pos, sub in enumerate(index.split(".")):
        variables[f"subindex{pos}"] = sub

    def repl(m: re.Match) -> str:
        name, chain = m.group(1), m.group(2)
        value = variables.get(name)
        if value is None and resolver is not None:
            value = resolver(name)
        value = "" if value is None else str(value)
        if chain:
            for fm in re.finditer(r"([a-zA-Z_][a-zA-Z0-9_]*)(?:\(([^)]*)\))?", chain.strip("|")):
                fname, fargs = fm.group(1), fm.group(2) or ""
                if not filters or fname not in filters:
                    raise ValueError(f"template filter {fname!r} has no handler: {template!r}")
                value = str(filters[fname](value, fargs))
        return value

    return _TEMPLATE_RE.sub(repl, template)


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------

class SnmpProbe(Protocol):
    """What detect() needs for snmpget / snmpwalk rules. OIDs may be numeric or MIB::name.

    lapsemon.snmp.Probe implements it over any SnmpTransport.
    """

    def get(self, oid: str, mib_dir: Optional[str], options: Optional[str]) -> Optional[str]: ...

    def walk(self, oid: str, mib_dir: Optional[str], options: Optional[str]) -> Iterable[str]: ...


def _as_list(v: Any) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


@dataclass
class OsDef:
    name: str                       # file stem; the key LibreNMS uses
    raw: dict
    rules: list = field(default_factory=list)       # list of [(key, negate, value)], one list per discovery item
    slow: bool = False              # has snmpget/snmpwalk rules; evaluated after all fast OSes

    @property
    def text(self) -> str:
        return str(self.raw.get("text", self.name))

    @property
    def type(self) -> Optional[str]:
        return self.raw.get("type")

    @property
    def group(self) -> Optional[str]:
        return self.raw.get("group")

    @property
    def mib_dir(self) -> Optional[str]:
        v = self.raw.get("mib_dir")
        return ",".join(v) if isinstance(v, list) else v

    def module_enabled(self, kind: str, module: str, default: bool) -> bool:
        """kind: 'discovery' or 'poller'. Per-OS override of a module's default state."""
        return bool((self.raw.get(f"{kind}_modules") or {}).get(module, default))


def _compile_rules(os_name: str, raw: dict, problems: list) -> tuple:
    compiled, slow = [], False
    for n, item in enumerate(raw.get("discovery") or []):
        if not isinstance(item, dict):
            problems.append(f"{os_name}: discovery[{n}] is not a mapping")
            continue
        if "snmpget" in item or "snmpwalk" in item:
            slow = True
        conds = []
        for key, value in item.items():
            negate = str(key).endswith("_except")
            base = str(key)[:-7] if negate else str(key)
            if base in ("sysObjectID", "sysDescr"):
                value = [str(v) for v in _as_list(value)]
            elif base in ("sysDescr_regex", "sysObjectID_regex"):
                pats = []
                for p in _as_list(value):
                    try:
                        pats.append(php_regex(str(p)))
                    except (ValueError, re.error) as exc:
                        problems.append(f"{os_name}: {key} {p!r}: {exc}")
                value = pats
            elif base in ("snmpget", "snmpwalk"):
                if not isinstance(value, dict) or "oid" not in value or "value" not in value:
                    problems.append(f"{os_name}: {key} needs oid and value")
                    continue
                if value.get("op", "contains") in ("regex", "not_regex"):
                    for p in _as_list(value["value"]):
                        try:
                            php_regex(str(p))
                        except (ValueError, re.error) as exc:
                            problems.append(f"{os_name}: {key} regex {p!r}: {exc}")
            else:
                problems.append(f"{os_name}: unknown detection key {key!r}")
                continue
            conds.append((base, negate, value))
        compiled.append(conds)
    return compiled, slow


def _check_item(conds: list, sys_descr: str, sys_object_id: str, probe: Optional[SnmpProbe], mib_dir: Optional[str]) -> bool:
    """Port of Core::checkDiscovery: every condition in the item must hold."""
    for base, negate, value in conds:
        if base == "sysObjectID":
            matched = any(v != "" and sys_object_id.startswith(v) for v in value)
        elif base == "sysDescr":
            matched = any(v != "" and v in sys_descr for v in value)
        elif base == "sysDescr_regex":
            matched = any(rx.search(sys_descr) for rx in value)
        elif base == "sysObjectID_regex":
            matched = any(rx.search(sys_object_id) for rx in value)
        elif base == "snmpget":
            if probe is None:
                return False
            got = probe.get(value["oid"], value.get("mib_dir") or mib_dir, value.get("options"))
            matched = compare_values(got, value["value"], value.get("op", "contains"))
        elif base == "snmpwalk":
            if probe is None:
                return False
            op = value.get("op", "contains")
            walked = probe.walk(value["oid"], value.get("mib_dir") or mib_dir, value.get("options"))
            matched = any(compare_values(v, value["value"], op) for v in walked)
        else:
            continue
        if matched == negate:
            return False
    return True


# --------------------------------------------------------------------------
# Discovery definitions
# --------------------------------------------------------------------------

@dataclass
class DiscoveryItem:
    module: str                     # sensors | processors | mempools | storage
    sensor_class: Optional[str]     # temperature, state, dbm, ... (sensors only)
    data: dict                      # the YAML entry, untouched
    options: dict = field(default_factory=dict)     # the group's options block (sensors)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    @property
    def oids(self) -> list:
        """Table(s) this entry walks."""
        return [str(o) for o in _as_list(self.data.get("oid"))]

    @property
    def skip_values(self) -> list:
        """Group-level skip_values overlaid by the entry's (array_replace semantics)."""
        base = _as_list(self.options.get("skip_values"))
        own = _as_list(self.data.get("skip_values"))
        return own + base[len(own):]

    def refs(self) -> list:
        """Template variable names used by any field of this entry."""
        out = []
        for v in self.data.values():
            for name in template_refs(v):
                if name not in out:
                    out.append(name)
        return out


@dataclass
class Discovery:
    os: str
    raw: dict

    @property
    def modules(self) -> dict:
        return self.raw.get("modules") or {}

    @property
    def os_fields(self) -> dict:
        """The 'os' module: version/hardware/serial OIDs and sysDescr_regex."""
        return self.modules.get("os") or {}

    def os_regexes(self) -> list:
        return [php_regex(str(p)) for p in _as_list(self.os_fields.get("sysDescr_regex"))]

    @property
    def sensors(self) -> list:
        out = []
        for cls, block in (self.modules.get("sensors") or {}).items():
            if cls == "additional_oids" or not isinstance(block, dict):
                continue
            opts = block.get("options") or {}
            for entry in block.get("data") or []:
                out.append(DiscoveryItem("sensors", cls, entry, opts))
        return out

    def _plain(self, module: str) -> list:
        block = self.modules.get(module) or {}
        return [DiscoveryItem(module, None, e) for e in (block.get("data") or [])]

    @property
    def processors(self) -> list:
        return self._plain("processors")

    @property
    def mempools(self) -> list:
        return self._plain("mempools")

    @property
    def storage(self) -> list:
        return self._plain("storage")

    def items(self) -> list:
        return self.sensors + self.processors + self.mempools + self.storage

    def additional_oids(self, module: str) -> list:
        """Extra tables pre-fetched so templates and skip_values can use them."""
        block = self.modules.get(module) or {}
        out = []
        add = block.get("additional_oids") or {}
        for o in _as_list(add.get("oids")):
            out.append(str(o))
        for entry in add.get("data") or []:
            out.extend(str(o) for o in _as_list(entry.get("oid")))
        return out

    def tables(self) -> list:
        """Every OID/table the definitions walk, in definition order, de-duplicated."""
        seen, out = set(), []
        for module in ("sensors", "processors", "mempools", "storage"):
            for o in self.additional_oids(module):
                if o not in seen:
                    seen.add(o)
                    out.append(o)
        for item in self.items():
            for o in item.oids:
                if o not in seen:
                    seen.add(o)
                    out.append(o)
        return out

    def symbols(self) -> list:
        """Every MIB::object named anywhere in the file, sorted."""
        found = set()

        def walk(node: Any) -> None:
            if isinstance(node, str):
                found.update(_SYMBOL_RE.findall(node))
            elif isinstance(node, dict):
                for v in node.values():
                    walk(v)
            elif isinstance(node, (list, tuple)):
                for v in node:
                    walk(v)

        walk(self.raw)
        return sorted(found)


_REQUIRED = {
    "sensors": ("oid", "num_oid", "descr"),
    "processors": ("oid", "num_oid"),
}


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

def _find_dirs(root: Path) -> tuple:
    """Return (detection_dir, discovery_dir) for a checkout or a definitions dir."""
    candidates = [
        (root / "resources/definitions/os_detection", root / "resources/definitions/os_discovery"),
        (root / "os_detection", root / "os_discovery"),
        (root / "includes/definitions", root / "includes/definitions/discovery"),      # pre-2025 layout
    ]
    for det, disc in candidates:
        if det.is_dir() and any(det.glob("*.yaml")):
            return det, disc
    raise FileNotFoundError(f"no LibreNMS OS definitions under {root}")


class DefinitionStore:
    def __init__(self, detection: dict, discovery: dict, source: str = ""):
        self.source = source
        self.problems: list = []
        self.os: dict = {}
        # glob() order upstream: sorted by file NAME, extension included. First match wins,
        # so order matters: '-' (0x2D) sorts before '.' (0x2E), so 'datacom-dmos.yaml'
        # comes before 'datacom.yaml' and the more specific OS is tried first.
        for name in sorted(detection, key=lambda n: n + ".yaml"):
            raw = detection[name] or {}
            rules, slow = _compile_rules(name, raw, self.problems)
            self.os[name] = OsDef(name=name, raw=raw, rules=rules, slow=slow)
        self._discovery = {name: Discovery(name, raw or {}) for name, raw in discovery.items()}

    # ---- loading ----

    @classmethod
    def load(cls, path: "str | Path | None" = None) -> "DefinitionStore":
        """Load from path, or from the definitions bundled with the package."""
        path = Path(path) if path is not None else BUNDLED_DEFINITIONS
        if path.is_file() and path.suffix == ".json":
            blob = json.loads(path.read_text(encoding="utf-8"))
            return cls(blob["detection"], blob["discovery"], source=str(path))
        det_dir, disc_dir = _find_dirs(path)
        detection = {p.stem: _load_yaml(p) for p in sorted(det_dir.glob("*.yaml"))}
        discovery = {p.stem: _load_yaml(p) for p in sorted(disc_dir.glob("*.yaml"))} if disc_dir.is_dir() else {}
        return cls(detection, discovery, source=str(path))

    def dump_cache(self, path: "str | Path") -> None:
        """One JSON file that load() reads back without PyYAML parsing cost."""
        blob = {
            "detection": {n: o.raw for n, o in self.os.items()},
            "discovery": {n: d.raw for n, d in self._discovery.items()},
        }
        Path(path).write_text(json.dumps(blob, separators=(",", ":")), encoding="utf-8")

    # ---- lookup ----

    def get(self, os_name: str) -> OsDef:
        return self.os[os_name]

    def discovery(self, os_name: str) -> Discovery:
        """Discovery definitions for an OS; empty if the OS has no discovery file."""
        return self._discovery.get(os_name) or Discovery(os_name, {})

    def has_discovery(self, os_name: str) -> bool:
        return os_name in self._discovery

    # ---- detection ----

    def detect(self, sys_descr: Optional[str], sys_object_id: Optional[str], probe: Optional[SnmpProbe] = None) -> str:
        """
        Port of Core::detectOS. Order: fast OSes by name, then OSes with
        snmpget/snmpwalk rules, then airos/freebsd/linux, else 'generic'.
        Without a probe, snmpget/snmpwalk conditions never match.
        """
        descr = sys_descr or ""
        oid = sys_object_id or ""
        if oid and not oid.startswith("."):
            oid = "." + oid

        deferred = []
        for name, od in self.os.items():
            if not od.rules or name in GENERIC_OS:
                continue
            if od.slow:
                deferred.append(od)
                continue
            if any(_check_item(c, descr, oid, probe, od.mib_dir) for c in od.rules):
                return name
        for od in deferred:
            if any(_check_item(c, descr, oid, probe, od.mib_dir) for c in od.rules):
                return od.name
        for name in GENERIC_OS:
            od = self.os.get(name)
            if od and any(_check_item(c, descr, oid, probe, od.mib_dir) for c in od.rules):
                return name
        return FALLBACK_OS

    # ---- validation ----

    def validate(self) -> list:
        """Problems found: bad regexes, missing required keys, orphan discovery files."""
        problems = list(self.problems)
        for name, disc in sorted(self._discovery.items()):
            if name not in self.os:
                problems.append(f"{name}: discovery file without a detection file")
            if not isinstance(disc.raw.get("modules"), dict):
                problems.append(f"{name}: discovery file has no modules mapping")
                continue
            try:
                disc.os_regexes()
            except (ValueError, re.error) as exc:
                problems.append(f"{name}: modules.os.sysDescr_regex: {exc}")
            for item in disc.items():
                for key in _REQUIRED.get(item.module, ()):
                    if key not in item.data:
                        where = f"{item.module}.{item.sensor_class}" if item.sensor_class else item.module
                        problems.append(f"{name}: {where} entry {item.get('oid')!r} missing {key}")
                if item.module == "sensors" and item.sensor_class == "state" and "states" not in item.data and "state_name" not in item.data:
                    problems.append(f"{name}: sensors.state entry {item.get('oid')!r} has no states")
        return problems

    def stats(self) -> dict:
        items = [i for d in self._discovery.values() for i in d.items()]
        by_module: dict = {}
        for i in items:
            by_module[i.module] = by_module.get(i.module, 0) + 1
        return {
            "source": self.source,
            "os": len(self.os),
            "os_with_detection_rules": sum(1 for o in self.os.values() if o.rules),
            "os_slow_detection": sum(1 for o in self.os.values() if o.slow),
            "os_with_discovery": len(self._discovery),
            "discovery_entries": by_module,
            "sensor_classes": len({i.sensor_class for i in items if i.sensor_class}),
            "distinct_symbols": len({s for d in self._discovery.values() for s in d.symbols()}),
        }
