from lapsemon.defs import DefinitionStore
from lapsemon.entity_sensor import (NOT_PORTED, discover_entity_sensors, entity_descr,
                                    entity_sensor_scale, ucwords)
from lapsemon.recorded import RecordedProbe, parse_snmprec
from lapsemon.ports import Ports
from lapsemon.sensors import discover_sensors, dump_rows

ENT = "1.3.6.1.2.1.47.1.1.1.1"
SEN = "1.3.6.1.2.1.99.1.1.1"


def rec(rows):
    """rows: index -> (name, descr, type, scale, precision, value, status)"""
    lines = []
    for col, pos, code in ((2, 1, "4"), (7, 0, "4")):
        lines += [f"{ENT}.{col}.{i}|{code}|{r[pos]}" for i, r in rows.items()]
    for col, pos in ((1, 2), (2, 3), (3, 4), (4, 5), (5, 6)):
        lines += [f"{SEN}.{col}.{i}|2|{r[pos]}" for i, r in rows.items()]
    return parse_snmprec("\n".join(lines))


def test_scale():
    assert entity_sensor_scale("units", 1) == (10, 1)
    assert entity_sensor_scale("milli", 0) == (1000, 1)
    assert entity_sensor_scale("milli", 2) == (100000, 1)
    assert entity_sensor_scale("kilo", 1) == (1, 100)            # common factor removed
    assert entity_sensor_scale("yocto", 0) is None               # divisor beyond 10^18
    assert entity_sensor_scale(None, "x") == (1, 1)


def test_descr_rewrites():
    assert ucwords("power supply 1\tfan") == "Power Supply 1\tFan"
    assert entity_descr("PowerSupply1 Sensor") == "PSU 1"
    assert entity_descr("temperatures Route Processor Rev. 1.2 inlet") == "RP inlet"


def test_entity_sensors(idx):
    rows = {
        1: ("cpu temperature sensor", "CPU", 8, 9, 1, 455, 1),        # celsius, units, precision 1
        2: ("psu1 input", "PSU", 4, 8, 0, 12010, 1),                  # voltsDC, milli
        3: ("dead fan", "Fan", 10, 9, 0, 0, 3),                       # nonoperational: skipped
        4: ("hot", "Hot", 8, 9, 0, 250, 1),                           # > 200 C: skipped
        5: ("chassis", "Chassis", 12, 9, 0, 1, 1),                    # truthvalue: not a class
        6: ("bogus", "Bogus", 8, 9, 0, -127, 1),                      # -127: skipped
    }
    probe = RecordedProbe(rec(rows), symbols=idx, groups=["standard", "pysnmp"])
    got = {s["sensor_index"]: s for s in discover_entity_sensors(probe, "linux")}
    assert sorted(got) == ["1", "2"]
    t = got["1"]
    assert (t["sensor_class"], t["sensor_descr"], t["sensor_current"], t["sensor_divisor"]) == \
        ("temperature", "Cpu Temperature", 45.5, 10)
    assert t["sensor_oid"] == ".1.3.6.1.2.1.99.1.1.1.4.1" and t["entPhysicalIndex"] == "1"
    v = got["2"]
    assert (v["sensor_class"], v["sensor_descr"], v["sensor_current"], v["sensor_divisor"]) == \
        ("voltage", "Psu1 Input", 12.01, 1000)
    assert discover_entity_sensors(probe, "asa") == []            # ASA overrides it in PHP
    assert "asa" in NOT_PORTED and "ios" not in NOT_PORTED and "linux" not in NOT_PORTED
    assert discover_entity_sensors(probe, "linux", ["/^cpu/"]) and \
        [s["sensor_index"] for s in discover_entity_sensors(probe, "linux", ["/^cpu/"])] == ["2"]


def test_sources_merge_with_limits(idx):
    rows = {1: ("inlet", "Inlet", 8, 9, 0, 30, 1)}
    probe = RecordedProbe(rec(rows), symbols=idx, groups=["standard", "pysnmp"])
    sensors, states = discover_sensors(probe, DefinitionStore.load(), "linux")
    out = dump_rows(sensors, states)["sensors"]
    ent = [s for s in out if s["sensor_source"] == "entity-sensor"]
    assert len(ent) == 1 and ent[0]["sensor_type"] == "entity-sensor"
    assert (ent[0]["sensor_limit"], ent[0]["sensor_limit_low"]) == (50, 20)    # guessed on create


def test_arista_dom_power_and_groups(idx):
    rows = {
        100601110: ("", "Rx power sensor", 6, 9, 0, 3981, 1),
        100006001: ("Cpu temp sensor", "x", 8, 9, 1, 412, 1),
    }
    # Arista names its DOM sensors through entPhysicalName
    r = rec(rows)
    name = r[f"{ENT}.7.100601110"].__class__(f"{ENT}.7.100601110", "OCTET STRING", b"DOM Rx Power for Ethernet1")
    r[f"{ENT}.7.100601110"] = name
    probe = RecordedProbe(r, symbols=idx, groups=["standard", "pysnmp"])
    got = {s["sensor_index"]: s for s in discover_entity_sensors(probe, "arista_eos", ports=Ports.from_rows([{"ifName": "Ethernet1", "ifIndex": "1"}]))}
    dom = got["100601110"]
    assert (dom["sensor_class"], dom["sensor_divisor"], dom["user_func"]) == ("dbm", 10, "uw_to_dbm")
    assert round(dom["sensor_current"], 2) == -4.0
    assert (dom["group"], dom["entPhysicalIndex"]) == ("transceiver", "1")
    assert (got["100006001"]["group"], got["100006001"]["sensor_descr"]) == ("System", "Cpu Temp")
    nop = {s["sensor_index"]: s for s in discover_entity_sensors(probe, "arista_eos", ports=Ports.none())}
    assert (nop["100601110"]["group"], nop["100601110"]["entPhysicalIndex"]) == ("SFPs", "100601110")
