from lapsemon.cisco import cisco_states, discover_cisco_sensors
from lapsemon.defs import DefinitionStore
from lapsemon.ports import Ports
from lapsemon.recorded import RecordedProbe, parse_snmprec
from lapsemon.sensors import discover_sensors, dump_rows

ENT = "1.3.6.1.2.1.47.1.1.1.1"
SEN = "1.3.6.1.2.1.99.1.1.1"
CES = "1.3.6.1.4.1.9.9.91.1"
ENV = "1.3.6.1.4.1.9.9.13.1.3.1"
GROUPS = ["cisco", "standard", "pysnmp"]

# index: (entPhysicalName, class, containedIn)
ENTITIES = {
    1: ("Chassis", 3, 0),
    7: ("inlet", 8, 1),
    1000: ("Te1/1", 9, 1),            # a module named like its port
    1001: ("Temp: CPU", 8, 1),
    1002: ("Te1/1 Receive Power Sensor", 8, 1000),
    1003: ("Te1/2 Transmit Power Sensor", 8, 1100),
    1100: ("SFP-10G-LR", 9, 1),       # a transceiver
    1200: ("Te0/0/0/1 Tx Power", 8, 1),
}
# index: (type, scale, precision, value, measured)
CISCO_SENSORS = {
    1001: (8, 9, 0, 41, 0),           # celsius
    1002: (14, 9, 1, -23, 0),         # dBm, precision 1
    1003: (14, 9, 1, -15, 0),
    1200: (6, 8, 0, 500, 0),          # watts, milli
}
# (sensor, threshold): (severity, relation, value)
THRESHOLDS = {
    (1001, 1): (20, 3, 60),           # major greaterThan
    (1001, 2): (10, 3, 50),           # minor greaterThan
    (1001, 3): (30, 1, 0),            # critical lessThan 0: no use for a temperature
}


def recording():
    lines = []
    for i, (name, cls, parent) in ENTITIES.items():
        lines += [f"{ENT}.2.{i}|4|{name}", f"{ENT}.4.{i}|2|{parent}", f"{ENT}.5.{i}|2|{cls}",
                  f"{ENT}.7.{i}|4|{name}"]
    lines.append("1.3.6.1.2.1.31.1.1.1.1.5|4|Te1/1")
    for i, (typ, scale, prec, value, measured) in CISCO_SENSORS.items():
        lines += [f"{CES}.1.1.1.{i}|2|{typ}", f"{CES}.1.1.2.{i}|2|{scale}", f"{CES}.1.1.3.{i}|2|{prec}",
                  f"{CES}.1.1.4.{i}|2|{value}", f"{CES}.1.1.8.{i}|2|{measured}"]
    for (i, t), (sev, rel, value) in THRESHOLDS.items():
        lines += [f"{CES}.2.1.2.{i}.{t}|2|{sev}", f"{CES}.2.1.3.{i}.{t}|2|{rel}", f"{CES}.2.1.4.{i}.{t}|2|{value}"]
    # ENTITY-SENSOR-MIB: 1001 is replaced by the Cisco sensor, 7 stays
    for i, value in ((1001, 40), (7, 30)):
        lines += [f"{SEN}.1.{i}|2|8", f"{SEN}.2.{i}|2|9", f"{SEN}.3.{i}|2|0", f"{SEN}.4.{i}|2|{value}",
                  f"{SEN}.5.{i}|2|1"]
    # CISCO-ENVMON-MIB temperatures: 2 is not present
    for i, (descr, value, threshold, state) in {1: ("chassis inlet", 30, 70, 1), 2: ("absent", 0, 0, 5)}.items():
        lines += [f"{ENV}.2.{i}|4|{descr}", f"{ENV}.3.{i}|66|{value}", f"{ENV}.4.{i}|2|{threshold}",
                  f"{ENV}.6.{i}|2|{state}"]
    return parse_snmprec("\n".join(sorted(lines, key=lambda l: [int(p) for p in l.split("|")[0].split(".")])))


def sensors(idx, os_name="ios", ports=None):
    probe = RecordedProbe(recording(), symbols=idx, groups=GROUPS)
    return discover_cisco_sensors(probe, os_name, [], GROUPS, ports if ports is not None else Ports.none())


def test_cisco_entity_sensors(idx):
    ports = Ports.from_rows([{"ifName": "Te1/1", "ifIndex": "5"}], transceivers=["1100"])
    got = {(s["sensor_type"], s["sensor_index"]): s for src, s, _ in sensors(idx, ports=ports)
           if src == "entity-sensor"}
    cpu = got[("cisco-entity-sensor", "1001")]
    assert (cpu["sensor_class"], cpu["sensor_descr"], cpu["sensor_current"]) == ("temperature", "CPU", 41)
    assert (cpu["sensor_limit"], cpu["sensor_limit_warn"], cpu["sensor_limit_low"], cpu["sensor_limit_low_warn"]) == \
        (60, 50, -5, -1)
    rx = got[("cisco-entity-sensor", "1002")]
    assert (rx["sensor_class"], rx["sensor_descr"], rx["sensor_divisor"]) == ("dbm", "Te1/1 Receive Power", 10)
    assert round(rx["sensor_current"], 1) == -2.3
    assert (rx["entPhysicalIndex"], rx["entPhysicalIndex_measured"], rx["group"]) == ("5", "ports", "transceiver")
    tx = got[("cisco-entity-sensor", "1003")]
    assert (tx["entPhysicalIndex"], tx["group"]) == ("1100", "transceiver")
    # the base ENTITY-SENSOR-MIB row of the same class and index is dropped, the others stay
    assert ("entity-sensor", "1001") not in got and ("entity-sensor", "7") in got


def test_no_ports_no_port_link(idx):
    got = {s["sensor_index"]: s for src, s, _ in sensors(idx) if src == "entity-sensor"}
    assert (got["1002"]["entPhysicalIndex"], got["1002"]["group"]) == ("1002", None)


def test_iosxr_dbm_copies(idx):
    rows = [s for src, s, _ in sensors(idx, "iosxr") if src == "entity-sensor"]
    power = [s for s in rows if s["sensor_index"] == "1200"]
    assert sorted(s["sensor_class"] for s in power) == ["dbm", "power"]
    dbm = next(s for s in power if s["sensor_class"] == "dbm")
    assert (dbm["sensor_multiplier"], dbm["user_func"]) == (1000, "mw_to_dbm")
    assert round(dbm["sensor_current"], 2) == 26.99


def test_envmon_temperature_and_state(idx):
    out = sensors(idx)
    temps = [s for src, s, _ in out if src == "cisco-temperature"]
    assert [(s["sensor_index"], s["sensor_descr"], s["sensor_limit"]) for s in temps] == [("1", "Chassis Inlet", "70")]
    states = {s["sensor_index"]: (s, st) for src, s, st in out if src == "cisco-state"}
    assert {i: s["sensor_descr"] for i, (s, _) in states.items()} == {"1": "Chassis Inlet", "2": "Absent"}
    assert states["2"][0]["sensor_current"] == "5" and states["2"][1] == cisco_states("ciscoEnvMonTemperatureState")
    assert cisco_states("cswRingRedundant")[1] == {"value": 2, "generic": 2, "descr": "false"}


def test_discover_sensors_routes_cisco(idx):
    probe = RecordedProbe(recording(), symbols=idx, groups=GROUPS)
    found, translations = discover_sensors(probe, DefinitionStore.load(), "ios", ports=Ports.none())
    out = dump_rows(found, translations)
    assert {r["sensor_source"] for r in out["sensors"]} >= {"entity-sensor", "cisco-temperature", "cisco-state"}
    inlet = next(r for r in out["sensors"] if r["sensor_source"] == "cisco-temperature")
    assert (inlet["sensor_limit"], inlet["sensor_limit_low"]) == (70, 20)     # low guessed on create
    assert {r["state_name"] for r in out["state_indexes"]} == {"ciscoEnvMonTemperatureState"}


# Catalyst 4500 IOS 12.2(54)SG1 DOM thresholds, as walked: (severity, relation, value, evaluation)
C4500_VOLTAGE = [(20, 4, 36, 2), (10, 4, 35, 2), (10, 2, 31, 2), (20, 2, 30, 2)]       # precision 1, sensor 2
C4500_BIAS = [(20, 4, 1310, 2), (10, 4, 1310, 2), (10, 2, 1310, 2), (20, 2, 1310, 1)]  # placeholders
C4500_TEMP = [(20, 4, 750, 2), (10, 4, 700, 2), (10, 2, 0, 2), (20, 2, -50, 2)]       # consistent

NAMES = {20: "major", 10: "minor"}
RELS = {4: "greaterOrEqual", 2: "lessOrEqual"}


def table(rows):
    p = "CISCO-ENTITY-SENSOR-MIB::entSensorThreshold"
    return {str(i): {p + "Severity": NAMES[sev], p + "Relation": RELS[rel], p + "Value": str(v),
                     p + "Evaluation": "true" if ev == 1 else "false"}
            for i, (sev, rel, v, ev) in enumerate(rows, 1)}


def test_check_thresholds_c4500():
    from lapsemon.cisco import check_thresholds
    t, fix = check_thresholds("460", table(C4500_TEMP))
    assert fix is None and t == table(C4500_TEMP)
    t, fix = check_thresholds("324", table(C4500_VOLTAGE))
    assert fix == ("rescaled", 1)
    assert [r["CISCO-ENTITY-SENSOR-MIB::entSensorThresholdValue"] for r in t.values()] == ["360", "350", "310", "300"]
    assert check_thresholds("58", table(C4500_BIAS)) == ({}, ("dropped", None))
    no_eval = {k: {c: v for c, v in r.items() if not c.endswith("Evaluation")} for k, r in table(C4500_BIAS).items()}
    assert check_thresholds("58", no_eval) == (no_eval, None)         # nothing to check against: as LibreNMS


def test_c4500_limits_through_discovery(idx):
    lines = []
    for i, (name, typ, scale, prec, value, rows) in {
            1169: ("Te1/49 Supply Voltage Sensor", 4, 9, 2, 324, C4500_VOLTAGE),
            1221: ("Te1/49 Bias Current Sensor", 5, 8, 1, 58, C4500_BIAS)}.items():
        lines += [f"{ENT}.2.{i}|4|{name}", f"{ENT}.4.{i}|2|0", f"{ENT}.5.{i}|2|8", f"{ENT}.7.{i}|4|{name}",
                  f"{CES}.1.1.1.{i}|2|{typ}", f"{CES}.1.1.2.{i}|2|{scale}", f"{CES}.1.1.3.{i}|2|{prec}",
                  f"{CES}.1.1.4.{i}|2|{value}", f"{CES}.1.1.8.{i}|2|0"]
        for t, (sev, rel, v, ev) in enumerate(rows, 1):
            lines += [f"{CES}.2.1.{c}.{i}.{t}|2|{x}" for c, x in ((2, sev), (3, rel), (4, v), (5, ev))]
    rec = parse_snmprec("\n".join(sorted(lines, key=lambda l: [int(p) for p in l.split("|")[0].split(".")])))
    probe = RecordedProbe(rec, symbols=idx, groups=GROUPS)
    found, translations = discover_sensors(probe, DefinitionStore.load(), "ios", ports=Ports.none())
    out = dump_rows(found, translations)
    got = {r["sensor_index"]: r for r in out["sensors"] if r["sensor_type"] == "cisco-entity-sensor"}
    v = got["1169"]
    assert (v["sensor_current"], v["sensor_limit_low"], v["sensor_limit_low_warn"], v["sensor_limit_warn"],
            v["sensor_limit"]) == (3.24, 3, 3.1, 3.5, 3.6)
    b = got["1221"]
    assert (b["sensor_limit_low"], b["sensor_limit"]) == (None, None)
    assert {f["sensor_index"]: f["threshold_fixup"] for f in out["lapsemon_fixups"]} == \
        {"1169": ["rescaled", 1], "1221": ["dropped", None]}
