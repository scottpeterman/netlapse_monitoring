#!/usr/bin/env python3
"""
lapsemon.yamldisc - the shared machinery of LibreNMS YAML discovery.

Ports, from LibreNMS at the pinned commit:

    SimpleTemplate              app/View/SimpleTemplate.php (with its filters)
    YamlDiscovery helpers       LibreNMS/Device/YamlDiscovery.php
                                (getValueFromData, replaceValues, canSkipItem)
    walkAll / references        LibreNMS/Discovery/YamlDiscoveryDefinition.php
    PHP value semantics         is_numeric, (int), loose ==, round

Walked data has LibreNMS's shape: {oid as written: {index: {printed name: value}}}.
"""

from __future__ import annotations

import html
import json
import math
import re
import urllib.parse
from typing import Any, Callable, Iterable, Optional

from .defs import compare_values
from .netsnmp import Options, walk_by_index

__all__ = ["php_is_numeric", "php_int", "php_float", "php_div", "php_round", "php_empty",
           "number_cast", "simple_template", "get_value_from_data", "replace_values",
           "can_skip_item", "walk_all", "walk_oid", "references"]

_NUM_RE = re.compile(r"^[ \t\n\r\v\f]*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?[ \t\n\r\v\f]*$")


# ---------------------------------------------------------------------------
# PHP semantics
# ---------------------------------------------------------------------------

def php_is_numeric(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    return isinstance(v, str) and bool(_NUM_RE.match(v))


def php_float(v: Any) -> float:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.match(r"^[ \t\n\r\v\f]*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", str(v or ""))
    return float(m.group(0)) if m else 0.0


def php_int(v: Any) -> int:
    """(int) cast: leading number, truncated toward zero; 0 when there is none."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    f = php_float(v)
    return int(f) if math.isfinite(f) else 0


def php_num(v: Any) -> "int | float":
    """A numeric value as PHP arithmetic sees it: int when it is an integer string."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    s = str(v).strip()
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    return php_float(s)


def php_div(a: "int | float", b: "int | float") -> "int | float":
    """PHP '/': an int when both are ints and it divides exactly."""
    if isinstance(a, int) and isinstance(b, int) and b != 0 and a % b == 0:
        return a // b
    return a / b


def php_round(v: float, precision: int = 0) -> float:
    """PHP round(): half away from zero, on the shortest decimal form of v."""
    from decimal import ROUND_HALF_UP, Decimal
    q = Decimal(1).scaleb(-precision)
    return float(Decimal(repr(float(v))).quantize(q, rounding=ROUND_HALF_UP))


def php_empty(v: Any) -> bool:
    return v is None or v is False or v == 0 and not isinstance(v, str) or v in ("", "0") or v == [] or v == {}


def number_cast(v: Any) -> "int | float":
    """LibreNMS\\Util\\Number::cast."""
    if not php_is_numeric(v):
        m = re.match(r"^\s*-?\d+(\.\d+)?", "" if v is None else str(v))
        if not m:
            return 0
        v = m.group(0)
    f = php_float(v)
    i = int(f) if math.isfinite(f) else 0
    return i if f == i else f


def _stringable(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def _php_str(v: Any) -> str:
    if v is None or v is False:
        return ""
    if v is True:
        return "1"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    return str(v)


# ---------------------------------------------------------------------------
# SimpleTemplate
# ---------------------------------------------------------------------------

_TEMPLATE_RE = re.compile(r"{{ \$?([a-zA-Z0-9\-_.:]+)(\|[^}]+)? }}")
_FILTER_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)(?:\(([^)]*)\))?")


def _parse_args(s: str) -> list:
    args, cur, quote, depth = [], "", None, 0
    for ch in s:
        if quote:
            if ch == quote:
                quote = None
            cur += ch
            continue
        if ch in "\"'":
            quote = ch
            cur += ch
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            args.append(_arg_value(cur))
            cur = ""
            continue
        cur += ch
    if cur.strip() != "":
        args.append(_arg_value(cur))
    return args


def _arg_value(v: str) -> Any:
    v = v.strip()
    if len(v) >= 2 and v[0] == "'" and v[-1] == "'":
        return v[1:-1]
    try:
        return json.loads(v)
    except ValueError:
        return v


def _filter(value: str, name: str, args: list) -> str:
    if name == "trim":
        return value.strip(str(args[0])) if args else value.strip(" \t\n\r\0\x0b")
    if name == "upper":
        return value.upper()
    if name == "lower":
        return value.lower()
    if name == "title":
        return " ".join(w[:1].upper() + w[1:] for w in value.lower().split(" "))
    if name == "capitalize":
        v = value.lower()
        return v[:1].upper() + v[1:]
    if name == "length":
        return str(len(value.encode()))
    if name == "replace":
        return value.replace(_php_str(args[0]), _php_str(args[1])) if len(args) >= 2 else value
    if name == "slice":
        start = php_int(args[0]) if args else 0
        if len(args) < 2 or args[1] is None:
            return value[start:] or value
        length = php_int(args[1])
        out = value[start:start + length] if length >= 0 else value[start:length]
        return out or value
    if name == "pad":
        width = php_int(args[0]) if args else 0
        fill = _php_str(args[1]) if len(args) > 1 else " "
        side = args[2] if len(args) > 2 else "left"
        if len(value) >= width or not fill:
            return value
        need = width - len(value)
        if side == "right":
            return value + (fill * need)[:need]
        if side == "both":
            left = need // 2
            return (fill * left)[:left] + value + (fill * (need - left))[:need - left]
        return (fill * need)[:need] + value
    if name == "escape":
        strategy = args[0] if args else "html"
        if strategy == "js":
            return json.dumps(value, ensure_ascii=False)
        if strategy == "url":
            return urllib.parse.quote_plus(value)
        if strategy == "css":
            return re.sub(r"[^a-zA-Z0-9\-_]", lambda m: "\\" + m.group(0), value)
        return html.escape(value, quote=True).replace("&#x27;", "&#039;")
    if name == "url_encode":
        return urllib.parse.quote_plus(value)
    if name == "number_format":
        dec = php_int(args[0]) if args else 0
        point = _php_str(args[1]) if len(args) > 1 else "."
        sep = _php_str(args[2]) if len(args) > 2 else ","
        s = f"{php_round(php_float(value), dec):,.{dec}f}"
        return s.replace(",", "\0").replace(".", point).replace("\0", sep)
    if name == "json_encode":
        return json.dumps(value, ensure_ascii=False).replace("\\/", "/")
    if name == "default":
        return _php_str(args[0]) if value == "" and args else value
    if name == "abs":
        return _php_str(abs(php_float(value)))
    if name == "round":
        return _php_str(php_round(php_float(value), php_int(args[0]) if args else 0))
    return value      # unknown filters, striptags, nl2br, date: value unchanged (not used by sensors)


def simple_template(template: str, variables: Optional[dict] = None, keep_empty: bool = False,
                    callback: Optional[Callable[[re.Match], str]] = None) -> str:
    variables = variables or {}

    def repl(m: re.Match) -> str:
        if callback is not None:
            return callback(m)
        name = m.group(1)
        if name in variables:
            value = variables[name]
        else:
            value = m.group(0) if keep_empty else ""
        if not _stringable(value):
            return ""
        value = _php_str(value)
        if m.group(2):
            for fm in _FILTER_RE.finditer(m.group(2).strip("|")):
                value = _filter(value, fm.group(1), _parse_args(fm.group(2)) if fm.group(2) else [])
        return value

    return _TEMPLATE_RE.sub(repl, str(template))


# ---------------------------------------------------------------------------
# YamlDiscovery
# ---------------------------------------------------------------------------

def _index_is_zero(index: Any) -> bool:
    # PHP 8 '$index == 0': numeric strings compare as numbers
    return php_is_numeric(index) and php_float(index) == 0


def get_value_from_data(name: Any, index: Any, discovery_data: dict, pre: dict, default: Any = None) -> Any:
    index = _php_str(index)
    if isinstance(name, str) and discovery_data.get(name) is not None and not isinstance(discovery_data.get(name), (list, dict)):
        name = discovery_data[name]
    name = _php_str(name) if not isinstance(name, str) else name
    oid = discovery_data.get("oid")
    if isinstance(oid, str):
        row = (pre.get(oid) or {}).get(index)
        if isinstance(row, dict) and row.get(name) is not None:
            return row[name]
    if _index_is_zero(index) and name.endswith(".0") and not re.fullmatch(r"[.\d]+", name):
        name = name[:-2]
    row = pre.get(index)
    if isinstance(row, dict) and row.get(name) is not None:
        return row[name]
    m = re.match(r"^(.+):(\d+)(?:-(\d+))?$", name)
    if m:
        name = m.group(1)
        subs = index.split(".")
        a = int(m.group(2))
        if m.group(3) is not None:
            b = int(m.group(3))
            index = ".".join(subs[a:a + b - a + 1])
        else:
            index = subs[a] if a < len(subs) else ""
    if name in pre and not php_is_numeric(name):
        table = pre[name]
        if isinstance(table, dict):
            row = table.get(index)
            if isinstance(row, dict) and row.get(name) is not None:
                return row[name]
            if row is not None:
                return row
            if len(table) == 1 and not isinstance(next(iter(table.values())), dict):
                return next(iter(table.values()))
        elif table is not None:
            return table
    if "::" in name:
        for table in pre.values():
            if isinstance(table, dict):
                row = table.get(index)
                if isinstance(row, dict) and row.get(name) is not None:
                    return row[name]
    return default


def replace_values(name: str, index: Any, count: int, definition: dict, pre: dict) -> Any:
    value = get_value_from_data(name, index, definition, pre)
    if value is not None:
        return value
    index = _php_str(index)
    variables = {"index": index, "count": count}
    for pos, sub in enumerate(index.split(".")):
        variables[f"subindex{pos}"] = sub
    oid = definition.get("oid")
    if isinstance(oid, str):
        row = (pre.get(oid) or {}).get(index)
        if isinstance(row, dict):
            variables.update(row)
    first = simple_template(_php_str(definition.get(name, "")), variables, keep_empty=True)

    def lookup(m: re.Match) -> str:
        var = m.group(1)
        if var.startswith("index_string"):
            fmt = var[12:] if ":" in var else "s"
            return string_from_oid(index, fmt.lstrip(":"))
        found = get_value_from_data(var, index, definition, pre)
        if found is None:
            if var.startswith("InetAddress_"):
                parts = var.split("_")
                if len(parts) == 2:
                    return ip_from_hex(get_value_from_data(parts[1], index, definition, pre))
            return ""
        return _php_str(found)

    return simple_template(first, callback=lookup)


def string_from_oid(oid: str, fmt: str = "s") -> str:
    """Oid::stringFromOid."""
    parts = oid.split(".")
    off = 0
    for i, t in enumerate(fmt):
        if off >= len(parts):
            return ""
        if t == "n":
            off += 1
        elif t == "s":
            length = php_int(parts[off])
            off += 1
            if i == len(fmt) - 1:
                if off + length > len(parts):
                    return ""
                return bytes(php_int(p) & 0xFF for p in parts[off:off + length]).decode("latin-1")
            off += length
    return ""


def ip_from_hex(hexstr: Any) -> str:
    """IP::fromHexString for the InetAddress_ template helper."""
    h = re.sub(r"[^0-9a-fA-F]", "", _php_str(hexstr))
    try:
        raw = bytes.fromhex(h)
    except ValueError:
        return ""
    import ipaddress
    if len(raw) == 4:
        return str(ipaddress.IPv4Address(raw))
    if len(raw) == 16:
        return str(ipaddress.IPv6Address(raw))
    return ""


def _replace_list(base: Any, own: Any) -> list:
    """array_replace on two lists (or scalars)."""
    base = list(base) if isinstance(base, (list, tuple)) else ([] if base is None else [base])
    own = list(own) if isinstance(own, (list, tuple)) else ([] if own is None else [own])
    return own + base[len(own):]


def _php_loose_eq(a: Any, b: Any) -> bool:
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a == b
    if a is None or b is None:
        return php_empty(a) and php_empty(b) if not (isinstance(a, str) or isinstance(b, str)) else _php_str(a) == _php_str(b)
    if php_is_numeric(a) and php_is_numeric(b):
        return php_float(a) == php_float(b)
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return _php_str(a) == _php_str(b)
    return str(a) == str(b)


def _php_lt(a: Any, b: Any) -> bool:
    if php_is_numeric(a) and php_is_numeric(b):
        return php_float(a) < php_float(b)
    if a is None:
        return bool(b) and not php_empty(b)
    return _php_str(a) < _php_str(b)


def can_skip_item(value: Any, index: Any, item: dict, group_options: dict, pre: dict,
                  device: Optional[dict] = None) -> bool:
    for skip in _replace_list(group_options.get("skip_values"), item.get("skip_values")):
        if isinstance(skip, dict) and pre:
            op = skip.get("op", "!=")
            if "device" in skip:
                tmp = (device or {}).get(skip["device"])
            elif skip.get("oid") == "index":
                tmp = index
            else:
                tmp = get_value_from_data(skip.get("oid"), index, item, pre)
                if "." in _php_str(skip.get("oid")):
                    so, target = _php_str(skip["oid"]).split(".", 1)
                    tmp = get_value_from_data(so, target, item, pre)
            if compare_values(tmp, skip.get("value"), op):
                return True
        if not isinstance(skip, dict) and _php_loose_eq(value, skip):
            return True
    for lim in _replace_list(group_options.get("skip_value_lt"), item.get("skip_value_lt")):
        if _php_lt(value, lim):
            return True
    for lim in _replace_list(group_options.get("skip_value_gt"), item.get("skip_value_gt")):
        if _php_lt(lim, value):
            return True
    return False


# ---------------------------------------------------------------------------
# walkAll
# ---------------------------------------------------------------------------

def walk_oid(walked: dict, probe, oid: str, item: dict, groups: list) -> None:
    if oid in walked:
        return
    if "snmp_flags" in item:
        flags = list(item["snmp_flags"]) if isinstance(item["snmp_flags"], list) else [item["snmp_flags"]]
    else:
        flags = ["-OteQUSab" if "::" in oid else "-OteQUsab", "-Pu"]
    if "snmp_no_Ih_flag" not in item:
        flags.append("-Ih")
    walked[oid] = {}
    walk_by_index(probe, oid, Options.parse(flags), groups, into=walked[oid])


_REF_RE = re.compile(r"{{\s*\$?([^\s}|]+)")
_SKIP_REF = re.compile(r"^(index|count|subindex\d+|index_string.*|InetAddress_.*)$")


def references(item: dict) -> list:
    refs = []
    for key, value in item.items():
        if key in ("oid", "num_oid", "states", "snmp_flags"):
            continue
        if key == "skip_values":
            for skip in (value if isinstance(value, list) else [value]):
                if isinstance(skip, dict) and "oid" in skip and skip["oid"] != "index":
                    refs.append(_php_str(skip["oid"]).split(".", 1)[0])
            continue
        if not isinstance(value, str):
            continue
        names = _REF_RE.findall(value)
        if names:
            refs.extend(n for n in names if not _SKIP_REF.match(n))
        elif re.match(r"^[\w-]+::[\w.-]+(:\d+(-\d+)?)?$", value):
            refs.append(value)
    out = []
    for r in refs:
        r = re.sub(r":\d+(-\d+)?$", "", r)
        if r not in out:
            out.append(r)
    return out


def walk_all(probe, sections: Iterable[dict], known_oids: list, groups: list) -> dict:
    walked: dict = {}
    items = []
    for section in sections:
        for item in section.get("data") or []:
            items.append(item)
            oids = item.get("oid")
            for oid in (oids if isinstance(oids, list) else ([] if oids is None else [oids])):
                walk_oid(walked, probe, str(oid), item, groups)
    columns = set()
    for rows in walked.values():
        for row in rows.values():
            columns.update(row)
    for item in items:
        for oid in references(item):
            if oid not in walked and oid not in columns and ("::" in oid or oid in known_oids):
                walk_oid(walked, probe, oid, {}, groups)
    return walked
