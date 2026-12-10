import json
import sqlite3

import pytest

from lapsemon.symbols import SymbolIndex, split_ref

# Same layout lnmsc --index writes.
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE modules(id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL, UNIQUE(name, source));
CREATE TABLE group_modules(grp TEXT NOT NULL, module TEXT NOT NULL, module_id INTEGER NOT NULL,
                           role TEXT NOT NULL, PRIMARY KEY(grp, module));
CREATE TABLE symbols(module_id INTEGER NOT NULL, name TEXT NOT NULL, oid TEXT NOT NULL, kind TEXT NOT NULL,
                     syntax TEXT, base_type TEXT, access TEXT, units TEXT, enums TEXT, row_index TEXT,
                     PRIMARY KEY(module_id, name));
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
            (7, "SHADOW-MIB", "juniper/SHADOW-MIB")]
    con.executemany("INSERT INTO modules VALUES(?,?,?)", mods)
    con.executemany("INSERT INTO group_modules VALUES(?,?,?,?)", [
        ("pysnmp", "SNMPv2-MIB", 1, "builtin"), ("standard", "IF-MIB", 2, "own"),
        ("standard", "SHADOW-MIB", 6, "own"),
        ("juniper", "JUNIPER-MIB", 3, "own"), ("juniper", "IF-MIB", 2, "dep"),
        ("juniper", "SHADOW-MIB", 7, "own"),
        ("zscaler", "ZS-MIB", 4, "own"), ("cambium", "CAMBIUM-MIB", 5, "own")])
    con.executemany("INSERT INTO symbols VALUES(?,?,?,?,?,?,?,?,?,?)", [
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
    con.execute("INSERT INTO meta VALUES('lnmsc', 'test')")
    con.commit()
    con.close()
    return SymbolIndex(path)


def test_split_ref():
    assert split_ref("IF-MIB::ifDescr.3") == ("IF-MIB", "ifDescr", ".3")
    with pytest.raises(ValueError):
        split_ref("1.3.6.1")


def test_search_path_follows_librenms_order(idx):
    # root, pysnmp builtins, os group, os name, os mib_dir; missing dirs dropped
    assert idx.groups_for("junos", os_group="juniper", mib_dir="juniper") == \
        ["standard", "pysnmp", "juniper"]
    assert idx.groups_for("pmp", mib_dir="cambium/600") == ["standard", "pysnmp", "cambium"]
    assert idx.groups_for("generic") == ["standard", "pysnmp"]
    assert idx.groups_for("x", extra=["zscaler"]) == ["standard", "pysnmp", "zscaler"]


def test_resolve_and_numeric(idx):
    g = idx.groups_for("junos", mib_dir="juniper")
    sym = idx.resolve("JUNIPER-MIB::jnxOperatingState", g)
    assert sym.oid == "1.3.6.1.4.1.2636.3.1.13.1.6"
    assert sym.enums == {"running": 2, "down": 6}
    assert idx.numeric("IF-MIB::ifDescr.3", g) == "1.3.6.1.2.1.2.2.1.2.3"
    assert idx.numeric("SNMPv2-MIB::sysDescr.0", g) == "1.3.6.1.2.1.1.1.0"


def test_alias_from_lnmsc_rename(idx):
    g = idx.groups_for("zs", mib_dir="zscaler")
    sym = idx.resolve("ZS-MIB::smsm_cur_conn", g)
    assert sym.name == "smsm-cur-conn" and sym.alias_of == "smsm_cur_conn"
    assert idx.explain("ZS-MIB::smsm_cur_conn", g).status == "alias"


def test_first_copy_wins_like_net_snmp(idx):
    # The root copy shadows the vendor copy, so the vendor-only symbol is not found.
    g = idx.groups_for("junos", mib_dir="juniper")
    assert idx.resolve("SHADOW-MIB::onlyInVendorCopy", g) is None
    assert idx.explain("SHADOW-MIB::onlyInVendorCopy", g).status == "no_symbol"


def test_explain_outside_path_and_missing(idx):
    g = idx.groups_for("generic")
    exp = idx.explain("JUNIPER-MIB::jnxOperatingState", g)
    assert exp.status == "outside_path" and exp.found_in == ("juniper",)
    assert exp.symbol is not None
    assert idx.explain("NOPE-MIB::x", g).status == "no_module"
    assert idx.explain("garbage", g).status == "bad_ref"
