import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

from lapsemon import db

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("mysql2sqlite", ROOT / "tools" / "mysql2sqlite.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


def _generate(tmp_path):
    out = tmp_path / "state_schema.sql"
    argv, sys.argv = sys.argv, ["mysql2sqlite.py", "-o", str(out)]
    try:
        assert gen.main() == 0
    finally:
        sys.argv = argv
    return out.read_text(encoding="utf-8")


def test_committed_schema_matches_generator(tmp_path):
    committed = (ROOT / "lapsemon" / "schema" / "state_schema.sql").read_text(encoding="utf-8")
    assert _generate(tmp_path) == committed, "run: python3 tools/mysql2sqlite.py -o lapsemon/schema/state_schema.sql"


def test_header_records_pin_and_local_changes(tmp_path):
    text = _generate(tmp_path)
    assert f"db_schema.yaml @ {gen.pinned_commit()}" in text
    assert "device_polling_methods: secret_id -> credential_name" in text


@pytest.fixture()
def state(tmp_path):
    db.init_state(tmp_path / db.STATE_DB)
    return db.connect(tmp_path / db.STATE_DB)


def _cols(conn, table):
    return {r[1] for r in conn.execute(f'PRAGMA table_xinfo("{table}")')}


def test_current_upstream_columns(state):
    devices = _cols(state, "devices")
    assert {"community", "authpass", "snmpver", "last_ping", "port"}.isdisjoint(devices)
    assert {"snmpEngineID", "display_template", "mtu_status"} <= devices
    assert "sensor_source" in _cols(state, "sensors")
    assert "vlan" in _cols(state, "ports_fdb") and "vlan_id" not in _cols(state, "ports_fdb")
    assert "secrets" not in db.table_names(state)


def test_device_stats_and_polling_methods(state):
    with db.write(state):
        state.execute("INSERT INTO devices (hostname, status_reason) VALUES ('edge1', '')")
        state.execute("INSERT INTO device_stats (device_id, ping_rtt_last, ping_rtt_prev, ping_rtt_avg) VALUES (1, 5.0, 4.0, 3.0)")
        state.execute("INSERT INTO device_polling_methods (device_id, method_type, credential_name) VALUES (1, 'snmp', 'lab-v3')")
    row = state.execute("SELECT ping_rtt_diff_avg_last, ping_rtt_diff_prev_last FROM device_stats").fetchone()
    assert tuple(row) == (2.0, 1.0)
    with pytest.raises(sqlite3.IntegrityError):
        state.execute("INSERT INTO device_polling_methods (device_id, method_type) VALUES (1, 'snmp')")
    state.execute("DELETE FROM devices")
    assert state.execute("SELECT COUNT(*) FROM device_polling_methods").fetchone()[0] == 0
    assert state.execute("SELECT COUNT(*) FROM device_stats").fetchone()[0] == 0
