# lapsemon

Single-server network monitoring in Python: LibreNMS OS definitions for device
knowledge, SQLite for storage.

Architecture, decisions and roadmap: [docs/DESIGN.md](docs/DESIGN.md).

## Status

| Stage | State |
|---|---|
| OS definitions: load, validate, detect | done (`lapsemon.defs`) |
| Storage: state.db and metrics.db schemas, rollups | done (`lapsemon.db`) |
| MIB symbol resolution (`MIB::name` -> OID, type, enums) | done (`lapsemon.symbols`) |
| Recorded-device probe and golden detection harness | done (`lapsemon.recorded`, `tools/golden_detect.py`) |
| SNMP transport: pysnmp, v1/v2c/v3, GETBULK walks, contexts | done (`lapsemon.transport`) |
| Value rules: LibreNMS's stored values from typed results, no net-snmp | done (`lapsemon.netsnmp`) |
| Discovery: os core fields; sensors from YAML, ENTITY-SENSOR-MIB and the Cisco sources (printed, not yet stored) | in progress (`lapsemon.discover`, `lapsemon.sensors`, `lapsemon.entity_sensor`, `lapsemon.cisco`) |
| Discovery: ports, addresses, processors, mempools, storage | not started |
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
lapsemon init --data-dir data
lapsemon defs stats
lapsemon defs validate
lapsemon defs show junos
lapsemon defs symbols arista_eos
lapsemon defs detect --sysobjectid .1.3.6.1.4.1.30065.1.3011.7280.48.6 --sysdescr "Arista Networks EOS version 4.28.3M running on an Arista Networks DCS-7280SR-48C6"
lapsemon maint --data-dir data
```

### Discover a live device

`lapsemon discover` runs detection and the implemented discovery modules against
one device over SNMP and prints what it finds. It writes nothing yet. It needs a
`symbols.db` (see MIB symbols below): `--symbols`, `$LAPSEMON_SYMBOLS`, or
`compiled_mibs/symbols.db`. Secrets are never taken on the command line: they
come from `LAPSEMON_COMMUNITY`, `LAPSEMON_AUTH_KEY` and `LAPSEMON_PRIV_KEY`, or
a prompt.

```bash
lapsemon discover 192.0.2.10
lapsemon discover 192.0.2.10 --v3-user monitor --auth-protocol sha256 --priv-protocol aes
lapsemon discover 192.0.2.10 --json sw1.json --timeout 3 --max-repetitions 20
```

Against LibreNMS's `drac_c6525` recording served by snmpsim:

```
127.0.0.1: os=drac type=management sysName=<private>
  sensors: 84 (yaml 84)
    fanspeed     FAN1A                                            9116  [86 .. 21500]
    state        PS1 Status                                       3 ok
    ...
  146 SNMP requests, 1114 varbinds, 1.8s
```

Sensors come from the YAML definitions, ENTITY-SENSOR-MIB (entity-sensor, with
Arista's overrides) and, on the Cisco family (ios, iosxe, iosxr, nxos and the
rest of LibreNMS's Shared\Cisco OSes), CISCO-ENTITY-SENSOR-MIB with port and
transceiver linking, CISCO-ENVMON-MIB temperatures and the cisco-state tables
(envmon, FRU power, VSS, StackWise, REP, 3G). LibreNMS's other PHP sources
(legacy includes, ups-mib, other per-OS classes, and entity-sensor on ASA,
Viptela, Fortiswitch, XOS, Rittal and Arris) are not ported, so those devices
show fewer sensors than LibreNMS would. Interfaces are matched the way LibreNMS
matches its stored ports (one IF-MIB ifName/ifDescr walk, only when a sensor
needs it). `--json` writes the rows in LibreNMS's dump format.

```python
from lapsemon.defs import DefinitionStore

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

## MIB symbols

`MIB::name` references resolve through a `symbols.db` built by lnmsc from
[librenms-mibs-python](https://github.com/scottpeterman/librenms-mibs-python),
vendored in `tools/lnmsc/` (see `UPSTREAM.md` there). It holds every compiled
object's OID, kind, syntax, base type, enum values, units, row index and display
hint, so nothing here loads pysnmp MIBs at runtime. Build it from the LibreNMS
`mibs/` tree (fetch below); the compiled modules are build output and are not
committed:

```bash
pip install -e ".[mibs]"
python3 tools/lnmsc/lnmsc.py librenms/mibs --all -o compiled_mibs --index
```

```python
from lapsemon.defs import DefinitionStore
from lapsemon.symbols import SymbolIndex

store = DefinitionStore.load()
idx = SymbolIndex("compiled_mibs/symbols.db")
groups = idx.groups_for_os(store.get("junos"))     # LibreNMS Mib::directories() order
idx.numeric("JUNIPER-MIB::jnxOperatingTemp", groups)   # '1.3.6.1.4.1.2636.3.1.13.1.7'
idx.resolve("IF-MIB::ifOperStatus", groups).enums      # {'up': 1, 'down': 2, ...}
idx.explain("FOO-MIB::bar", groups)                    # why it does not resolve
```

The search path follows LibreNMS: the MIB root, then the OS group, the OS name
and the OS `mib_dir`, then any `mib_dir` a rule names; the first copy of a
module wins, as with net-snmp `-M`. Names that lnmsc fixups renamed (for
example `_` to `-`) resolve under their original spelling through aliases.

Coverage of the vendored definitions against an index:

```bash
python3 tools/mib_coverage.py ../compiled_mibs/symbols.db -o mib_coverage.md
```

It lists every unresolved reference by module, with the reason: the module
failed to compile (traced through lnmsc's `compilation_report.json`), it is
not on the OS's MIB path, it does not define the symbol, or it is not in the
LibreNMS tree at all.

## Testing against recorded devices

LibreNMS tests itself against real SNMP recordings: 2,154 `tests/snmpsim/*.snmprec`
files, and 1,564 `tests/data/*.json` files with what discovery and polling should
store for each. `lapsemon.recorded.RecordedProbe` (a port of LibreNMS's snmprec mock
backend) answers from a recording with no agent and no sockets, so the same data
drives lapsemon's tests.

The probe has two faces (`lapsemon.snmp`). `get_items` / `walk_items` return typed
`Varbind(oid, type, value)` results, raw bytes for OCTET STRING, and take an SNMP
context; `get` / `walk` return the strings detection rules compare against.

```python
probe = RecordedProbe.from_file("librenms/tests/snmpsim/ios_c3560.snmprec", symbols=idx)
probe.walk_items("BRIDGE-MIB::dot1dTpFdbPort", context="10")   # reads ios_c3560@10.snmprec
probe.get("SNMPv2-MIB::sysObjectID.0", options="-On")
```

Fetch the recordings and expected data at the commit the definitions are vendored
from (`lapsemon/definitions/UPSTREAM.md`), about 510 MB plus 425 MB for `mibs/`:

```bash
git init librenms
git -C librenms remote add origin https://github.com/librenms/librenms.git
git -C librenms sparse-checkout set --no-cone /tests/snmpsim/ /tests/data/ /mibs/
git -C librenms fetch --depth 1 --filter=blob:none origin 4abd981b23314166e9b53e15e6f43dce66338e0d
git -C librenms checkout FETCH_HEAD
python3 tools/lnmsc/lnmsc.py librenms/mibs --all -o compiled_mibs --index
python3 tools/golden_detect.py librenms --symbols compiled_mibs/symbols.db -o golden_detect.md
python3 tools/golden_discover.py librenms --symbols compiled_mibs/symbols.db -o golden_discover.md
```

`golden_detect.py` mirrors LibreNMS's `OSDiscoveryTest`: every recording without an
SNMP context (`@` in the name) is assigned to the OS its file name starts with,
detected, and compared. It reports every miss, grouped by expected and detected OS,
with any MIB names the probe could not resolve.

`golden_discover.py` follows LibreNMS's `OSModulesTest`: for every `tests/data`
fixture it runs `lapsemon.discover` against the matching recording and compares
each module's `discovery` tables (os, sensors, processors, mempools, storage).
Modules lapsemon does not implement yet count every expected row as missing. The
report gives, per module, fixtures and rows matching exactly, rows found by key,
field accuracy, which columns miss most, and which OSes have the most rows missing.

## Layout

```
lapsemon/
  defs.py                 definition loader, OS detection, templates
  db.py                   SQLite connect / init / rollup maintenance
  cli.py                  the lapsemon command
  symbols.py              MIB::name -> OID resolution from an lnmsc symbols.db
  snmp.py                 probe protocol: typed Varbinds, transport interface, string formatting
  recorded.py             SNMP transport that answers from .snmprec recordings
  transport.py            SNMP transport for live agents (pysnmp: v1/v2c/v3, GETBULK, contexts)
  netsnmp.py              value rules: the strings LibreNMS stores, ported from net-snmp's printers
  yamldisc.py             YAML discovery machinery: templates, lookups, skip_values, walkAll
  sensors.py              sensor discovery: YAML source, source order, limits, states
  entity_sensor.py        ENTITY-SENSOR-MIB sensors (entity-sensor source, Arista overrides)
  cisco.py                Cisco family sensors (CISCO-ENTITY-SENSOR-MIB, IOS-XR dBm, cisco-count/temperature/state)
  ports.py                the ports and transceivers other modules match against
  discover.py             per-device discovery by module (os, sensors)
  definitions/            vendored LibreNMS definitions (see UPSTREAM.md there)
  schema/
    state_schema.sql      77 tables ported from LibreNMS (inventory, health, routing, alerting)
    metrics_schema.sql    time series: series, sample_raw, rollup_1h, rollup_1d
    metrics_maint.sql     rollup and prune statements
tools/
  mysql2sqlite.py         regenerates state_schema.sql from the vendored db_schema.yaml
  mib_coverage.py         how many MIB::name references in the definitions resolve
  golden_detect.py        OS detection against LibreNMS's recordings
  golden_discover.py      discovery against LibreNMS's recordings and tests/data, per module
  lnmsc/                  vendored MIB compiler; builds compiled_mibs/symbols.db (UPSTREAM.md)
tests/
```

## Storage

- `state.db` holds current state. Column names match LibreNMS. Timestamps are
  ISO-8601 UTC text. The writer sets `sensors.lastupdate`,
  `devices_attribs.updated`, `state_translations.state_lastupdated` and
  `customoids.lastupdate` itself. No credentials are stored here;
  `device_polling_methods.credential_name` names a Secure Cartography 2 vault
  entry.
- `metrics.db` holds history, replacing LibreNMS's RRD files. Counters are
  stored as per-second rates. Raw samples roll up to 1h and 1d; `lapsemon maint`
  runs the rollup and prunes raw (default 7 days) and 1h (default 90 days).
- One writer process per database. Open connections with `lapsemon.db.connect()`
  so foreign keys and the busy timeout are set. Connections are in autocommit
  mode; group writes in `with lapsemon.db.write(conn):`, which starts with
  `BEGIN IMMEDIATE` and commits or rolls back as a unit.

The schema is generated from `lapsemon/definitions/schema/db_schema.yaml`,
LibreNMS's validator schema, vendored at the same commit as the definitions.
The table set is `DEFAULT_TABLES` in the tool; lapsemon's changes to upstream
tables (`LOCAL_CHANGES`) are listed in the generated file's header.
`tests/test_schema_gen.py` fails if the committed file and the generator
disagree.

```bash
python3 tools/mysql2sqlite.py --list
python3 tools/mysql2sqlite.py -o lapsemon/schema/state_schema.sql
```

A `mysqldump --no-data` of a migrated LibreNMS database also works as the
source, as a cross-check:

```bash
python3 tools/mysql2sqlite.py librenms-dump.sql -o /tmp/from_dump.sql
```

## License

GPL-3.0-or-later. The OS definitions are vendored from LibreNMS, and the
detection logic and state schema are ports of LibreNMS code.
