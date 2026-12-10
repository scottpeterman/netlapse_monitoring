import importlib.util
from collections import Counter
from pathlib import Path

from lapsemon.defs import DefinitionStore
from lapsemon.discover import IMPLEMENTED, SCORED_MODULES, discover
from lapsemon.recorded import RecordedProbe, parse_snmprec

SNMPREC = """1.3.6.1.2.1.1.1.0|4|Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6
1.3.6.1.2.1.1.2.0|6|1.3.6.1.4.1.30065.1.3011.7280.48.6
1.3.6.1.2.1.1.4.0|4|"noc@example.net" not set
1.3.6.1.2.1.1.5.0|4| Core-SW1
1.3.6.1.2.1.1.6.0|4|DC1 row 4
"""


def _tool():
    path = Path(__file__).resolve().parent.parent / "tools" / "golden_discover.py"
    spec = importlib.util.spec_from_file_location("golden_discover", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_discover_os_row():
    probe = RecordedProbe(parse_snmprec(SNMPREC), name="t")
    got = discover(probe, DefinitionStore.load())
    assert got.os_name == "arista_eos"
    assert set(got) == {"os", "sensors"}
    assert got["sensors"] == {}         # no sensor tables in this recording
    row = got["os"]["devices"][0]
    assert row["sysObjectID"] == ".1.3.6.1.4.1.30065.1.3011.7280.48.6"
    assert row["sysName"] == "core-sw1"                 # Device model: trim + lowercase
    assert row["sysContact"] == "noc@example.net "      # quotes and 'not set' removed
    assert row["location"] == "DC1 row 4"
    assert row["type"] == "network"
    # same columns, in the same order, as Os::dump selects
    assert list(row) == ["sysName", "sysObjectID", "sysDescr", "sysContact", "version", "hardware",
                         "features", "location", "os", "type", "serial", "icon"]


def test_unimplemented_modules_not_run():
    probe = RecordedProbe(parse_snmprec(SNMPREC), name="t")
    got = discover(probe, DefinitionStore.load(), ["os", "processors"])
    assert "processors" not in got
    assert set(IMPLEMENTED) <= set(SCORED_MODULES)


def test_golden_helpers():
    gd = _tool()
    names = {"arista_eos", "hpe-ilo"}
    assert gd.extract_variant("arista_eos", names) == ("arista_eos", "")
    assert gd.extract_variant("arista_eos_7280r", names) == ("arista_eos", "7280r")
    assert gd.extract_variant("hpe-ilo_5_with_bat", names) == ("hpe-ilo_5_with", "bat")   # upstream rule
    assert gd.cast({"a": [43.0, 0.5, "1"]}) == {"a": [43, 0.5, "1"]}

    miss = Counter()
    exp = [{"sensor_class": "temperature", "sensor_type": "x", "sensor_index": "1", "sensor_current": 40},
           {"sensor_class": "temperature", "sensor_type": "x", "sensor_index": "2", "sensor_current": 41}]
    act = [{"sensor_class": "temperature", "sensor_type": "x", "sensor_index": "1", "sensor_current": 39},
           {"sensor_class": "fanspeed", "sensor_type": "x", "sensor_index": "9", "sensor_current": 1}]
    t = gd.compare_table("sensors", exp, act, miss)
    assert t == {"expected": 2, "found": 1, "exact": 0, "fields": 4, "fields_ok": 3, "extra": 1,
                 "in_scope": 0, "in_scope_exact": 0}
    assert miss == Counter({("sensors", "sensor_current"): 1})
