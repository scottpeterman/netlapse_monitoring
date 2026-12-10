from lapsemon.defs import DefinitionStore
from lapsemon.recorded import RecordedProbe, parse_snmprec
from lapsemon.symbols import encode_index

SNMPREC = """1.3.6.1.2.1.1.1.0|4|Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6
1.3.6.1.2.1.1.2.0|6|1.3.6.1.4.1.30065.1.3011.7280.48.6
1.3.6.1.2.1.2.2.1.2.10|4|Ethernet10
1.3.6.1.2.1.2.2.1.2.2|4|Ethernet2
1.3.6.1.2.1.2.2.1.6.2|4x|001c73aabbcc
1.3.6.1.4.1.99.1.0|4x|48656c6c6f
1.3.6.1.4.1.99.2.0|2|42
"""


def probe():
    return RecordedProbe(parse_snmprec(SNMPREC), name="t")


def test_parse_types():
    recs = parse_snmprec(SNMPREC)
    assert recs["1.3.6.1.2.1.1.2.0"] == ("6", "1.3.6.1.4.1.30065.1.3011.7280.48.6")
    assert recs["1.3.6.1.2.1.2.2.1.6.2"][1] == "00:1c:73:aa:bb:cc"     # MAC oids readable
    assert recs["1.3.6.1.4.1.99.1.0"][1] == "Hello"                    # other 4x decoded


def test_get_walk_numeric():
    p = probe()
    assert p.get(".1.3.6.1.4.1.99.2.0") == "42"
    assert p.get("1.3.6.1.4.1.99.9.0") is None
    # walk returns values in OID order, not file order (.2 before .10)
    assert p.walk("1.3.6.1.2.1.2.2.1.2") == ["Ethernet2", "Ethernet10"]
    assert p.get("1.3.6.1.2.1.1.2.0", options="-On") == ".1.3.6.1.4.1.30065.1.3011.7280.48.6"


def test_unresolved_names_without_index():
    p = probe()
    assert p.get("SNMPv2-MIB::sysDescr.0") is None
    assert p.unresolved == ["SNMPv2-MIB::sysDescr.0"]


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
