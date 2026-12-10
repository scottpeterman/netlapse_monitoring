"""Shared fixtures."""

import json
import sqlite3

import pytest

from lapsemon.symbols import SymbolIndex

# Same layout lnmsc --index writes.
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE modules(id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL, UNIQUE(name, source));
CREATE TABLE group_modules(grp TEXT NOT NULL, module TEXT NOT NULL, module_id INTEGER NOT NULL,
                           role TEXT NOT NULL, PRIMARY KEY(grp, module));
CREATE TABLE symbols(module_id INTEGER NOT NULL, name TEXT NOT NULL, oid TEXT NOT NULL, kind TEXT NOT NULL,
                     syntax TEXT, base_type TEXT, access TEXT, units TEXT, enums TEXT, row_index TEXT,
                     display_hint TEXT, PRIMARY KEY(module_id, name));
CREATE TABLE aliases(module_id INTEGER NOT NULL, original TEXT NOT NULL, name TEXT NOT NULL,
                     PRIMARY KEY(module_id, original));
"""


@pytest.fixture
def idx(tmp_path):
    path = tmp_path / "symbols.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    mods = [(1, "SNMPv2-MIB", "pysnmp"), (2, "IF-MIB", "IF-MIB"),
            (3, "JUNIPER-MIB", "juniper/JUNIPER-MIB"), (4, "ZS-MIB", "zscaler/ZS-MIB"),
            (5, "CAMBIUM-MIB", "cambium/600/CAMBIUM-MIB"), (6, "SHADOW-MIB", "SHADOW-MIB"),
            (7, "SHADOW-MIB", "juniper/SHADOW-MIB"), (8, "TEST-MIB", "TEST-MIB")]
    con.executemany("INSERT INTO modules VALUES(?,?,?)", mods)
    con.executemany("INSERT INTO group_modules VALUES(?,?,?,?)", [
        ("pysnmp", "SNMPv2-MIB", 1, "builtin"), ("standard", "IF-MIB", 2, "own"),
        ("standard", "SHADOW-MIB", 6, "own"),
        ("juniper", "JUNIPER-MIB", 3, "own"), ("juniper", "IF-MIB", 2, "dep"),
        ("juniper", "SHADOW-MIB", 7, "own"),
        ("zscaler", "ZS-MIB", 4, "own"), ("cambium", "CAMBIUM-MIB", 5, "own"),
        ("standard", "TEST-MIB", 8, "own")])
    con.executemany("INSERT INTO symbols(module_id, name, oid, kind, syntax, base_type, access, "
                    "units, enums, row_index) VALUES(?,?,?,?,?,?,?,?,?,?)", [
        (1, "sysDescr", "1.3.6.1.2.1.1.1", "scalar", "DisplayString", "OctetString",
         "read-only", None, None, None),
        (2, "ifDescr", "1.3.6.1.2.1.2.2.1.2", "column", "DisplayString", "OctetString",
         "read-only", None, None, None),
        (3, "jnxOperatingState", "1.3.6.1.4.1.2636.3.1.13.1.6", "column", "Integer32",
         "Integer32", "read-only", None, json.dumps({"running": 2, "down": 6}), None),
        (4, "smsm-cur-conn", "1.3.6.1.4.1.99.1", "scalar", "Integer32", "Integer32",
         "read-only", None, None, None),
        (5, "cambiumTemp", "1.3.6.1.4.1.161.1", "scalar", "Integer32", "Integer32",
         "read-only", "C", None, None),
        (7, "onlyInVendorCopy", "1.3.6.1.4.1.2636.9", "scalar", "Integer32", "Integer32",
         "read-only", None, None, None)])
    con.execute("INSERT INTO aliases VALUES(4, 'smsm_cur_conn', 'smsm-cur-conn')")
    con.execute("UPDATE symbols SET display_hint='255a' WHERE name IN ('sysDescr', 'ifDescr')")
    # TEST-MIB: a small sensor table for value-rule and sensor tests (enterprises.99.5)
    con.executemany("INSERT INTO symbols VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
        (8, "tempTable", "1.3.6.1.4.1.99.5", "table", None, None, None, None, None, None, None),
        (8, "tempEntry", "1.3.6.1.4.1.99.5.1", "row", None, None, None, None, None,
         json.dumps([[0, "TEST-MIB", "tempIndex"]]), None),
        (8, "tempDescr", "1.3.6.1.4.1.99.5.1.1", "column", "DisplayString", "OctetString",
         "read-only", None, None, None, "255a"),
        (8, "tempValue", "1.3.6.1.4.1.99.5.1.2", "column", "Integer32", "Integer32",
         "read-only", "deci-C", None, None, None),
        (8, "tempState", "1.3.6.1.4.1.99.5.1.3", "column", "Integer32", "Integer32",
         "read-only", None, json.dumps({"ok": 1, "failed": 2}), None, None),
        (8, "tempMac", "1.3.6.1.4.1.99.5.1.4", "column", "MacAddress", "OctetString",
         "read-only", None, None, None, "1x:"),
        (8, "tempCenti", "1.3.6.1.4.1.99.5.1.5", "column", "Integer32", "Integer32",
         "read-only", None, None, None, "d-2"),
        (8, "tempUp", "1.3.6.1.4.1.99.5.1.6", "column", "TimeTicks", "TimeTicks",
         "read-only", None, None, None, None)])
    # ENTITY-MIB and ENTITY-SENSOR-MIB columns for the entity-sensor tests
    con.executemany("INSERT INTO modules VALUES(?,?,?)", [(9, "ENTITY-MIB", "ENTITY-MIB"),
                                                          (10, "ENTITY-SENSOR-MIB", "ENTITY-SENSOR-MIB")])
    con.executemany("INSERT INTO group_modules VALUES(?,?,?,?)", [
        ("standard", "ENTITY-MIB", 9, "own"), ("standard", "ENTITY-SENSOR-MIB", 10, "own")])
    types = {"other": 1, "unknown": 2, "voltsAC": 3, "voltsDC": 4, "amperes": 5, "watts": 6, "hertz": 7,
             "celsius": 8, "percentRH": 9, "rpm": 10, "cmm": 11, "truthvalue": 12, "specialEnum": 13,
             "dBm": 14}
    scales = {"yocto": 1, "zepto": 2, "atto": 3, "femto": 4, "pico": 5, "nano": 6, "micro": 7,
              "milli": 8, "units": 9, "kilo": 10, "mega": 11, "giga": 12, "tera": 13, "exa": 14,
              "peta": 15, "zetta": 16, "yotta": 17}
    status = {"ok": 1, "unavailable": 2, "nonoperational": 3}
    con.executemany("INSERT INTO symbols VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
        (9, "entPhysicalDescr", "1.3.6.1.2.1.47.1.1.1.1.2", "column", "SnmpAdminString", "OctetString",
         "read-only", None, None, None, "255t"),
        (9, "entPhysicalName", "1.3.6.1.2.1.47.1.1.1.1.7", "column", "SnmpAdminString", "OctetString",
         "read-only", None, None, None, "255t"),
        (10, "entPhySensorType", "1.3.6.1.2.1.99.1.1.1.1", "column", "EntitySensorDataType", "Integer32",
         "read-only", None, json.dumps(types), None, None),
        (10, "entPhySensorScale", "1.3.6.1.2.1.99.1.1.1.2", "column", "EntitySensorDataScale", "Integer32",
         "read-only", None, json.dumps(scales), None, None),
        (10, "entPhySensorPrecision", "1.3.6.1.2.1.99.1.1.1.3", "column", "EntitySensorPrecision",
         "Integer32", "read-only", None, None, None, None),
        (10, "entPhySensorValue", "1.3.6.1.2.1.99.1.1.1.4", "column", "EntitySensorValue", "Integer32",
         "read-only", None, None, None, None),
        (10, "entPhySensorOperStatus", "1.3.6.1.2.1.99.1.1.1.5", "column", "EntitySensorStatus",
         "Integer32", "read-only", None, json.dumps(status), None, None)])
    # ENTITY-MIB containment, IF-MIB ifName, CISCO-ENTITY-SENSOR-MIB and CISCO-ENVMON-MIB for the Cisco tests
    con.executemany("INSERT INTO modules VALUES(?,?,?)", [
        (11, "CISCO-ENTITY-SENSOR-MIB", "cisco/CISCO-ENTITY-SENSOR-MIB"),
        (12, "CISCO-ENVMON-MIB", "cisco/CISCO-ENVMON-MIB")])
    con.executemany("INSERT INTO group_modules VALUES(?,?,?,?)", [
        ("cisco", "CISCO-ENTITY-SENSOR-MIB", 11, "own"), ("cisco", "CISCO-ENVMON-MIB", 12, "own"),
        ("cisco", "ENTITY-MIB", 9, "dep"), ("cisco", "ENTITY-SENSOR-MIB", 10, "dep"),
        ("cisco", "IF-MIB", 2, "dep")])
    classes = {"other": 1, "unknown": 2, "chassis": 3, "backplane": 4, "container": 5, "powerSupply": 6,
               "fan": 7, "sensor": 8, "module": 9, "port": 10, "stack": 11, "cpu": 12}
    severity = {"other": 1, "minor": 10, "major": 20, "critical": 30}
    relation = {"lessThan": 1, "lessOrEqual": 2, "greaterThan": 3, "greaterOrEqual": 4, "equalTo": 5,
                "notEqualTo": 6}
    envstate = {"normal": 1, "warning": 2, "critical": 3, "shutdown": 4, "notPresent": 5, "notFunctioning": 6}
    ces = "1.3.6.1.4.1.9.9.91.1"
    env = "1.3.6.1.4.1.9.9.13.1.3"
    con.executemany("INSERT INTO symbols VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
        (9, "entPhysicalContainedIn", "1.3.6.1.2.1.47.1.1.1.1.4", "column", "Integer32", "Integer32",
         "read-only", None, None, None, None),
        (9, "entPhysicalClass", "1.3.6.1.2.1.47.1.1.1.1.5", "column", "PhysicalClass", "Integer32",
         "read-only", None, json.dumps(classes), None, None),
        (2, "ifName", "1.3.6.1.2.1.31.1.1.1.1", "column", "DisplayString", "OctetString",
         "read-only", None, None, None, "255a"),
        (11, "entSensorType", f"{ces}.1.1.1", "column", "SensorDataType", "Integer32", "read-only", None,
         json.dumps(types), None, None),
        (11, "entSensorScale", f"{ces}.1.1.2", "column", "SensorDataScale", "Integer32", "read-only", None,
         json.dumps(scales), None, None),
        (11, "entSensorPrecision", f"{ces}.1.1.3", "column", "SensorPrecision", "Integer32", "read-only",
         None, None, None, None),
        (11, "entSensorValue", f"{ces}.1.1.4", "column", "SensorValue", "Integer32", "read-only", None,
         None, None, None),
        (11, "entSensorMeasuredEntity", f"{ces}.1.1.8", "column", "PhysicalIndexOrZero", "Integer32",
         "read-only", None, None, None, None),
        (11, "entSensorThresholdSeverity", f"{ces}.2.1.2", "column", "CatAlarmSeverity", "Integer32",
         "read-write", None, json.dumps(severity), None, None),
        (11, "entSensorThresholdRelation", f"{ces}.2.1.3", "column", "SensorThresholdRelation", "Integer32",
         "read-write", None, json.dumps(relation), None, None),
        (11, "entSensorThresholdValue", f"{ces}.2.1.4", "column", "SensorValue", "Integer32",
         "read-write", None, None, None, None),
        (11, "entSensorThresholdEvaluation", f"{ces}.2.1.5", "column", "TruthValue", "Integer32",
         "read-only", None, json.dumps({"true": 1, "false": 2}), None, None),
        (12, "ciscoEnvMonTemperatureStatusTable", env, "table", None, None, None, None, None, None, None),
        (12, "ciscoEnvMonTemperatureStatusEntry", f"{env}.1", "row", None, None, None, None, None,
         json.dumps([[0, "CISCO-ENVMON-MIB", "ciscoEnvMonTemperatureStatusIndex"]]), None),
        (12, "ciscoEnvMonTemperatureStatusDescr", f"{env}.1.2", "column", "DisplayString", "OctetString",
         "read-only", None, None, None, "255a"),
        (12, "ciscoEnvMonTemperatureStatusValue", f"{env}.1.3", "column", "Gauge32", "Gauge32",
         "read-only", None, None, None, None),
        (12, "ciscoEnvMonTemperatureThreshold", f"{env}.1.4", "column", "Integer32", "Integer32",
         "read-only", None, None, None, None),
        (12, "ciscoEnvMonTemperatureState", f"{env}.1.6", "column", "CiscoEnvMonState", "Integer32",
         "read-only", None, json.dumps(envstate), None, None)])
    con.execute("INSERT INTO meta VALUES('lnmsc', 'test')")
    con.commit()
    con.close()
    return SymbolIndex(path)
