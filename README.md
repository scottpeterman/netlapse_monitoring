# pynms

Single-server network monitoring in Python: LibreNMS OS definitions for device
knowledge, SQLite for storage. `pynms` is a working name.

## Status

| Stage | State |
|---|---|
| OS definitions: load, validate, detect | done (`pynms.defs`) |
| Storage: state.db and metrics.db schemas, rollups | done (`pynms.db`) |
| SNMP transport | not started |
| Discovery (fills devices, ports, sensors) | not started |
| Poller | not started |
| Alerting | not started |
| API / UI | not started |

## Install

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q
```

## Use

```bash
pynms init --data-dir data
pynms defs stats
pynms defs validate
pynms defs show junos
pynms defs symbols arista_eos
pynms defs detect --sysobjectid .1.3.6.1.4.1.30065.1.3011.7280.48.6 --sysdescr "Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6"
pynms maint --data-dir data
```

```python
from pynms.defs import DefinitionStore

store = DefinitionStore.load()                      # bundled definitions
os_name = store.detect(sys_descr, sys_object_id, probe=snmp)
disc = store.discovery(os_name)
disc.tables()                                       # tables discovery walks
disc.symbols()                                      # MIB::objects to resolve to numeric OIDs
for item in disc.sensors:
    print(item.sensor_class, item["oid"], item["num_oid"])
```

`probe` is any object with `get(oid, mib_dir, options)` and
`walk(oid, mib_dir, options)`. 79 OS definitions, Linux included, only match
when a probe is supplied.

## Layout

```
pynms/
  defs.py                 definition loader, OS detection, templates
  db.py                   SQLite connect / init / rollup maintenance
  cli.py                  the pynms command
  definitions/            vendored LibreNMS definitions (see UPSTREAM.md there)
  schema/
    state_schema.sql      55 tables ported from LibreNMS (inventory, health, routing, alerting)
    metrics_schema.sql    time series: series, sample_raw, rollup_1h, rollup_1d
    metrics_maint.sql     rollup and prune statements
tools/
  mysql2sqlite.py         regenerates state_schema.sql from a LibreNMS checkout
tests/
```

## Storage

- `state.db` holds current state. Column names match LibreNMS. Timestamps are
  ISO-8601 UTC text. The writer sets `sensors.lastupdate`,
  `devices_attribs.updated` and `state_translations.state_lastupdated` itself.
- `metrics.db` holds history, replacing LibreNMS's RRD files. Counters are
  stored as per-second rates. Raw samples roll up to 1h and 1d; `pynms maint`
  runs the rollup and prunes raw (default 7 days) and 1h (default 90 days).
- One writer process per database. Open connections with `pynms.db.connect()`
  so foreign keys and the busy timeout are set.

To port a different table set:

```bash
python3 tools/mysql2sqlite.py librenms/database/schema/mysql-schema.sql --list
python3 tools/mysql2sqlite.py librenms/database/schema/mysql-schema.sql -o pynms/schema/state_schema.sql --source-ref "$(git -C librenms rev-parse --short HEAD)"
```

## License

GPL-3.0-or-later. The OS definitions are vendored from LibreNMS, and the
detection logic and state schema are ports of LibreNMS code.
