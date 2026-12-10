from lapsemon import netsnmp
from lapsemon.netsnmp import Options, parse_value, render_value
from lapsemon.recorded import RecordedProbe, parse_snmprec
from lapsemon.snmp import COUNTER32, GAUGE32, INTEGER, OBJECT_IDENTIFIER, OCTET_STRING, TIMETICKS, Varbind

SNMPREC = """1.3.6.1.4.1.99.5.1.1.1|4|CPU "core" temp
1.3.6.1.4.1.99.5.1.1.2|4x|496e6c65740043
1.3.6.1.4.1.99.5.1.2.1|2|415
1.3.6.1.4.1.99.5.1.2.2|2|-12
1.3.6.1.4.1.99.5.1.3.1|2|1
1.3.6.1.4.1.99.5.1.3.2|2|7
1.3.6.1.4.1.99.5.1.4.1|4x|001c73aabbcc
1.3.6.1.4.1.99.5.1.5.1|2|4512
1.3.6.1.4.1.99.5.1.6.1|67|8640123
1.3.6.1.4.1.99.5.1.6.2|4|not ticks
"""

DEFAULT = ["-OteQUsab", "-Pu", "-Ih"]       # YamlDiscoveryDefinition::walkOid for a plain name


def probe(idx):
    return RecordedProbe(parse_snmprec(SNMPREC), symbols=idx, name="t")


def vb(t, v, oid="1.3.6.1.4.1.99.9.0"):
    return Varbind(oid, t, v)


def test_options():
    o = Options.parse(["-OteQUsab", "-Pu", "-Ih"])
    assert (o.quick, o.numeric_enums, o.numeric_timeticks, o.units, o.numeric_index) == (True, True, True, False, True)
    assert (o.string_format, o.oid_format, o.hints) == ("ascii", "suffix", False)
    assert Options.parse("-OQUSb").oid_format == "module"
    assert Options.parse(["-OteQUax"]).string_format == "hex"


def test_strings():
    q = Options.parse(["-OQ"])
    assert render_value(vb(OCTET_STRING, b'say "hi" \\ there'), Options.parse(["-OQa"])) == b'"say \\"hi\\" \\\\ there"'
    assert render_value(vb(OCTET_STRING, b"ab\x01c"), Options.parse(["-OQa"])) == b'"ab.c"'
    assert render_value(vb(OCTET_STRING, b"ab\x01c"), q) == b'"61 62 01 63 "'           # guessed hex
    assert render_value(vb(OCTET_STRING, bytes(range(17))), q).count(b"\n") == 1          # 16 per line
    assert render_value(vb(OCTET_STRING, b""), q) == b'""'
    assert render_value(vb(OCTET_STRING, b"plain"), Options.parse(["-OQx"])) == b'"70 6C 61 69 6E "'
    assert render_value(vb(OCTET_STRING, b"caf\xc3\xa9"), Options.parse(["-OQa"])) == b'"caf.."'   # C locale


def test_parse_value():
    assert parse_value(b'"say \\"hi\\" \\\\ there"') == b'say "hi" \\ there'
    assert parse_value(b'"61 62 01 63 "') == b"61 62 01 63"
    assert parse_value(b'""') == b""
    assert parse_value(b"  42 ") == b"42"
    assert netsnmp.stripslashes(b"a\\0b\\") == b"a\x00b"


def test_numbers_enums_units(idx):
    p = probe(idx)
    sym, _ = idx.lookup("1.3.6.1.4.1.99.5.1.3.1", ["standard"])
    assert render_value(vb(INTEGER, 1, sym.oid + ".1"), Options.parse(["-OQ"]), sym) == b"ok"
    assert render_value(vb(INTEGER, 1, sym.oid + ".1"), Options.parse(["-OQe"]), sym) == b"1"
    assert render_value(vb(INTEGER, 7, sym.oid + ".2"), Options.parse(["-OQ"]), sym) == b"7"        # no label
    assert render_value(vb(INTEGER, 1, sym.oid + ".1"), Options.parse([]), sym) == b"INTEGER: ok(1)"
    val, _ = idx.lookup("1.3.6.1.4.1.99.5.1.2.1", ["standard"])
    assert render_value(vb(INTEGER, 415, val.oid + ".1"), Options.parse(["-OQ"]), val) == b"415 deci-C"
    assert render_value(vb(INTEGER, 415, val.oid + ".1"), Options.parse(["-OQU"]), val) == b"415"
    # wire type differs from the MIB: printed by wire type, no units ("Wrong Type")
    assert render_value(vb(GAUGE32, 415, val.oid + ".1"), Options.parse(["-OQ"]), val) == b"415"
    assert render_value(vb(COUNTER32, 2 ** 32 + 5), Options.parse(["-OQ"])) == b"5"
    assert p.get("TEST-MIB::tempValue.2") == "-12"


def test_display_hints(idx):
    centi, _ = idx.lookup("1.3.6.1.4.1.99.5.1.5.1", ["standard"])
    assert render_value(vb(INTEGER, 4512, centi.oid + ".1"), Options.parse(["-OQ"]), centi) == b"45.12"
    assert render_value(vb(INTEGER, 4512, centi.oid + ".1"), Options.parse(["-OQ", "-Ih"]), centi) == b"4512"
    assert render_value(vb(INTEGER, -5, centi.oid + ".1"), Options.parse(["-OQ"]), centi) == b"-.05"
    mac, _ = idx.lookup("1.3.6.1.4.1.99.5.1.4.1", ["standard"])
    assert render_value(vb(OCTET_STRING, bytes.fromhex("001c73aabbcc"), mac.oid + ".1"),
                        Options.parse(["-OQ"]), mac) == b"0:1c:73:aa:bb:cc"
    assert netsnmp._hinted_octets(bytes([192, 0, 2, 1]), "1d.") == b"192.0.2.1"
    assert netsnmp._hinted_octets(bytes([7, 0xEA, 12, 10, 8, 30, 0, 0]), "2d-1d-1d,1d:1d:1d.1d") == b"2026-12-10,8:30:0.0"


def test_timeticks_and_oids():
    assert render_value(vb(TIMETICKS, 8640123), Options.parse(["-OQt"])) == b"8640123"
    assert render_value(vb(TIMETICKS, 8640123), Options.parse(["-OQ"])) == b"1:0:00:01.23"
    assert render_value(vb(TIMETICKS, 8640123), Options.parse([])) == b"Timeticks: (8640123) 1 day, 0:00:01.23"
    names = {"1.3.6.1.4.1.99.5.1.2": "TEST-MIB::tempValue"}.get
    assert render_value(vb(OBJECT_IDENTIFIER, "1.3.6.1.4.1.99.5.1.2"), Options.parse(["-OQ"]), None, names) == b"TEST-MIB::tempValue"
    assert render_value(vb(OBJECT_IDENTIFIER, "1.3.6.1.4.1.99.5.1.2"), Options.parse(["-OQs"]), None, names) == b"tempValue"
    assert render_value(vb(OBJECT_IDENTIFIER, "1.3.6.1.4.1.99.5.1.2"), Options.parse(["-OQn"]), None, names) == b".1.3.6.1.4.1.99.5.1.2"


def test_walk_by_index(idx):
    p = probe(idx)
    rows = netsnmp.walk_by_index(p, "TEST-MIB::tempTable", Options.parse(DEFAULT), ["standard"])
    assert rows["1"]["tempDescr"] == 'CPU "core" temp'
    assert rows["2"]["tempDescr"] == "Inlet.C"                  # -Oa: NUL shown as '.'
    assert rows["1"]["tempValue"] == "415"                      # -OU: no units
    assert rows["1"]["tempState"] == "1"                        # -Oe
    assert rows["1"]["tempUp"] == "8640123"                     # -Ot
    assert rows["2"]["tempUp"] == "not ticks"                   # wire type wins
    assert rows["1"]["tempMac"] == "..s..."                     # -Ih -Oa: no hint, unprintables as '.'
    named = netsnmp.walk(p, "TEST-MIB::tempValue", Options.parse(["-OteQUSab", "-Ih"]), ["standard"])
    assert named == {"TEST-MIB::tempValue.1": "415", "TEST-MIB::tempValue.2": "-12"}
    labels = netsnmp.walk(p, "TEST-MIB::tempState", Options.parse(["-OQUs"]), ["standard"])
    assert labels == {"tempState.1": "ok", "tempState.2": "7"}


def test_encoding_inferred_only_for_invalid_utf8(idx):
    rec = "1.3.6.1.4.1.99.5.1.1.1|4x|" + "4e6f726d616c".lower() + "\n1.3.6.1.4.1.99.5.1.1.2|4x|466f726365da4f53\n"
    p = RecordedProbe(parse_snmprec(rec), symbols=idx)
    rows = netsnmp.walk_by_index(p, "TEST-MIB::tempDescr", Options.parse(["-OQUsb", "-Ih"]), ["standard"])
    assert rows["1"]["tempDescr"] == "Normal"
    assert rows["2"]["tempDescr"] == "46 6F 72 63 65 DA 4F 53"   # guessed hex, then parsed as text
