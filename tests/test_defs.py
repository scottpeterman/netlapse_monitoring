import pytest

from lapsemon.defs import DefinitionStore, compare_values, php_regex, render_template


class NullProbe:
    """An SNMP layer where every extra get/walk comes back empty."""

    def get(self, oid, mib_dir, options):
        return None

    def walk(self, oid, mib_dir, options):
        return []


@pytest.fixture(scope="module")
def store():
    return DefinitionStore.load()


def test_bundled_definitions_load(store):
    assert len(store.os) > 800
    assert store.has_discovery("junos") and store.has_discovery("arista_eos")


def test_every_regex_compiles(store):
    problems = [p for p in store.validate() if "discovery file without a detection file" not in p]
    assert problems == []


@pytest.mark.parametrize("descr, oid, expected", [
    ("Juniper Networks, Inc. mx10003 internet router, kernel JUNOS 21.4R3-S5.4", ".1.3.6.1.4.1.2636.1.1.1.2.137", "junos"),
    ("Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6", "1.3.6.1.4.1.30065.1.3011.7280.48.6", "arista_eos"),
    ("Cisco IOS Software, C3750E Software (C3750E-UNIVERSALK9-M), Version 15.2(4)E10", ".1.3.6.1.4.1.9.1.516", "ios"),
    ("Cisco IOS Software [Cupertino], Catalyst L3 Switch Software (CAT9K_IOSXE), Version 17.9.4a", ".1.3.6.1.4.1.9.1.2494", "iosxe"),
    ("Cisco NX-OS(tm) nxos.9.3.8.bin, Software (nxos), Version 9.3(8)", ".1.3.6.1.4.1.9.12.3.1.3.1467", "nxos"),
    ("Something nobody knows", ".1.3.6.1.4.1.99999.1", "generic"),
])
def test_detect(store, descr, oid, expected):
    assert store.detect(descr, oid) == expected


def test_linux_needs_a_probe(store):
    descr, oid = "Linux core1 5.15.0-91-generic #101-Ubuntu SMP x86_64", ".1.3.6.1.4.1.8072.3.2.10"
    assert store.detect(descr, oid) == "generic"
    assert store.detect(descr, oid, probe=NullProbe()) == "linux"


def test_os_field_regex(store):
    rx = store.discovery("arista_eos").os_regexes()[0]
    m = rx.search("Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6")
    assert m.groupdict() == {"version": "4.28.3M", "hardware": "DCS-7280SR-48C6"}


def test_yaml_12_scalars(store):
    """on/off/yes/no stay strings, as they do under LibreNMS's YAML 1.2 parser."""
    labels = [
        state["descr"]
        for name in store.os
        for item in store.discovery(name).sensors
        for state in (item.get("states") or [])
    ]
    assert labels and all(isinstance(label, str) for label in labels)
    assert {"on", "off"} & {label.lower() for label in labels}


def test_discovery_accessors(store):
    disc = store.discovery("junos")
    assert disc.tables() and disc.sensors
    assert all("::" in sym for sym in disc.symbols())
    item = store.discovery("arista_eos").sensors[0]
    assert item.sensor_class == "state"
    assert "index" in item.refs()


def test_render_template():
    assert render_template(".1.3.6.1.2.1.131.1.1.1.3.{{ $index }}", "100002.3") == ".1.3.6.1.2.1.131.1.1.1.3.100002.3"
    out = render_template("{{ $subindex1 }}/{{ FOO-MIB::bar:0 }} x{{ $count }}", "7.9", 2, resolver=lambda n: f"[{n}]")
    assert out == "9/[FOO-MIB::bar:0] x2"
    with pytest.raises(ValueError):
        render_template("{{ $index|replace('a','b') }}", "1")


def test_compare_values():
    assert compare_values("6", [6, 7], "in_array")
    assert compare_values("6", [8, 9], "not_in_array")
    assert not compare_values("Junos 21", "junos", "contains")
    assert compare_values("12", 12, "=")
    assert compare_values("5", "10", "<")
    assert compare_values("abc", "/^AB/i", "regex")
    assert compare_values(None, False, "=")
    assert not compare_values(None, True, "exists")


def test_php_regex_rejects_unsupported_modifier():
    with pytest.raises(ValueError):
        php_regex("/abc/U")


def test_cache_round_trip(store, tmp_path):
    cache = tmp_path / "defs.json"
    store.dump_cache(cache)
    again = DefinitionStore.load(cache)
    assert list(again.os) == list(store.os)
    assert again.detect("kernel JUNOS", ".1.3.6.1.4.1.2636.1") == "junos"
