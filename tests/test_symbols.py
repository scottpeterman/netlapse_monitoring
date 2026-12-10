import pytest

from lapsemon.symbols import split_ref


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


def test_display_hints(idx):
    assert idx.has_display_hints
    assert idx.resolve("SNMPv2-MIB::sysDescr", ["pysnmp"]).display_hint == "255a"
    assert idx.resolve("IF-MIB::ifDescr", ["standard"]).display_hint == "255a"
    assert idx.resolve("JUNIPER-MIB::jnxOperatingState", ["juniper"]).display_hint is None


def test_index_without_display_hints(idx, tmp_path):
    # lnmsc before 3.5.0 wrote no display_hint column
    import shutil
    import sqlite3
    from lapsemon.symbols import SymbolIndex
    old = tmp_path / "old.db"
    shutil.copy(idx.path, old)
    con = sqlite3.connect(old)
    con.execute("ALTER TABLE symbols DROP COLUMN display_hint")
    con.commit()
    con.close()
    legacy = SymbolIndex(old)
    assert not legacy.has_display_hints
    assert legacy.resolve("SNMPv2-MIB::sysDescr", ["pysnmp"]).display_hint is None
