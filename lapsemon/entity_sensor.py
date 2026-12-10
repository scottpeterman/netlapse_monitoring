#!/usr/bin/env python3
"""
lapsemon.entity_sensor - sensors from ENTITY-SENSOR-MIB (RFC 3433).

Ports, from LibreNMS at the pinned commit:

    OS\\Traits\\EntitySensorMib      discoverEntitySensors, entitySensorScale,
                                   entitySensorClass, isValidEntitySensor
    Util\\Rewrite::entityDescr
    OS\\AristaEos                   entitySensorDescr and entitySensor overrides
                                   (DOM power in dBm, ARISTA-ENTITY-SENSOR-MIB
                                   thresholds, groups)

Every OS class inherits this source upstream. These OSes override it in PHP
that is not ported, so lapsemon leaves the source out for them (derived from
LibreNMS/OS/*.php: the class chain of each OS defines entitySensor,
entitySensorDescr or discoverEntitySensors, or uses CiscoEntitySensorMib):
NOT_PORTED below.
"""

from __future__ import annotations

import re
from typing import Optional

from .netsnmp import Options, walk
from .yamldisc import _php_str, php_div, php_float, php_is_numeric, php_num, php_round

__all__ = ["discover_entity_sensors", "entity_sensor_scale", "entity_descr", "ported", "NOT_PORTED"]

NOT_PORTED = frozenset({
    "acano", "acs", "acsw", "apic", "arris-d5", "asa", "cat1900", "catos", "cimc", "ciscoepc",
    "ciscome1200", "ciscosce", "ciscospa", "ciscosrp", "ciscowlc", "fortiswitch", "ftd", "fxos",
    "ios", "iosxe", "iosxr", "nxos", "ons", "pixos", "rittal-cmc-iii-pu", "rittal-lcp", "sanos",
    "viptela", "waas", "xos"})


def ported(os_name: str) -> bool:
    return os_name not in NOT_PORTED


_EXPONENT = {"yocto": -24, "zepto": -21, "atto": -18, "femto": -15, "pico": -12, "nano": -9,
             "micro": -6, "milli": -3, "kilo": 3, "mega": 6, "giga": 9, "tera": 12, "exa": 18,
             "peta": 15, "zetta": 21, "yotta": 24}

_CLASS = {"voltsDC": "voltage", "voltsAC": "voltage", "amperes": "current", "watts": "power",
          "hertz": "frequency", "percentRH": "humidity", "rpm": "fanspeed", "celsius": "temperature",
          "dBm": "dbm"}

# SnmpQuery::hideMib() on the default quickPrint options (-OQXUte, plus -Os)
_HIDE_MIB = Options(quick=True, numeric_enums=True, numeric_timeticks=True, units=False,
                    oid_format="suffix")
# ->enumStrings(): enum labels instead of numbers
_HIDE_MIB_ENUMS = Options(quick=True, numeric_enums=False, numeric_timeticks=True, units=False,
                          oid_format="suffix")


def entity_sensor_scale(scale: Optional[str], precision) -> Optional[tuple]:
    """EntitySensorMib::entitySensorScale -> (divisor, multiplier), or None when out of range."""
    exponent = _EXPONENT.get(scale or "", 0)
    prec = php_num(precision) if php_is_numeric(precision) else 0
    div_exp = max(0, -exponent) + (int(prec) if prec > 0 else 0)
    mul_exp = max(0, exponent)
    common = min(div_exp, mul_exp)
    div_exp -= common
    mul_exp -= common
    if div_exp > 18 or mul_exp > 9:
        return None
    return 10 ** div_exp, 10 ** mul_exp


def ucwords(s: str) -> str:
    """PHP ucwords: uppercase the first character after each space, tab, CR, LF, FF or VT."""
    out, up = [], True
    for ch in s:
        out.append(ch.upper() if up else ch)
        up = ch in " \t\r\n\f\v"
    return "".join(out)


def entity_descr(descr: Optional[str]) -> str:
    """Rewrite::entityDescr."""
    d = _php_str(descr).replace("Distributed Forwarding Card", "DFC")
    for pat, rep in ((r"7600 Series SPA Interface Processor-", "7600 SIP-"), (r"Rev\. [0-9.]+ ", ""),
                     (r"12000 Series Performance Route Processor", "12000 PRP"), (r"^12000", ""),
                     (r"Gigabit Ethernet", "GigE"), (r"^ASR1000 ", "")):
        d = re.sub(pat, rep, d)
    for a, b in (("Routing Processor", "RP"), ("Route Processor", "RP"), ("Switching Processor", "SP"),
                 ("Sub-Module", "Module "), ("DFC Card", "DFC"), ("Centralized Forwarding Card", "CFC"),
                 ("Power Supply Module", "PSU "), ("Sensor", ""), ("PMOD", "PSU")):
        d = d.replace(a, b)
    d = re.sub(r"^temperatures ", "", d)
    d = re.sub(r"^voltages ", "", d)
    return d.replace("PowerSupply", "PSU ").strip(" \t\n\r\0\x0b")


def _table(probe, oids: list, opts: Options, groups: list) -> dict:
    """SnmpQuery::walk([...])->table(1) for single-part indexes: {index: {name: value}}."""
    rows: dict = {}
    for oid in oids:
        for key, value in walk(probe, oid, opts, groups).items():
            parts = key.split(".")
            name, index = parts[0], ".".join(parts[1:])
            rows.setdefault(index, {})[name] = value
    return rows


def _php_regex(pattern: str) -> Optional[re.Pattern]:
    """A PHP preg pattern ('/x/', '#x#i') plus the 'i' LibreNMS appends, as a Python regex."""
    if not pattern:
        return None
    delim = pattern[0]
    end = {"(": ")", "[": "]", "{": "}", "<": ">"}.get(delim, delim)
    stop = pattern.rfind(end)
    if stop <= 0:
        return None
    flags = re.I
    for f in pattern[stop + 1:]:
        flags |= {"i": re.I, "m": re.M, "s": re.S, "x": re.X}.get(f, 0)
    try:
        return re.compile(pattern[1:stop], flags)
    except re.error:
        return None


def _arista_descr(index: int, entities: dict) -> str:
    descr = ucwords(entities.get(str(index), {}).get("entPhysicalName", ""))
    if descr != "":
        return descr
    descr = entities.get(str(index), {}).get("entPhysicalDescr", "")
    if re.search(r"(Input|Output) (voltage|current) sensor", descr, re.I) or \
            re.search(r"^(Power Supply|Hotspot|Inlet|Board)", descr, re.I):
        unit_idx = str(index)[:-3] + "000" if len(str(index)) >= 3 else "000"
        unit = entities.get(unit_idx, {}).get("entPhysicalDescr", "")
        descr = ucwords(unit) + " " + re.sub(r"(Voltage|Current|Power Supply) Sensor$", "",
                                             ucwords(descr), flags=re.I)
    return re.sub(r"(temp|temperature) sensor$", "", descr, flags=re.I)


def _uw_to_dbm(v):
    v = php_num(v)
    return None if v < 0 else (-60 if v == 0 else 10 * __import__("math").log10(v / 1000))


def _arista_sensor(s: dict, entry: dict, cache: dict, probe, groups: list) -> dict:
    to_dbm = lambda value: _uw_to_dbm(php_div(php_num(value), 10))      # noqa: E731
    dbm = s["sensor_class"] == "power" and re.search(r"DOM [RT]x Power", s["sensor_descr"], re.I)
    if dbm:
        s.update(sensor_class="dbm", sensor_current=to_dbm(entry.get("entPhySensorValue", 0)),
                 sensor_divisor=10, sensor_multiplier=1, user_func="uw_to_dbm")
    if "thresholds" not in cache:
        cache["thresholds"] = _table(probe, ["ARISTA-ENTITY-SENSOR-MIB::aristaEntSensorThresholdTable"],
                                     _HIDE_MIB, groups)
    th = cache["thresholds"].get(str(s["sensor_index"]), {})
    for col, oid in (("sensor_limit_low_warn", "aristaEntSensorThresholdLowWarning"),
                     ("sensor_limit_low", "aristaEntSensorThresholdLowCritical"),
                     ("sensor_limit_warn", "aristaEntSensorThresholdHighWarning"),
                     ("sensor_limit", "aristaEntSensorThresholdHighCritical")):
        value = th.get(oid)
        if php_is_numeric(value) and abs(php_float(value)) != 1000000000:
            if dbm:
                d = to_dbm(value)
                s[col] = php_round(d, 2) if d is not None else None
            else:
                s[col] = php_div(php_num(value) * s["sensor_multiplier"], s["sensor_divisor"])
    descr = s["sensor_descr"]
    if re.search(r"DOM ", descr, re.I):
        s["group"] = "SFPs"
        m = re.search(r"for\s+([^\s:]+)", descr, re.I)
        if m and cache.get("ports") is not None:
            if callable(cache["ports"]):         # looked up on first use: only Arista needs it
                cache["ports"] = cache["ports"]()
            ports = cache["ports"]
            port = ports.get(m.group(1)) or ports.get(m.group(1) + "/1")
            if port:
                s["entPhysicalIndex"] = port
                s["group"] = "transceiver"
    elif re.search(r"PwrCon", descr):
        unit = descr.split(" ")[0]
        s["group"] = unit if re.search(r"PwrCon[0-9]", unit) else re.sub(r"PwrCon", "", unit, flags=re.I)
        s["sensor_descr"] = re.sub(r"^.*?(PwrCon)[0-9]*", "", descr, count=1, flags=re.I)
    elif re.search(r"^(Trident.*|Jericho[0-9]|FM6000)", descr, re.I):
        s["group"] = "Platform"
    elif re.search(r"^(Power|PSU)", descr, re.I):
        s["group"] = "PSUs"
    else:
        s["group"] = "System"
        i = descr.rfind("temp sensor")          # Str::replaceLast
        s["sensor_descr"] = descr[:i] + descr[i + len("temp sensor"):] if i >= 0 else descr
    return s


def port_names(probe, groups: Optional[list] = None) -> dict:
    """{ifName: ifIndex} from IF-MIB, standing in for LibreNMS's PortCache::getByIfName."""
    groups = list(groups or (probe._groups(None) if probe.symbols is not None else []))
    out: dict = {}
    for key, name in walk(probe, "IF-MIB::ifName", _HIDE_MIB, groups).items():
        out.setdefault(name, key.split(".", 1)[1])
    return out


def discover_entity_sensors(probe, os_name: str, bad_regex: list = (), groups: Optional[list] = None,
                            ports: Optional[dict] = None) -> list:
    """Rows (without sensor_source) for the entity-sensor source; [] for OSes in NOT_PORTED.

    ports ({ifName: ifIndex}, or a callable returning it on first use) is what the
    ports module would have stored. LibreNMS's
    module tests run sensors without ports, so tools/golden_discover.py passes None.
    """
    if not ported(os_name):
        return []
    groups = list(groups or (probe._groups(None) if probe.symbols is not None else []))
    entities = _table(probe, ["ENTITY-MIB::entPhysicalDescr", "ENTITY-MIB::entPhysicalName"], _HIDE_MIB, groups)
    if not entities:
        return []
    data = _table(probe, ["ENTITY-SENSOR-MIB::entPhySensorType", "ENTITY-SENSOR-MIB::entPhySensorScale",
                          "ENTITY-SENSOR-MIB::entPhySensorPrecision", "ENTITY-SENSOR-MIB::entPhySensorValue",
                          "ENTITY-SENSOR-MIB::entPhySensorOperStatus"], _HIDE_MIB_ENUMS, groups)
    regexes = [r for r in (_php_regex(p) for p in bad_regex) if r is not None]
    arista = os_name == "arista_eos"
    cache: dict = {"ports": ports}
    out = []
    for index, entry in data.items():
        name = entities.get(index, {}).get("entPhysicalName", "")
        stype = entry.get("entPhySensorType")
        cls = _CLASS.get(stype)
        if stype == "other" and ("Rx Power Sensor" in name or "Tx Power Sensor" in name):
            cls = "dbm"
        if cls is None or not re.fullmatch(r"\d+", index) or not php_is_numeric(entry.get("entPhySensorValue")):
            continue
        raw_descr = _arista_descr(int(index), entities) if arista else ucwords(name)
        descr = entity_descr(raw_descr)
        scale = entity_sensor_scale(entry.get("entPhySensorScale"), entry.get("entPhySensorPrecision"))
        if scale is None:
            continue
        divisor, multiplier = scale
        current = php_div(php_num(entry["entPhySensorValue"]) * multiplier, divisor)
        if cls == "temperature":
            if current > 200:
                continue
            descr = re.sub(r"[T|t]emperature[|s]", "", descr)
        if any(r.search(descr) for r in regexes):
            continue
        if current == -127 or entry.get("entPhySensorOperStatus") in ("unavailable", "nonoperational") \
                or php_float(entry["entPhySensorValue"]) == -1000000000:
            continue
        s = {"poller_type": "snmp", "sensor_class": cls, "sensor_oid": f".1.3.6.1.2.1.99.1.1.1.4.{index}",
             "sensor_index": index, "sensor_type": "entity-sensor", "sensor_descr": descr,
             "group": None, "category": None, "sensor_divisor": divisor, "sensor_multiplier": multiplier,
             "sensor_current": current, "sensor_limit": None, "sensor_limit_warn": None,
             "sensor_limit_low": None, "sensor_limit_low_warn": None, "entPhysicalIndex": index,
             "entPhysicalIndex_measured": None, "user_func": None, "rrd_type": "GAUGE"}
        if arista:
            s = _arista_sensor(s, entry, cache, probe, groups)
        s["sensor_descr"] = _php_str(s["sensor_descr"]).strip(" \t\n\r\0\x0b")
        out.append(s)
    return out
