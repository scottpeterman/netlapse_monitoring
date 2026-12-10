from lapsemon.defs import DefinitionStore, Discovery
from lapsemon.recorded import RecordedProbe, parse_snmprec
from lapsemon.sensors import db_double, discover_sensors, dump_rows, parse_value
from lapsemon.yamldisc import (can_skip_item, get_value_from_data, number_cast, php_div, php_int,
                               php_round, references, simple_template)

SNMPREC = """1.3.6.1.4.1.99.5.1.1.1|4|CPU
1.3.6.1.4.1.99.5.1.1.2|4|Inlet
1.3.6.1.4.1.99.5.1.1.3|4|Spare
1.3.6.1.4.1.99.5.1.2.1|2|415
1.3.6.1.4.1.99.5.1.2.2|2|228
1.3.6.1.4.1.99.5.1.2.3|2|0
1.3.6.1.4.1.99.5.1.3.1|2|1
1.3.6.1.4.1.99.5.1.3.2|2|2
1.3.6.1.4.1.99.5.1.3.3|2|1
"""

YAML = {"modules": {"sensors": {
    "temperature": {"options": {"skip_values": [0]}, "data": [{
        "oid": "TEST-MIB::tempTable",
        "value": "TEST-MIB::tempValue",
        "num_oid": ".1.3.6.1.4.1.99.5.1.2.{{ $index }}",
        "descr": "{{ TEST-MIB::tempDescr }} sensor",
        "divisor": 10,
        "high_limit": 80,
    }]},
    "state": {"data": [{
        "oid": "TEST-MIB::tempTable",
        "value": "TEST-MIB::tempState",
        "num_oid": ".1.3.6.1.4.1.99.5.1.3.{{ $index }}",
        "descr": "{{ TEST-MIB::tempDescr|upper }}",
        "index": "tempState.{{ $index }}",
        "state_name": "TEST-MIB::tempState",
        "states": [{"descr": "ok", "value": 1, "generic": 0},
                   {"descr": "failed", "value": 2, "generic": 2}],
        "skip_values": [{"oid": "TEST-MIB::tempDescr", "op": "=", "value": "Spare"}],
    }]},
}}}


def store_with_test_os():
    store = DefinitionStore.load()
    store._discovery["arista_eos"] = Discovery("arista_eos", YAML)
    return store


def test_php_semantics():
    assert php_int("12abc") == 12 and php_int("0.9") == 0 and php_int("x") == 0
    assert php_div(415, 10) == 41.5 and php_div(40, 10) == 4 and isinstance(php_div(40, 10), int)
    assert php_round(2.5) == 3.0 and php_round(-2.5) == -3.0 and php_round(1.005, 2) == 1.01
    assert number_cast("42") == 42 and number_cast("4.50") == 4.5 and number_cast("x") == 0
    assert db_double(12 * 1.15) == 13.8          # PHP binds floats with 14 significant digits


def test_templates_and_lookups():
    assert simple_template("{{ $index }}/{{ $x|replace('a','b')|upper }}", {"index": "1.2", "x": "aa"}) == "1.2/BB"
    assert simple_template("{{ $missing }}x", {}) == "x"
    pre = {"T::t": {"1.5": {"T::a": "A", "T::b": "B"}}, "T::c": {"5": {"T::c": "C"}}}
    item = {"oid": "T::t"}
    assert get_value_from_data("T::a", "1.5", item, pre) == "A"
    assert get_value_from_data("T::c:1", "1.5", item, pre) == "C"          # sub-index
    assert get_value_from_data("nothing", "1.5", item, pre) is None
    assert references({"oid": "x", "descr": "{{ T::a }} {{ $index }}", "group": "T::g:0-1",
                       "skip_values": [{"oid": "T::s.0", "value": 1}]}) == ["T::a", "T::g", "T::s"]


def test_skip_values():
    pre = {"T::t": {"1": {"T::kind": "6"}}}
    item = {"oid": "T::t", "skip_values": [{"oid": "T::kind", "op": "not_in_array", "value": [6, 7]}]}
    assert not can_skip_item(5, "1", item, {}, pre)
    assert can_skip_item(5, "1", {**item, "skip_values": [{"oid": "index", "op": "=", "value": "1"}]}, {}, pre)
    assert can_skip_item(0, "1", {"oid": "T::t"}, {"skip_values": [0]}, pre)
    assert can_skip_item(-5, "1", {"oid": "T::t", "skip_value_lt": [0]}, {}, pre)
    assert can_skip_item(5, "1", {"oid": "T::t"}, {}, pre, ) is False


def test_value_parsing():
    assert parse_value("42", "temperature", {}) == ("42", None)
    assert parse_value("23.5 C", "temperature", {}) == ("23.5", None)
    assert parse_value("75 F", "temperature", {}) == ("75", "fahrenheit_to_celsius")
    assert parse_value("failed", "state", {"states": [{"descr": "failed", "value": 2}]}) == (2, None)
    assert parse_value("n/a", "voltage", {}) == (None, None)


def test_discover_sensors(idx):
    probe = RecordedProbe(parse_snmprec(SNMPREC), symbols=idx, groups=["standard", "pysnmp"])
    sensors, states = discover_sensors(probe, store_with_test_os(), "arista_eos")
    out = dump_rows(sensors, states)
    temps = [r for r in out["sensors"] if r["sensor_class"] == "temperature"]
    assert [(t["sensor_index"], t["sensor_descr"], t["sensor_current"]) for t in temps] == [
        ("1", "CPU sensor", 41.5), ("2", "Inlet sensor", 22.8)]           # index 3 skipped: value 0
    t = temps[0]
    assert t["sensor_oid"] == ".1.3.6.1.4.1.99.5.1.2.1"
    assert t["sensor_type"] == "arista_eos" and t["sensor_source"] == "yaml"
    assert t["sensor_limit"] == 80                 # literal limit: not scaled
    assert t["sensor_limit_low"] == 31.5           # guessed: current - 10
    assert t["sensor_divisor"] == 10 and t["sensor_multiplier"] == 1 and t["rrd_type"] == "GAUGE"
    st = [r for r in out["sensors"] if r["sensor_class"] == "state"]
    assert [(s["sensor_index"], s["sensor_descr"], s["sensor_current"]) for s in st] == [
        ("tempState.1", "CPU", 1), ("tempState.2", "INLET", 2)]            # Spare skipped
    assert st[0]["sensor_type"] == "TEST-MIB::tempState" and st[0]["state_name"] == "TEST-MIB::tempState"
    assert out["state_indexes"] == [
        {"state_name": "TEST-MIB::tempState", "state_descr": "ok", "state_value": 1, "state_generic_value": 0},
        {"state_name": "TEST-MIB::tempState", "state_descr": "failed", "state_value": 2, "state_generic_value": 2}]
    assert list(t) == ["sensor_deleted", "sensor_class", "poller_type", "sensor_oid", "sensor_index",
                       "sensor_type", "sensor_source", "sensor_descr", "group", "category",
                       "sensor_divisor", "sensor_multiplier", "sensor_current", "sensor_limit",
                       "sensor_limit_warn", "sensor_limit_low", "sensor_limit_low_warn", "sensor_alert",
                       "sensor_custom", "entPhysicalIndex", "entPhysicalIndex_measured", "sensor_prev",
                       "user_func", "rrd_type", "state_name"]
