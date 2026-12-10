#!/usr/bin/env python3
"""
lapsemon.cisco - the sensor sources of LibreNMS's Cisco OS family.

Ports, from LibreNMS at the pinned commit:

    OS\\Traits\\CiscoEntitySensorMib   CISCO-ENTITY-SENSOR-MIB sensors, merged over the
                                     base ENTITY-SENSOR-MIB ones (source 'entity-sensor')
    OS\\Iosxr                         optical power also as dBm; sensors named by entPhysicalName
    OS\\Shared\\Cisco                  cisco-count, cisco-temperature, cisco-state

The family (lapsemon.entity_sensor.CISCO) is every OS whose class is or extends
Shared\\Cisco. ASA and Viptela override these further and are not ported.

Every function returns (source, sensor dict, state translations or None) in
LibreNMS's discovery order: entity-sensor, cisco-count, cisco-temperature, cisco-state.
"""

from __future__ import annotations

import re
from typing import Optional

from . import entity_sensor
from .entity_sensor import entity_descr, entity_sensor_scale, ucwords
from .netsnmp import Options, get_values, walk
from .yamldisc import _php_loose_eq, _php_str, php_div, php_float, php_is_numeric, php_num, php_round

__all__ = ["discover_cisco_sensors", "cisco_states", "check_thresholds"]

# SnmpQuery defaults (quickPrint -OQXUte), with ->enumStrings() and ->hideMib() variants
_DEFAULT = Options(quick=True, numeric_enums=True, numeric_timeticks=True, units=False)
_ENUMS = Options(quick=True, numeric_enums=False, numeric_timeticks=True, units=False)
_HIDE = Options(quick=True, numeric_enums=True, numeric_timeticks=True, units=False, oid_format="suffix")
_HIDE_ENUMS = Options(quick=True, numeric_enums=False, numeric_timeticks=True, units=False,
                      oid_format="suffix")

_CLASS = {"voltsDC": "voltage", "voltsAC": "voltage", "amperes": "current", "watt": "power",
          "watts": "power", "hertz": "frequency", "percentRH": "humidity", "rpm": "fanspeed",
          "celsius": "temperature", "dBm": "dbm"}

LIMIT_COLS = ("sensor_limit", "sensor_limit_low", "sensor_limit_warn", "sensor_limit_low_warn")


def _split(key: str) -> tuple:
    parts = key.split(".")
    return parts[0], parts[1:]


def _table1(probe, oids, opts, groups) -> dict:
    rows: dict = {}
    for oid in ([oids] if isinstance(oids, str) else oids):
        for key, value in walk(probe, oid, opts, groups).items():
            name, idx = _split(key)
            rows.setdefault(".".join(idx), {})[name] = value
    return rows


def _table2(probe, oid, opts, groups, into: Optional[dict] = None) -> dict:
    """table(2): {first index part: {rest of index: {name: value}}}."""
    out = {} if into is None else into
    for key, value in walk(probe, oid, opts, groups).items():
        name, idx = _split(key)
        if not idx:
            continue
        first, rest = idx[0], ".".join(idx[1:])
        row = out.setdefault(first, {})
        if isinstance(row, dict):
            row.setdefault(rest, {})[name] = value
    return out


def _pluck(probe, oid, opts, groups) -> dict:
    """SnmpResponse::pluck(): {index: value}."""
    return {".".join(_split(k)[1]): v for k, v in walk(probe, oid, opts, groups).items()}


def _sensor(**kw) -> dict:
    base = {"poller_type": "snmp", "group": None, "category": None, "sensor_divisor": 1,
            "sensor_multiplier": 1, "sensor_limit": None, "sensor_limit_warn": None,
            "sensor_limit_low": None, "sensor_limit_low_warn": None, "entPhysicalIndex": None,
            "entPhysicalIndex_measured": None, "user_func": None, "rrd_type": "GAUGE"}
    base.update(kw)
    return base


def _mw_to_dbm(v):
    from .sensors import apply_user_func
    return apply_user_func("mw_to_dbm", v)


# ---------------------------------------------------------------------------
# CiscoEntitySensorMib
# ---------------------------------------------------------------------------

_EVALUATION = "CISCO-ENTITY-SENSOR-MIB::entSensorThresholdEvaluation"
_RELATIONS = {"lessThan": lambda a, b: a < b, "lessOrEqual": lambda a, b: a <= b,
              "greaterThan": lambda a, b: a > b, "greaterOrEqual": lambda a, b: a >= b,
              "equalTo": lambda a, b: a == b, "notEqualTo": lambda a, b: a != b}


def check_thresholds(value, thresholds: dict) -> tuple:
    """lapsemon fix-up, not in LibreNMS: hold thresholds to the device's own evaluation.

    Some agents (seen: Catalyst 4500 IOS 12.2(54)SG DOM sensors) report thresholds at a
    precision other than the sensor's, or report placeholder thresholds. The table's
    entSensorThresholdEvaluation says whether each threshold is crossed now. When the raw
    value compared with the raw thresholds contradicts it:
      - exactly one power-of-ten rescale (10^-3 .. 10^3) agrees with every evaluation:
        the thresholds are rescaled, ('rescaled', k)
      - none does: the thresholds are dropped, ('dropped', None)
    Thresholds without evaluations, or that agree as reported, are used as LibreNMS uses them.
    Returns (thresholds, fix-up or None).
    """
    checks = []
    for t in thresholds.values():
        op = _RELATIONS.get(t.get("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdRelation"))
        ev = t.get(_EVALUATION)
        tv = t.get("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdValue")
        if op is not None and ev in ("true", "false") and php_is_numeric(tv):
            checks.append((op, php_float(tv), ev == "true"))
    if not checks or not php_is_numeric(value):
        return thresholds, None
    raw = php_float(value)

    def agrees(k: int) -> bool:
        return all(op(raw, tv * 10.0 ** k) == crossed for op, tv, crossed in checks)

    if agrees(0):
        return thresholds, None
    fits = [k for k in (1, -1, 2, -2, 3, -3) if agrees(k)]
    if len(fits) != 1:
        return {}, ("dropped", None)
    k = fits[0]
    out = {}
    for key, t in thresholds.items():
        t = dict(t)
        tv = t.get("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdValue")
        if php_is_numeric(tv):
            scaled = php_float(tv) * 10.0 ** k
            t["CISCO-ENTITY-SENSOR-MIB::entSensorThresholdValue"] = \
                str(int(round(scaled))) if abs(scaled - round(scaled)) < 1e-9 else repr(scaled)
        out[key] = t
    return out, ("rescaled", k)

def _limits(s: dict, cls: str, thresholds: dict) -> None:
    limits: dict = {}
    for th in thresholds.values():
        value = th.get("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdValue")
        if value is None or php_float(value) in (-32768, 2147483647) or (cls == "fanspeed" and php_float(value) == -1):
            continue
        rel = th.get("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdRelation")
        high, low = rel in ("greaterOrEqual", "greaterThan"), rel in ("lessOrEqual", "lessThan")
        sev = th.get("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdSeverity")
        if sev in ("major", "critical"):
            limit = "sensor_limit" if high else ("sensor_limit_low" if low else None)
        elif sev == "minor":
            limit = "sensor_limit_warn" if high else ("sensor_limit_low_warn" if low else None)
        elif sev == "other":
            limit = "other" if high else ("other_low" if low else None)
        else:
            limit = None
        if limit is None or (php_float(value) == 0 and limit in limits and limit in ("sensor_limit", "sensor_limit_low")):
            continue
        limits[limit] = php_div(php_num(value) * s["sensor_multiplier"], s["sensor_divisor"])
    if "sensor_limit_low" not in limits and "sensor_limit_low_warn" not in limits and "other_low" in limits:
        limits["sensor_limit_low"] = limits["other_low"]
    if cls == "temperature":
        limits["sensor_limit_low_warn"] = -1 if (limits.get("sensor_limit_low_warn") or 0) == 0 else limits["sensor_limit_low_warn"]
        limits["sensor_limit_low"] = -5 if (limits.get("sensor_limit_low") or 0) == 0 else limits["sensor_limit_low"]
    if "sensor_limit" not in limits and "sensor_limit_warn" not in limits and "other" in limits:
        limits["sensor_limit"] = limits["other"]
    limits.pop("other", None)
    limits.pop("other_low", None)
    s.update(limits)


def _port(s: dict, index: str, entities: dict, if_indexes: dict, ports, transceivers: set) -> None:
    def ent(i, col):
        return (entities.get(str(i)) or {}).get(f"ENTITY-MIB::{col}")
    parent = php_num(ent(index, "entPhysicalContainedIn") or 0)
    ifindex = 0
    seen = 0
    while parent != 0 and str(parent) != index and str(parent) in entities and seen < 64:
        seen += 1
        if str(parent) in transceivers:
            s.update(entPhysicalIndex=str(parent), entPhysicalIndex_measured="ports", group="transceiver")
            return
        pcls = ent(parent, "entPhysicalClass")
        if pcls == "port":
            alias = ((entities.get(str(parent)) or {}).get("0") or {}).get("ENTITY-MIB::entAliasMappingIdentifier", "")
            m = re.search(r"ifIndex[.\[](\d+)", _php_str(alias))
            if m:
                ifindex = int(m.group(1))
            break
        name = ent(parent, "entPhysicalName") or ""
        if pcls == "module" and name in if_indexes:
            ifindex = php_num(if_indexes[name])
            break
        parent = php_num(ent(parent, "entPhysicalContainedIn") or 0)
    if ifindex != 0 and ports is not None and ports.by_index(ifindex) is not None:
        s.update(entPhysicalIndex=str(ifindex), entPhysicalIndex_measured="ports", group="transceiver")


def _cisco_entity(probe, os_name: str, groups: list, ports, transceivers: set) -> list:
    data = _table1(probe, ["CISCO-ENTITY-SENSOR-MIB::entSensorType", "CISCO-ENTITY-SENSOR-MIB::entSensorScale",
                           "CISCO-ENTITY-SENSOR-MIB::entSensorValue",
                           "CISCO-ENTITY-SENSOR-MIB::entSensorMeasuredEntity",
                           "CISCO-ENTITY-SENSOR-MIB::entSensorPrecision"], _ENUMS, groups)
    if not data:
        return []
    entities = _table1(probe, ["ENTITY-MIB::entPhysicalDescr", "ENTITY-MIB::entPhysicalName",
                               "ENTITY-MIB::entPhysicalClass", "ENTITY-MIB::entPhysicalContainedIn"],
                       _ENUMS, groups)
    _table2(probe, "ENTITY-MIB::entAliasMappingIdentifier", _ENUMS, groups, into=entities)
    thresholds: dict = {}
    for oid in ("CISCO-ENTITY-SENSOR-MIB::entSensorThresholdSeverity",
                "CISCO-ENTITY-SENSOR-MIB::entSensorThresholdRelation",
                "CISCO-ENTITY-SENSOR-MIB::entSensorThresholdValue", _EVALUATION):
        _table2(probe, oid, _ENUMS, groups, into=thresholds)
    if_indexes = {v: k for k, v in _pluck(probe, "IF-MIB::ifName", _DEFAULT, groups).items()}
    xr = os_name == "iosxr"

    def name_of(i: str) -> str:
        e = entities.get(i) or {}
        if xr:
            return e.get("ENTITY-MIB::entPhysicalName", "") or ""
        return e.get("ENTITY-MIB::entPhysicalName") or e.get("ENTITY-MIB::entPhysicalDescr", "") or ""

    out = []
    for index, entry in data.items():
        value = entry.get("CISCO-ENTITY-SENSOR-MIB::entSensorValue")
        cls = _CLASS.get(entry.get("CISCO-ENTITY-SENSOR-MIB::entSensorType"))
        if cls is None or not php_is_numeric(value) or not php_is_numeric(index):
            continue
        precision = entry.get("CISCO-ENTITY-SENSOR-MIB::entSensorPrecision")
        if php_is_numeric(precision) and php_float(precision) == 1615384784:
            precision = None                      # a Cisco bug reports this precision
        scale = entity_sensor_scale(entry.get("CISCO-ENTITY-SENSOR-MIB::entSensorScale"), precision)
        if scale is None:
            continue
        divisor, multiplier = scale
        current = php_div(php_num(value) * multiplier, divisor)
        measured = entry.get("CISCO-ENTITY-SENSOR-MIB::entSensorMeasuredEntity")
        mi = int(php_float(measured)) if php_is_numeric(measured) else 0
        descr = entity_descr(name_of(index))
        if mi:
            me = entities.get(str(mi)) or {}
            descr = (me.get("ENTITY-MIB::entPhysicalName") or me.get("ENTITY-MIB::entPhysicalDescr", "") or "") + " - " + descr
        descr = re.sub(re.escape(" temperature"), "", descr.replace("Temp: ", ""), flags=re.I).strip(" \t\n\r\0\x0b")
        if descr == "" or current == -127:
            continue
        s = _sensor(sensor_class=cls, sensor_oid=f".1.3.6.1.4.1.9.9.91.1.1.1.1.4.{index}", sensor_index=index,
                    sensor_type="cisco-entity-sensor", sensor_descr=ucwords(descr), sensor_divisor=divisor,
                    sensor_multiplier=multiplier, sensor_current=current, entPhysicalIndex=index,
                    entPhysicalIndex_measured=measured)
        checked, fixup = check_thresholds(value, thresholds.get(index) or {})
        if fixup is not None:
            s["threshold_fixup"] = fixup         # not a LibreNMS column: dump_rows leaves it out
        _limits(s, cls, checked)
        _port(s, index, entities, if_indexes, ports, transceivers)
        out.append(s)
    if xr:
        extra = []
        for s in out:
            if s["sensor_class"] == "power" and re.search(r"power [RT]x|[RT]x (Power|Lane)", s["sensor_descr"], re.I):
                d = dict(s, sensor_class="dbm", sensor_multiplier=s["sensor_multiplier"] * 1000,
                         user_func="mw_to_dbm", sensor_current=_mw_to_dbm(php_num(s["sensor_current"]) * 1000))
                for col in LIMIT_COLS:
                    v = None if s[col] is None else _mw_to_dbm(php_num(s[col]) * 1000)
                    d[col] = None if v is None else php_round(v, 3)
                extra.append(d)
        out += extra
    return out


def discover_entity_sensors(probe, os_name: str, bad_regex: list, groups: list, ports) -> list:
    """CiscoEntitySensorMib::discoverEntitySensors: Cisco rows, then base rows of other class+index."""
    base = entity_sensor.discover_entity_sensors(probe, os_name, bad_regex, groups, ports)
    cisco = _cisco_entity(probe, os_name, groups, ports, ports.transceivers if ports is not None else set())
    keys = {f"{s['sensor_class']}-{s['sensor_index']}" for s in cisco}
    return cisco + [s for s in base if f"{s['sensor_class']}-{s['sensor_index']}" not in keys]


# ---------------------------------------------------------------------------
# Shared\Cisco
# ---------------------------------------------------------------------------

class _EntityNames:
    """Cisco::ciscoEntityName: entPhysicalName by index, walked once."""

    def __init__(self, probe, groups):
        self.probe, self.groups, self._names = probe, groups, None

    def __call__(self, index) -> str:
        if self._names is None:
            self._names = _pluck(self.probe, "ENTITY-MIB::entPhysicalName", _DEFAULT, self.groups)
        return _php_str(self._names.get(str(index), ""))


def _counts(probe, groups, names: _EntityNames) -> list:
    out = []
    for oid, num, descr in (("CISCO-WAN-3G-MIB::c3gGsmNumberOfNearbyCell", ".1.3.6.1.4.1.9.9.661.1.3.4.1.1.5", "Nearby cells"),
                            ("CISCO-WAN-CELL-EXT-MIB::cwceLteCurrOperatingBand", ".1.3.6.1.4.1.9.9.817.1.1.1.1.1.6",
                             "Cellular operating band")):
        for index, value in _pluck(probe, oid, _DEFAULT, groups).items():
            out.append(_sensor(sensor_class="count", sensor_oid=f"{num}.{index}", sensor_index=index,
                               sensor_type=oid.split("::")[1], sensor_descr=f"{names(index)} - {descr}",
                               sensor_current=value, entPhysicalIndex=index))
    return out


def _temperatures(probe, groups, names: _EntityNames) -> list:
    out = []
    rows = _table1(probe, "CISCO-ENVMON-MIB::ciscoEnvMonTemperatureStatusTable", _HIDE_ENUMS, groups)
    for index, e in rows.items():
        if "ciscoEnvMonTemperatureStatusValue" in e and e.get("ciscoEnvMonTemperatureState") != "notPresent" \
                and e.get("ciscoEnvMonTemperatureStatusDescr") not in (None, "", "0"):
            out.append(_sensor(sensor_class="temperature", sensor_oid=f".1.3.6.1.4.1.9.9.13.1.3.1.3.{index}",
                               sensor_index=index, sensor_type="cisco",
                               sensor_descr=ucwords(_php_str(e["ciscoEnvMonTemperatureStatusDescr"])),
                               sensor_current=e["ciscoEnvMonTemperatureStatusValue"],
                               sensor_limit=e.get("ciscoEnvMonTemperatureThreshold"), entPhysicalIndex=index))
    for index, value in _pluck(probe, "CISCO-WAN-3G-MIB::c3gModemTemperature", _DEFAULT, groups).items():
        out.append(_sensor(sensor_class="temperature", sensor_oid=f".1.3.6.1.4.1.9.9.661.1.1.1.12.{index}",
                           sensor_index=index, sensor_type="cisco", sensor_descr=names(index),
                           sensor_current=value, entPhysicalIndex=index))
    return out


_STATE_TABLES = (
    ("CISCO-WAN-3G-MIB::c3gModemStatus", ".1.3.6.1.4.1.9.9.661.1.3.1.1.6", "c3gModemStatus", "Modem status"),
    ("CISCO-WAN-3G-MIB::c3gGsmCurrentBand", ".1.3.6.1.4.1.9.9.661.1.3.4.1.1.3", "c3gGsmCurrentBand", "Current band"),
    ("CISCO-WAN-3G-MIB::c3gGsmPacketService", ".1.3.6.1.4.1.9.9.661.1.3.2.1.5", "c3gGsmPacketService", "Packet service"),
    ("CISCO-WAN-3G-MIB::c3gGsmCurrentRoamingStatus", ".1.3.6.1.4.1.9.9.661.1.3.2.1.6", "c3gGsmCurrentRoamingStatus", "Roaming status"),
    ("CISCO-WAN-3G-MIB::c3gGsmSimStatus", ".1.3.6.1.4.1.9.9.661.1.3.5.1.1.2", "c3gGsmSimStatus", "SIM status"),
    ("CISCO-ENVMON-MIB::ciscoEnvMonVoltageStatusTable", ".1.3.6.1.4.1.9.9.13.1.2.1.7", "ciscoEnvMonVoltageState", "ciscoEnvMonVoltageStatusDescr"),
    ("CISCO-ENVMON-MIB::ciscoEnvMonTemperatureStatusTable", ".1.3.6.1.4.1.9.9.13.1.3.1.6", "ciscoEnvMonTemperatureState", "ciscoEnvMonTemperatureStatusDescr"),
    ("CISCO-ENVMON-MIB::ciscoEnvMonFanStatusTable", ".1.3.6.1.4.1.9.9.13.1.4.1.3", "ciscoEnvMonFanState", "ciscoEnvMonFanStatusDescr"),
    ("CISCO-ENVMON-MIB::ciscoEnvMonSupplyStatusTable", ".1.3.6.1.4.1.9.9.13.1.5.1.3", "ciscoEnvMonSupplyState", "ciscoEnvMonSupplyStatusDescr"),
    ("CISCO-ENTITY-FRU-CONTROL-MIB::cefcFRUPowerStatusTable", ".1.3.6.1.4.1.9.9.117.1.1.2.1.2", "cefcFRUPowerOperStatus", "Sensor Name"),
    ("CISCO-RF-MIB::cRFStatusUnitState", ".1.3.6.1.4.1.9.9.176.1.1.2", "cRFStatusUnitState", "VSS Device State"),
    ("CISCO-RF-MIB::cRFStatusPeerUnitState", ".1.3.6.1.4.1.9.9.176.1.1.4", "cRFStatusPeerUnitState", "VSS Peer State"),
    ("CISCO-RF-MIB::cRFCfgRedundancyOperMode", ".1.3.6.1.4.1.9.9.176.1.2.16", "cRFCfgRedundancyOperMode", "VSS Mode"),
    ("CISCO-STACKWISE-MIB::cswGlobals", ".1.3.6.1.4.1.9.9.500.1.1.3", "cswRingRedundant", "Stack Ring - Redundant"),
    ("CISCO-STACKWISE-MIB::cswSwitchRole", ".1.3.6.1.4.1.9.9.500.1.2.1.1.3", "cswSwitchRole", "Stack Role - Switch#"),
    ("CISCO-STACKWISE-MIB::cswSwitchState", ".1.3.6.1.4.1.9.9.500.1.2.1.1.6", "cswSwitchState", "Stack State - Switch#"),
    ("CISCO-STACKWISE-MIB::cswStackPortOperStatus", ".1.3.6.1.4.1.9.9.500.1.2.2.1.1", "cswStackPortOperStatus", "Stack Port Status - "),
    ("CISCO-RESILIENT-ETHERNET-PROTOCOL-MIB::crepSegmentComplete", ".1.3.6.1.4.1.9.9.601.1.3.1.1.4", "crepSegmentComplete", "REP State - Segment "),
)
_STACK = {"CISCO-STACKWISE-MIB::cswGlobals", "CISCO-STACKWISE-MIB::cswSwitchRole",
          "CISCO-STACKWISE-MIB::cswSwitchState", "CISCO-STACKWISE-MIB::cswStackPortOperStatus"}


def _states(probe, groups, names: _EntityNames, ports) -> list:
    out = []
    ring = get_values(probe, ["CISCO-STACKWISE-MIB::cswRingRedundant.0"], _ENUMS, groups)
    roles = walk(probe, "CISCO-STACKWISE-MIB::cswSwitchRole", _DEFAULT, groups)
    skip_stack = next(iter(ring.values()), None) == "false" and len(roles) <= 1
    role_n = state_n = 0
    for oid, num, state, descr in _STATE_TABLES:
        if skip_stack and oid in _STACK:
            continue
        data = _table1(probe, oid, _HIDE, groups)
        if not data:
            continue
        first = data.get("0") or {}
        if _php_loose_eq(first.get(state), "nonRedundant") or _php_loose_eq(first.get("cswMaxSwitchNum"), "1"):
            skip_stack = True
            continue
        if _php_loose_eq(first.get("cswRingRedundant"), 2):
            v = get_values(probe, ["ENTITY-MIB::entPhysicalName.1"], _DEFAULT, groups)
            if next(iter(v.values()), None) == "Virtual Stack":
                continue
        for index, entry in data.items():
            if state == "ciscoEnvMonTemperatureState" and entry.get(descr) in (None, "", "0"):
                continue
            group = None
            if state in ("cRFStatusUnitState", "cRFStatusPeerUnitState", "cRFCfgRedundancyOperMode", "cswRingRedundant"):
                name = descr
            elif state == "cswSwitchRole":
                role_n += 1
                name = f"{descr}{role_n}"
            elif state == "cswSwitchState":
                state_n += 1
                name = f"{descr}{state_n}"
            elif state == "cswStackPortOperStatus":
                port = ports.by_index(index) if ports is not None else None
                ifdescr = (port or {}).get("ifDescr")
                if not ifdescr:
                    ifdescr = next(iter(get_values(probe, [f"IF-MIB::ifDescr.{index}"], _DEFAULT, groups).values()), "")
                name = descr + _php_str(ifdescr)
            elif state == "cefcFRUPowerOperStatus":
                name = names(index)
            elif state.startswith("c3g"):
                name = descr
            elif state == "crepSegmentComplete":
                name = f"{descr}{index}"
            else:
                name = ucwords(_php_str(entry.get(descr, "State")))
            if state.startswith("c3g"):
                group = names(index)
            out.append((_sensor(sensor_class="state", sensor_oid=f"{num}.{index}", sensor_index=index,
                                sensor_type=state, sensor_descr=_php_str(name).strip(" \t\n\r\0\x0b"),
                                sensor_current=entry.get(state), entPhysicalIndex=index, group=group),
                        cisco_states(state)))
    return out


def discover_cisco_sensors(probe, os_name: str, bad_regex: list, groups: list, ports=None) -> list:
    """[(source, sensor, states)] for the Cisco family, in LibreNMS's source order."""
    names = _EntityNames(probe, groups)
    out = [("entity-sensor", s, None)
           for s in discover_entity_sensors(probe, os_name, bad_regex, groups, ports)]
    out += [("cisco-count", s, None) for s in _counts(probe, groups, names)]
    out += [("cisco-temperature", s, None) for s in _temperatures(probe, groups, names)]
    out += [("cisco-state", s, st) for s, st in _states(probe, groups, names, ports)]
    return out


def cisco_states(state: str) -> list:
    def st(*rows):
        return [{"value": v, "generic": g, "descr": d} for v, g, d in rows]
    if state in ("cRFStatusUnitState", "cRFStatusPeerUnitState"):
        return st((1, 3, "notKnown"), (2, 0, "disabled"), (3, 1, "initialization"), (4, 1, "negotiation"),
                  (5, 1, "standbyCold"), (6, 1, "standbyColdConfig"), (7, 1, "standbyColdFileSys"),
                  (8, 1, "standbyColdBulk"), (9, 0, "standbyHot"), (10, 1, "activeFast"), (11, 1, "activeDrain"),
                  (12, 1, "activePreconfig"), (13, 1, "activePostconfig"), (14, 0, "active"),
                  (15, 1, "activeExtraload"), (16, 1, "activeHandback"))
    if state == "cRFCfgRedundancyOperMode":
        return st((1, 0, "nonRedundant"), (2, 0, "staticLoadShareNonRedundant"),
                  (3, 0, "dynamicLoadShareNonRedundant"), (4, 0, "staticLoadShareRedundant"),
                  (5, 0, "dynamicLoadShareRedundant"), (6, 0, "coldStandbyRedundant"),
                  (7, 0, "warmStandbyRedundant"), (8, 0, "hotStandbyRedundant"))
    if state == "cswRingRedundant":
        return st((1, 0, "true"), (2, 2, "false"))
    if state == "cswSwitchRole":
        return st((1, 0, "master"), (2, 0, "member"), (3, 0, "notMember"), (4, 0, "standby"))
    if state == "cswSwitchState":
        return st((1, 1, "waiting"), (2, 1, "progressing"), (3, 1, "added"), (4, 0, "ready"), (5, 2, "sdmMismatch"),
                  (6, 2, "verMismatch"), (7, 2, "featureMismatch"), (8, 2, "newMasterInit"), (9, 1, "provisioned"),
                  (10, 2, "invalid"), (11, 1, "removed"))
    if state == "cefcFRUPowerOperStatus":
        return st((1, 2, "off (other)"), (2, 0, "on"), (3, 1, "off (admin)"), (4, 2, "off (denied)"),
                  (5, 2, "off (environmental)"), (6, 2, "off (temperature)"), (7, 2, "off (fan)"), (8, 2, "failed"),
                  (9, 1, "on (fan failed)"), (10, 2, "off (cooling)"), (11, 2, "off (connector rating)"),
                  (12, 1, "on (no inline power)"))
    if state == "c3gModemStatus":
        return st((1, 3, "unknown"), (2, 2, "offline"), (3, 0, "online"), (4, 1, "low power mode"))
    if state == "c3gGsmCurrentBand":
        return st((1, 3, "unknown"), (2, 2, "invalid"), (3, 3, "none"), (4, 0, "gsm850"), (5, 0, "gsm900"),
                  (6, 0, "gsm1800"), (7, 0, "gsm1900"), (8, 0, "wcdma800"), (9, 0, "wcdma850"),
                  (10, 0, "wcdma1900"), (11, 0, "wcdma2100"), (12, 0, "lte band"))
    if state == "c3gGsmPacketService":
        return st((1, 3, "unknown"), (2, 1, "none"), (3, 0, "gprs"), (4, 0, "edge"), (5, 0, "umts wcdma"),
                  (6, 0, "hsdpa"), (7, 0, "hsupa"), (8, 0, "hspa"), (9, 0, "hspa plus"), (10, 0, "lte"))
    if state == "c3gGsmCurrentRoamingStatus":
        return st((1, 3, "unknown"), (2, 0, "roaming"), (3, 0, "home"))
    if state == "c3gGsmSimStatus":
        return st((1, 3, "unknown"), (2, 0, "ok"), (3, 0, "not inserted"), (4, 1, "removed"), (5, 2, "initFailure"),
                  (6, 2, "generalFailure"), (7, 2, "locked"), (8, 2, "chv1Blocked"), (9, 2, "chv2Blocked"),
                  (10, 2, "chv1Rejected"), (11, 2, "wcchv2Rejecteddma2100"), (12, 2, "mepLocked"),
                  (13, 2, "networkRejected"))
    if state == "crepSegmentComplete":
        return st((0, 3, "unknown"), (1, 0, "complete"), (2, 2, "incomplete"))
    return st((1, 0, "normal"), (2, 1, "warning"), (3, 2, "critical"), (4, 3, "shutdown"), (5, 3, "notPresent"),
              (6, 2, "notFunctioning"))
