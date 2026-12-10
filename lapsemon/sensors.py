#!/usr/bin/env python3
"""
lapsemon.sensors - sensor discovery from the YAML definitions.

Ports, from LibreNMS at the pinned commit:

    OS\\Traits\\YamlSensorDiscovery          sections, walkAll, value defaults to oid
    Discovery\\SensorYamlDiscoveryDefinition fields, skip rules, completeSensor, limits
    Discovery\\Yaml\\SensorValueField         value parsing (states, C/F temperatures)
    Discovery\\YamlDiscoveryDefinition       per-row loop, num_oid
    Util\\UserFuncHelper                     user_func conversions
    App\\Observers\\SensorObserver           limits on create (swap fixes, guessLimits)
    App\\Discovery\\Sensor                   one sensor per class, type and index

Sources: yaml (here) and entity-sensor (lapsemon.entity_sensor). LibreNMS also
discovers sensors from other PHP code (legacy includes, per-OS classes); those
rows carry another sensor_source and are out of scope.

Rows come back in the shape of the Sensors module dump (tests/data), so
tools/golden_discover.py compares them directly:

    sensors, states = discover_sensors(probe, store, "arista_eos", device_row)
"""

from __future__ import annotations

import math
import struct
from typing import Any, Optional

from .defs import DefinitionStore
from .yamldisc import (_php_str, can_skip_item, number_cast, php_div, php_empty, php_float,
                       php_int, php_is_numeric, php_num, php_round, replace_values, simple_template,
                       walk_all)

__all__ = ["SENSOR_TYPES", "SENSOR_CATEGORIES", "discover_sensors", "dump_rows"]

# LibreNMS\Enum\SensorType, in declaration order (discovery order)
SENSOR_TYPES = ("airflow", "ber", "bitrate", "charge", "chromatic_dispersion", "cooling", "count",
                "current", "dbm", "delay", "eer", "fanspeed", "frequency", "humidity", "load",
                "loss", "percent", "power", "power_consumed", "power_factor", "pressure",
                "quality_factor", "runtime", "signal", "snr", "state", "temperature", "tv_signal",
                "voltage", "waterflow", "signal_loss")
SENSOR_CATEGORIES = ("access-point", "cluster", "license", "stack")

LIMITS = (("low_limit", "sensor_limit_low"), ("low_warn_limit", "sensor_limit_low_warn"),
          ("warn_limit", "sensor_limit_warn"), ("high_limit", "sensor_limit"))

# Column order of the sensors table (db_schema.yaml), as the module dump returns it.
DUMP_COLUMNS = ("sensor_deleted", "sensor_class", "poller_type", "sensor_oid", "sensor_index",
                "sensor_type", "sensor_source", "sensor_descr", "group", "category",
                "sensor_divisor", "sensor_multiplier", "sensor_current", "sensor_limit",
                "sensor_limit_warn", "sensor_limit_low", "sensor_limit_low_warn", "sensor_alert",
                "sensor_custom", "entPhysicalIndex", "entPhysicalIndex_measured", "sensor_prev",
                "user_func", "rrd_type", "state_name")


# ---------------------------------------------------------------------------
# value parsing and user functions
# ---------------------------------------------------------------------------

def _first_number(s: str) -> Optional[str]:
    import re
    m = re.search(r"-?\d*\.?\d+", s)
    return m.group(0) if m else None


def parse_value(value: Any, sensor_class: str, item: dict) -> tuple:
    """SensorValueField::parse -> (value or None, user_func or None)."""
    import re
    if php_is_numeric(value):
        return value, None
    value = _php_str(value)
    user_func = None
    if sensor_class == "state":
        for st in item.get("states") or []:
            if isinstance(st, dict) and _php_str(st.get("descr")) == value:
                # array_column: the last state with this descr wins
                found = st.get("value")
        if any(isinstance(st, dict) and _php_str(st.get("descr")) == value for st in item.get("states") or []):
            return found, None
    if sensor_class == "temperature":
        m = re.search(r"([0-9.-]+)[^0-9]*?[cC]", value)
        if m:
            value = m.group(1)
        else:
            m = re.search(r"([0-9.-]+)[^0-9]*?[fF]", value)
            if m:
                value = m.group(1)
                user_func = "fahrenheit_to_celsius"
    n = _first_number(value)
    if n is not None:
        value = n
    return (value if php_is_numeric(value) else None), user_func


def _log10(v: float) -> Optional[float]:
    return math.log10(v) if v > 0 else None


def apply_user_func(name: str, value: Any, raw: Any = None, sensor: Optional[dict] = None) -> Any:
    """UserFuncHelper::apply for the functions the definitions use."""
    fn = {"fahrenheit_to_celsius": "fahrenheitToCelsius", "kelvin_to_celsius": "kelvinToCelsius",
          "string_to_float": "stringToFloat", "uw_to_dbm": "uwToDbm", "mw_to_dbm": "mwToDbm",
          "ieee754_to_decimal": "ieee754ToDecimal"}.get(name, name)
    v = php_num(value) if value is not None else 0
    if fn == "fahrenheitToCelsius":
        return php_round((v - 32) / 1.8, 2)
    if fn == "kelvinToCelsius":
        return php_round(v - 273.15, 2)
    if fn == "stringToFloat":
        return php_round(php_float(value), 2)
    if fn == "uwToDbm":
        return None if v < 0 else (-60 if v == 0 else 10 * math.log10(v / 1000))
    if fn == "mwToDbm":
        return None if v < 0 else (-60 if v == 0 else 10 * math.log10(v))
    if fn == "ieee754ToDecimal":
        return struct.unpack(">f", struct.pack(">I", php_int(value) & 0xFFFFFFFF))[0]
    if fn == "fsParseChannelValue":
        idx = _php_str((sensor or {}).get("sensor_index")).rsplit(".", 1)[-1]
        parts = _php_str(raw).split(",")
        ch = php_int(idx)
        val = number_cast(parts[ch] if 0 <= ch < len(parts) else "")
        return val * (sensor or {}).get("sensor_multiplier", 1) / (sensor or {}).get("sensor_divisor", 1)
    if fn == "hhmmssToMinutes":
        h, m, s = (_php_str(raw).split(":") + ["0", "0"])[:3]
        return int(php_int(h) * 60 + php_int(m) + php_int(s) / 60)
    if fn == "highestBit":
        iv = php_int(value)
        return 1 << (iv.bit_length() - 1) if iv > 0 else 0
    if fn in ("round", "abs", "floor", "ceil", "intval", "floatval"):
        return {"round": lambda x: php_round(x), "abs": abs, "floor": math.floor, "ceil": math.ceil,
                "intval": php_int, "floatval": php_float}[fn](v)
    if fn.lstrip("\\") == "LibreNMS\\Util\\Number::cast":
        return number_cast(value)
    raise ValueError(f"Invalid user function: {name}")


_PORTED_FUNCS = {"fahrenheit_to_celsius", "kelvin_to_celsius", "string_to_float", "uw_to_dbm",
                 "mw_to_dbm", "ieee754_to_decimal", "fahrenheitToCelsius", "kelvinToCelsius",
                 "stringToFloat", "uwToDbm", "mwToDbm", "ieee754ToDecimal",
                 "fsParseChannelValue", "hhmmssToMinutes", "highestBit", "round", "abs", "floor",
                 "ceil", "intval", "floatval", "LibreNMS\\Util\\Number::cast"}


def user_func_supported(name: str) -> bool:
    return str(name).lstrip("\\") in _PORTED_FUNCS


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

def _field(item: dict, key: str, index: str, count: int, walked: dict, default: Any = None) -> Any:
    """YamlDiscoveryField::calculateValue, before its callback."""
    if key in item:
        if php_empty(item[key]) or php_is_numeric(item[key]):
            return item[key]
        return replace_values(key, index, count, item, walked)
    return default


def _template_field(item: dict, key: str, index: str, count: int, walked: dict) -> Any:
    value = item.get(key)
    if isinstance(value, str) and "{{" in value:
        value = _php_str(replace_values(key, index, count, item, walked)).strip()
    return value


def _limit(value: Any, from_data: bool, scale: bool, divisor: int, multiplier: int,
           user_func: Optional[str]) -> Any:
    if not php_is_numeric(value):
        return None
    if from_data:
        if scale:
            value = php_div(php_num(value), divisor) * multiplier
        if user_func:
            value = apply_user_func(user_func, value)
    if php_is_numeric(value) and math.isfinite(php_float(value)):
        return value
    return None


def _guess_limits(s: dict, high: bool, low: bool) -> None:
    """HasThresholds::guessLimits."""
    cls, cur = s["sensor_class"], s["sensor_current"]
    if not isinstance(cur, (int, float)):
        if not php_is_numeric(cur):
            return                       # PHP 8 would throw on the arithmetic
        cur = php_num(cur)                # PHP does arithmetic on numeric strings
    if high:
        s["sensor_limit"] = {
            "temperature": lambda: cur + 20, "voltage": lambda: cur * 1.15, "humidity": lambda: 70,
            "fanspeed": lambda: cur * 1.80, "power_factor": lambda: 1, "signal": lambda: -30,
            "load": lambda: 80, "airflow": lambda: cur * 1.05, "snr": lambda: cur * 1.05,
            "frequency": lambda: cur * 1.05, "pressure": lambda: cur * 1.05,
            "cooling": lambda: cur * 1.05}.get(cls, lambda: None)()
    if low:
        s["sensor_limit_low"] = {
            "temperature": lambda: cur - 10, "voltage": lambda: cur * 0.85, "humidity": lambda: 30,
            "fanspeed": lambda: cur * 0.80, "power_factor": lambda: -1, "signal": lambda: -80,
            "airflow": lambda: cur * 0.95, "snr": lambda: cur * 0.95, "frequency": lambda: cur * 0.95,
            "pressure": lambda: cur * 0.95, "cooling": lambda: cur * 0.95}.get(cls, lambda: None)()


def _num(v: Any) -> Any:
    return None if v is None else php_num(v) if not isinstance(v, (int, float)) else v


def _calculate_limits(s: dict, guess: bool = True) -> None:
    """SensorObserver::calculateLimits, run when a sensor is created."""
    w, lw = _num(s["sensor_limit_warn"]), _num(s["sensor_limit_low_warn"])
    if w is not None and lw is not None and lw > w:
        s["sensor_limit_warn"], s["sensor_limit_low_warn"] = s["sensor_limit_low_warn"], s["sensor_limit_warn"]
    if guess and s["sensor_current"] is not None:
        _guess_limits(s, s["sensor_limit"] is None, s["sensor_limit_low"] is None)
    hi, lo = _num(s["sensor_limit"]), _num(s["sensor_limit_low"])
    if hi is not None and lo is not None and lo > hi:
        s["sensor_limit"], s["sensor_limit_low"] = s["sensor_limit_low"], s["sensor_limit"]


def _section_items(section: dict) -> list:
    return [dict(item, value=item["oid"]) if "oid" in item and "value" not in item else dict(item)
            for item in section.get("data") or []]


def _yaml_oids(modules: dict) -> list:
    """YamlSensorDiscovery::yamlOids: every 'oid' under any module's data."""
    out = []
    for module in modules.values():
        if not isinstance(module, dict):
            continue
        for key, section in module.items():
            entries = section if key == "data" else (section.get("data") if isinstance(section, dict) else None)
            for item in entries or []:
                if isinstance(item, dict):
                    oids = item.get("oid", [])
                    for o in (oids if isinstance(oids, list) else [oids]):
                        if o not in out:
                            out.append(o)
    return out


def _walked_rows(item: dict, walked: dict) -> dict:
    rows: dict = {}
    oids = item.get("oid", [])
    for oid in (oids if isinstance(oids, list) else [oids]):
        for index, row in (walked.get(oid) or {}).items():
            rows.setdefault(index, {}).update(row if isinstance(row, dict) else {})
    return rows


def _sensor_rows(cls: str, section: dict, walked: dict, os_name: str, device: dict) -> list:
    options = section.get("options") or {}
    out = []
    for item in _section_items(section):
        rows = _walked_rows(item, walked)
        count = 0
        for index, row in rows.items():
            raw = row.get(item.get("value", item.get("oid", "")), "") if isinstance(row, dict) else ""
            value, _ = parse_value(raw, cls, item)
            if value is None or can_skip_item(value, index, item, options, walked, device):
                continue
            count += 1
            s: dict = {"poller_type": "snmp", "sensor_class": cls, "sensor_type": os_name}
            idx = _template_field(item, "index", index, count, walked)
            s["sensor_index"] = idx
            descr = _field(item, "descr", index, count, walked, "")
            s["sensor_descr"] = _php_str(descr).strip()
            group = _field(item, "group", index, count, walked)
            s["group"] = _php_str(group).strip() or None
            cat = _php_str(_field(item, "category", index, count, walked)).strip()
            s["category"] = cat if cat in SENSOR_CATEGORIES else None
            divisor = _field(item, "divisor", index, count, walked, options.get("divisor", 1))
            s["sensor_divisor"] = php_int(divisor) or 1
            mult = _field(item, "multiplier", index, count, walked, options.get("multiplier", 1))
            s["sensor_multiplier"] = php_int(mult) if php_is_numeric(mult) else 1
            ent = _field(item, "entPhysicalIndex", index, count, walked)
            s["entPhysicalIndex"] = None if php_empty(ent) else _php_str(ent)
            s["entPhysicalIndex_measured"] = item.get("entPhysicalIndex_measured")
            s["user_func"] = item.get("user_func")
            s["rrd_type"] = item.get("rrd_type", "GAUGE")
            for key, col in LIMITS:
                s[col] = _field(item, key, index, count, walked)
            # SensorValueField
            raw = row.get(item.get("value", item.get("oid", "")), "") if isinstance(row, dict) else ""
            v, vfunc = parse_value(raw, cls, item)
            s["sensor_current"] = None if v is None else number_cast(v)
            # fillNumericOids: every definition has num_oid
            if not php_is_numeric(s["sensor_current"]) or s["sensor_current"] is None:
                continue
            if "num_oid" in item:
                s["sensor_oid"] = simple_template(_php_str(item["num_oid"]), {"index": index})
            else:
                continue
            # completeSensor
            if s["sensor_index"] is None:
                s["sensor_index"] = index
            s["user_func"] = vfunc or s["user_func"]
            if s["user_func"] and not user_func_supported(s["user_func"]):
                # a PHP class method (\\LibreNMS\\OS\\...::fn) that is not ported: LibreNMS
                # would apply it; lapsemon leaves the sensor out rather than store a wrong value
                continue
            for key, col in LIMITS:
                s[col] = _limit(s[col], not php_is_numeric(item.get(key)), not item.get("skip_limits_calc"),
                                s["sensor_divisor"], s["sensor_multiplier"], s["user_func"])
            cur = s["sensor_current"]
            states = None
            if cls == "state":
                s["sensor_type"] = item.get("state_name", item.get("oid"))
                states = item.get("states") or []
            else:
                s["sensor_type"] = item.get("sensor_type", s["sensor_type"])
                cur = php_div(cur, s["sensor_divisor"]) * s["sensor_multiplier"]
            if s["user_func"]:
                cur = apply_user_func(s["user_func"], cur, raw, s)
            s["sensor_current"] = None if cur is None else number_cast(cur)
            s["sensor_source"] = "yaml"
            s["_states"] = states
            out.append(s)
    return out


def discover_sensors(probe, store: DefinitionStore, os_name: str, device: Optional[dict] = None,
                     guess_limits: bool = True, ports=None) -> tuple:
    """(sensor rows, state translations) for one device, from the ported sources.

    OS::discoverSensors order: entity-sensor (and other PHP sources), then legacy,
    then yaml; a later sensor with the same class, type and index replaces an
    earlier one. Ported: entity-sensor (lapsemon.entity_sensor), the Cisco family's
    entity-sensor and cisco-* sources (lapsemon.cisco), and yaml.
    ports is a lapsemon.ports.Ports, or None for no ports.
    """
    from .cisco import discover_cisco_sensors
    from .entity_sensor import CISCO, discover_entity_sensors
    groups = probe._groups(None) if probe.symbols is not None else []
    found: dict = {}

    def add(s: dict) -> None:
        found[(s["sensor_class"], _php_str(s["sensor_type"]), _php_str(s["sensor_index"]))] = s

    od = store.os.get(os_name)
    bad = (od.raw.get("bad_entity_sensor_regex") if od else None) or []
    bad = bad if isinstance(bad, list) else [bad]
    if os_name in CISCO:
        for source, s, states in discover_cisco_sensors(probe, os_name, bad, groups, ports):
            s.update(sensor_source=source, _states=states)
            add(s)
    else:
        for s in discover_entity_sensors(probe, os_name, bad, groups, ports):
            s.update(sensor_source="entity-sensor", _states=None)
            add(s)

    disc = store.discovery(os_name)
    yaml = disc.modules.get("sensors") or {}
    sections = {t: yaml[t] for t in SENSOR_TYPES if isinstance(yaml.get(t), dict) and yaml[t].get("data")}
    if sections:
        walked = walk_all(probe, sections.values(), _yaml_oids(disc.modules), groups)
        for cls in SENSOR_TYPES:
            if cls in sections:
                for s in _sensor_rows(cls, sections[cls], walked, os_name, device or {}):
                    add(s)
    sensors, translations = [], {}
    for s in found.values():
        _calculate_limits(s, guess_limits)
        states = s.pop("_states")
        if s["sensor_class"] == "state" and states:
            translations[_php_str(s["sensor_type"])] = states
        sensors.append(s)
    return sensors, translations


def ported_row(os_name: str, row: dict) -> bool:
    """Whether lapsemon can produce this expected sensor row (golden scoring scope)."""
    from .entity_sensor import CISCO, ported
    src = row.get("sensor_source")
    if src == "yaml" or (src == "entity-sensor" and ported(os_name)):
        return True
    return os_name in CISCO and src in ("cisco-count", "cisco-temperature", "cisco-state")


def db_double(v: Any) -> "int | float":
    """A value as it comes back from a DOUBLE column. PHP binds floats as (string)$float,
    which uses the 'precision' setting (14 significant digits), so 12 * 1.15 is stored as 13.8."""
    v = php_num(v) if not isinstance(v, (int, float)) else v
    if isinstance(v, float):
        v = float("%.14G" % v)
        return int(v) if v.is_integer() and abs(v) < 2 ** 53 else v
    return v


def dump_rows(sensors: list, translations: dict) -> dict:
    """Sensors::dump shape: {'sensors': [...], 'state_indexes': [...]} (empty tables left out)."""
    rows = []
    for s in sensors:
        name = _php_str(s["sensor_type"]) if s["sensor_class"] == "state" and _php_str(s["sensor_type"]) in translations else None
        full = {"sensor_deleted": 0, "sensor_alert": 1, "sensor_custom": "No", "sensor_prev": None,
                "state_name": name, **s}
        full["sensor_index"] = None if full["sensor_index"] is None else _php_str(full["sensor_index"])
        for col in ("sensor_current", "sensor_limit", "sensor_limit_warn", "sensor_limit_low",
                    "sensor_limit_low_warn"):
            if full[col] is not None:
                full[col] = db_double(full[col])
        rows.append({c: full.get(c) for c in DUMP_COLUMNS})
    rows.sort(key=lambda r: (r["sensor_class"].lower(), _php_str(r["sensor_type"]).lower(),
                             _php_str(r["sensor_index"]).lower()))
    states = []
    for name in sorted(translations, key=str.lower):
        for st in sorted(translations[name], key=lambda x: php_int(x.get("value"))):
            states.append({"state_name": name, "state_descr": _php_str(st.get("descr")),
                           "state_value": php_int(st.get("value")),
                           "state_generic_value": php_int(st.get("generic"))})
    out = {}
    if rows:
        out["sensors"] = rows
    if states:
        out["state_indexes"] = states
    # lapsemon's own corrections to device data (not LibreNMS tables; golden ignores them)
    fixups = [{"sensor_class": s["sensor_class"], "sensor_type": _php_str(s["sensor_type"]),
               "sensor_index": _php_str(s["sensor_index"]), "threshold_fixup": list(s["threshold_fixup"])}
              for s in sensors if s.get("threshold_fixup")]
    if fixups:
        out["lapsemon_fixups"] = fixups
    return out
