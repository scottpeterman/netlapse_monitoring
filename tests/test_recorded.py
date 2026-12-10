from lapsemon.defs import DefinitionStore
from lapsemon.recorded import RecordedProbe, RecordedTransport, parse_snmprec
from lapsemon.snmp import (COUNTER64, IP_ADDRESS, NO_SUCH_INSTANCE, NO_SUCH_OBJECT,
                           OBJECT_IDENTIFIER, OCTET_STRING, Probe, Varbind)
from lapsemon.symbols import encode_index

SNMPREC = """1.3.6.1.2.1.1.1.0|4|Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6
1.3.6.1.2.1.1.2.0|6|1.3.6.1.4.1.30065.1.3011.7280.48.6
1.3.6.1.2.1.2.2.1.2.10|4|Ethernet10
1.3.6.1.2.1.2.2.1.2.2|4|Ethernet2
1.3.6.1.2.1.2.2.1.6.2|4x|001c73aabbcc
1.3.6.1.2.1.2.2.1.6.3|4|PbU`,x
1.3.6.1.4.1.99.1.0|4x|48656c6c6f
1.3.6.1.4.1.99.2.0|2|42
1.3.6.1.4.1.99.3.0|70|18446744073709551615
1.3.6.1.4.1.99.4.0|64x|0a000001
1.3.6.1.4.1.99.5.0|4x|466f726365313020534fda466f72636531
1.3.6.1.4.1.99.6.0|2|not-a-number
"""


def probe():
    return RecordedProbe(parse_snmprec(SNMPREC), name="t")


def test_parse_types():
    recs = parse_snmprec(SNMPREC)
    assert recs["1.3.6.1.2.1.1.2.0"] == Varbind("1.3.6.1.2.1.1.2.0", OBJECT_IDENTIFIER,
                                                "1.3.6.1.4.1.30065.1.3011.7280.48.6")
    assert recs["1.3.6.1.2.1.2.2.1.6.2"].value == bytes.fromhex("001c73aabbcc")   # raw bytes
    assert recs["1.3.6.1.4.1.99.1.0"] == Varbind("1.3.6.1.4.1.99.1.0", OCTET_STRING, b"Hello")
    assert recs["1.3.6.1.4.1.99.2.0"].value == 42
    assert recs["1.3.6.1.4.1.99.3.0"] == Varbind("1.3.6.1.4.1.99.3.0", COUNTER64, 2 ** 64 - 1)
    assert recs["1.3.6.1.4.1.99.4.0"] == Varbind("1.3.6.1.4.1.99.4.0", IP_ADDRESS, "10.0.0.1")
    assert recs["1.3.6.1.4.1.99.6.0"].value == "not-a-number"                      # kept, not fatal


def test_get_walk_numeric():
    p = probe()
    assert p.get(".1.3.6.1.4.1.99.2.0") == "42"
    assert p.get("1.3.6.1.4.1.99.9.0") is None
    # walk returns values in OID order, not file order (.2 before .10)
    assert p.walk("1.3.6.1.2.1.2.2.1.2") == ["Ethernet2", "Ethernet10"]
    assert p.get("1.3.6.1.2.1.1.2.0", options="-On") == ".1.3.6.1.4.1.30065.1.3011.7280.48.6"


def test_formatting():
    p = probe()
    assert p.get("1.3.6.1.2.1.2.2.1.6.2") == "00:1c:73:aa:bb:cc"    # binary at a MAC oid
    assert p.get("1.3.6.1.2.1.2.2.1.6.3") == "PbU`,x"               # printable: passed through
    assert p.get("1.3.6.1.4.1.99.1.0") == "Hello"
    assert p.get("1.3.6.1.4.1.99.5.0") == "Force10 SO\nForce1"      # 0xDA separator, not UTF-8


def test_typed_items():
    p = probe()
    vbs = p.walk_items("1.3.6.1.2.1.2.2.1.2")
    assert [(v.index("1.3.6.1.2.1.2.2.1.2"), v.value) for v in vbs] == [("2", b"Ethernet2"),
                                                                       ("10", b"Ethernet10")]
    got = p.get_items(["1.3.6.1.4.1.99.2.0", "1.3.6.1.4.1.99.9.0", "NOPE-MIB::x.0"])
    assert [v.type for v in got] == ["INTEGER", NO_SUCH_INSTANCE, NO_SUCH_OBJECT]
    assert got[0].value == 42 and not got[1].exists


def test_unresolved_names_without_index():
    p = probe()
    assert p.get("SNMPv2-MIB::sysDescr.0") is None
    assert p.unresolved == ["SNMPv2-MIB::sysDescr.0"]


def test_names_with_index(idx):
    p = Probe(RecordedTransport(parse_snmprec(SNMPREC)), symbols=idx)
    assert p.get("SNMPv2-MIB::sysDescr.0").startswith("Arista Networks EOS")
    assert [v.value for v in p.walk_items("IF-MIB::ifDescr")] == [b"Ethernet2", b"Ethernet10"]
    assert p.unresolved == []


def test_context_recordings(tmp_path):
    (tmp_path / "ios_x.snmprec").write_text("1.3.6.1.2.1.1.5.0|4|sw1\n")
    (tmp_path / "ios_x@10.snmprec").write_text("1.3.6.1.2.1.17.4.3.1.2.0.28.115.170.187.204|2|7\n")
    (tmp_path / "ios_x_vrf1.snmprec").write_text("1.3.6.1.2.1.4.21.1.1.10.0.0.0|64|10.0.0.0\n")
    p = RecordedProbe.from_file(tmp_path / "ios_x.snmprec")
    assert p.get("1.3.6.1.2.1.1.5.0") == "sw1"
    assert p.walk("1.3.6.1.2.1.17.4.3.1.2") == []
    assert p.walk("1.3.6.1.2.1.17.4.3.1.2", context="10") == ["7"]          # stem@context
    assert p.walk("1.3.6.1.2.1.4.21.1.1", context="vrf1") == ["10.0.0.0"]  # stem_context
    assert p.get("1.3.6.1.2.1.1.5.0", context="10") is None                # contexts are separate
    assert p.walk("1.3.6.1.2.1.17.4.3.1.2", context="99") == []            # no recording: empty agent


def test_detection_from_recording():
    p = probe()
    store = DefinitionStore.load()
    assert store.detect(p.sys_descr(), p.sys_object_id(), probe=p) == "arista_eos"


def test_detection_order_matches_php_glob():
    # PHP glob sorts 'datacom-dmos.yaml' before 'datacom.yaml'
    names = list(DefinitionStore.load().os)
    assert names.index("datacom-dmos") < names.index("datacom")


def test_encode_index():
    assert encode_index('."distro"') == ".6.100.105.115.116.114.111"
    assert encode_index(".'ab'") == ".97.98"
    assert encode_index(".1.2") == ".1.2"
