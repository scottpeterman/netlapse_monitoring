import sqlite3

import pytest

from lapsemon import db


@pytest.fixture()
def data_dir(tmp_path):
    db.init_all(tmp_path)
    return tmp_path


def test_init_creates_both_databases(data_dir):
    state = db.connect(data_dir / db.STATE_DB)
    metrics = db.connect(data_dir / db.METRICS_DB)
    names = db.table_names(state)
    assert {"devices", "ports", "sensors", "bgpPeers", "alerts", "eventlog"} <= set(names)
    assert len(names) == 55
    assert set(db.table_names(metrics)) == {"series", "sample_raw", "rollup_1h", "rollup_1d", "rollup_state"}
    assert state.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_init_is_repeatable(data_dir):
    db.init_all(data_dir)
    assert len(db.table_names(db.connect(data_dir / db.STATE_DB))) == 55


def test_state_constraints(data_dir):
    conn = db.connect(data_dir / db.STATE_DB)
    conn.execute("INSERT INTO devices (hostname, status_reason) VALUES ('edge1', '')")
    device_id = conn.execute("SELECT device_id FROM devices").fetchone()[0]
    conn.execute(
        "INSERT INTO sensors (sensor_class, device_id, sensor_oid, sensor_type) VALUES ('temperature', ?, '.1.3.6.1.4.1.2636.3.1.13.1.7.9.1.0.0', 'junos')",
        (device_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sensors (sensor_class, device_id, sensor_oid, sensor_type) VALUES ('t', 999, '.1', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sensors (sensor_class, device_id, sensor_oid, sensor_type, rrd_type) VALUES ('t', ?, '.1', 'x', 'BOGUS')",
            (device_id,),
        )
    conn.execute("DELETE FROM devices")
    assert conn.execute("SELECT COUNT(*) FROM sensors").fetchone()[0] == 0


def test_rollup_and_prune(data_dir):
    conn = db.connect(data_dir / db.METRICS_DB)
    now = 1797121234                      # 20 min 34 s past a UTC midnight
    start = now - 3 * db.DAY
    conn.execute("INSERT INTO series (device_id, entity_type, entity_id, metric, kind) VALUES (1, 'port', 1, 'ifHCInOctets', 'counter')")
    conn.executemany("INSERT INTO sample_raw VALUES (1, ?, ?)", [(ts, 100.0) for ts in range(start, now, 300)])
    conn.commit()

    db.run_maintenance(conn, now=now, raw_keep=db.DAY, hour_keep=2 * db.DAY)

    hour_floor = now - now % 3600
    assert conn.execute("SELECT MIN(ts) FROM sample_raw").fetchone()[0] >= now - db.DAY
    assert conn.execute("SELECT MAX(ts) FROM rollup_1h").fetchone()[0] == hour_floor - 3600
    assert conn.execute("SELECT COUNT(*) FROM rollup_1d").fetchone()[0] == 3
    row = conn.execute("SELECT vmin, vavg, vmax FROM rollup_1d ORDER BY ts DESC LIMIT 1").fetchone()
    assert tuple(row) == (100.0, 100.0, 100.0)
    assert {r["tier"]: r["done_to"] for r in conn.execute("SELECT * FROM rollup_state")} == {"1h": hour_floor, "1d": now - now % 86400}

    # a second run with nothing new changes nothing
    before = conn.execute("SELECT COUNT(*) FROM rollup_1h").fetchone()[0]
    db.run_maintenance(conn, now=now, raw_keep=db.DAY, hour_keep=2 * db.DAY)
    assert conn.execute("SELECT COUNT(*) FROM rollup_1h").fetchone()[0] == before
