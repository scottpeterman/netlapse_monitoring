# lapsemon design and roadmap

Status as of 2026-12-10, against commit `e4a3b9e`. Items marked **Decided** are
settled. Items marked **Proposed** are the current recommendation and are open
to change. Open questions are collected at the end.

## 1. Goal and constraints

Single-server network monitoring in Python. LibreNMS OS definitions supply the
device knowledge; SQLite supplies the storage.

- One host, self-hosted, no external service dependencies (no MySQL, RRD,
  snmptrapd, syslog-ng or rsyslog).
- Pure Python (**Decided**): no net-snmp, as a library or a subprocess, so it
  runs the same on Linux, macOS and Windows.
- LibreNMS column names are kept in `state.db` so upstream queries, alert rules
  and test data stay usable.
- Every database file has exactly one owning process for high-rate writes
  (Section 3.3). No broker.
- Everything is testable without live devices, against LibreNMS recordings.

## 2. Where the project stands

| Stage | State | Module |
|---|---|---|
| OS definitions: load, validate, detect | done | `lapsemon.defs` |
| Storage schemas and rollups | done, state schema from `db_schema.yaml` (Section 6); raw layout to change (Section 7) | `lapsemon.db`, `lapsemon/schema/` |
| MIB symbol resolution | done | `lapsemon.symbols` |
| Recorded-device probe, golden detection | done | `lapsemon.recorded`, `tools/golden_detect.py` |
| Probe protocol: typed results, SNMP context, formatting layer | done (Section 4.3) | `lapsemon.snmp` |
| Golden discovery harness | done (Section 4.1) | `lapsemon.discover`, `tools/golden_discover.py` |
| Value rules: stored strings from typed results | done (Section 4.3) | `lapsemon.netsnmp` |
| YAML discovery engine | sensors done, results not stored yet; os fields, processors, mempools, storage not started | `lapsemon.yamldisc`, `lapsemon.sensors` |
| Hand-ported discovery modules | entity-sensor done (base trait, Arista, the Cisco family); cisco-count, cisco-temperature, cisco-state done; others not started | `lapsemon.entity_sensor`, `lapsemon.cisco` |
| SNMP transport | pysnmp done (v1, v2c, v3, contexts); benchmark not done | `lapsemon.transport` |
| Live discovery command | done: `lapsemon discover HOST` prints, writes nothing | `lapsemon.cli` |
| Device inventory and credentials path | not started | |
| Poller, including availability checks | not started | |
| Events: syslog and SNMP traps | not started, **in scope (Decided)** | |
| Alerting | not started | |
| API / UI | not started | |

Vendored definitions: 829 OS files, 723 with discovery, holding 7,247 sensor,
197 processor, 172 mempool and 23 storage entries.

Measured against LibreNMS recordings at `4abd981` and a `symbols.db` from the
vendored lnmsc 3.5.0 with pysmi 2.0.1 (same results as the earlier 3.4.0 index):

| Check | Result |
|---|---|
| OS detection, `tools/golden_detect.py` | 2,087 of 2,087 recordings (100%). Without a symbol index, about 97% |
| `MIB::name` references in the definitions, `tools/mib_coverage.py` | 12,443 of 13,160 resolve (94.6%) |
| Discovery, `tools/golden_discover.py`: ported sensor sources | 28,357 of 30,040 rows exact (94.4%): yaml 23,907 of 25,590, entity-sensor 3,302 of 3,302, cisco-state 870 of 870, cisco-temperature 272 of 272, cisco-count 6 of 6; all sources 44,559 of 51,803 including state rows (Section 4.1) |

## 3. Architecture

### 3.1 Processes

| Process | Owns (writes) | Does |
|---|---|---|
| poller | `state.db`, `metrics.db` | availability checks, discovery, polling, alert evaluation, acting on re-poll hints, `eventlog` |
| receiver | `events.db` | UDP 514 (syslog), UDP 162 (traps), optional TCP 514 |
| api | nothing (read-only) | HTTP API and UI |

Short administrative writes (`lapsemon device add`, alert acknowledgement, UI
edits) go to `state.db` directly from the CLI or API (Section 3.3).

### 3.2 Databases

| File | Owner | Holds | Retention |
|---|---|---|---|
| `state.db` | poller | current state (tables ported from LibreNMS, Section 6), `eventlog`, alert state, event cursors; no secrets | state: none |
| `metrics.db` | poller | time series: `series`, raw samples (Section 7), `rollup_1h`, `rollup_1d` | raw 7 days, 1h 90 days, 1d kept |
| `events.db` | receiver | `syslog`, `traps`, `repoll_queue` | 30 days |

**Decided:** syslog and traps live in `events.db`, not `state.db`. Alert rules
still join `syslog` to `devices` unchanged: the poller attaches `events.db`
read-only, and SQLite resolves unqualified table names across attached
databases.

### 3.3 Concurrency model

**Decided:** no broker process. SQLite allows one writer at a time per file and
WAL lets readers and the writer proceed without blocking each other, so every
high-rate write stream gets its own file with a single owning process.

- **Ownership.** The poller is the only high-rate writer of `state.db` and
  `metrics.db`; the receiver is the only writer of `events.db`.
- **Cross-file reads use `ATTACH ... ?mode=ro`.** No process writes a file it
  does not own.
- **Signals are append-only tables with consumer cursors.** The receiver only
  inserts into `repoll_queue`. The poller keeps the last processed id in its
  own `state.db` (`event_cursors`) instead of marking rows in `events.db`.
  Either side can crash and resume from the cursor.
- **Worker pools write through their parent.** Poller workers do SNMP and ICMP
  only and return results; the parent writes one transaction per device.
- **Administrative writes may go direct.** Device add, acknowledgements and UI
  edits are rare and short, so a second writer at that rate is harmless with a
  busy timeout. The rule is one owner per high-rate stream.
- **Every write transaction starts with `BEGIN IMMEDIATE`.** Python's default
  deferred `BEGIN` upgrades a read lock to a write lock on the first write,
  and in WAL mode that upgrade can fail with `SQLITE_BUSY` without waiting out
  `busy_timeout`. `lapsemon.db` provides a `write()` context manager that does
  this, and all writes use it.
- **Read transactions stay short.** A long read holds a snapshot that stops
  checkpoints from completing past it, and the WAL file grows without bound.
  The API reads in short transactions; each owner runs
  `PRAGMA wal_checkpoint(TRUNCATE)` in quiet periods and reports WAL size in
  its self-monitoring.
- **Local disk only.** WAL uses shared memory between processes on one host;
  the files must not be on NFS or other network storage. Docker bind mounts
  and volumes on the same host are fine.
- Every connection: WAL, `synchronous=NORMAL`, `busy_timeout=5000`,
  `foreign_keys=ON` (as `lapsemon.db.connect()` does today).

If lapsemon ever needs many concurrent writers or remote pollers, the move is
to a server database, not a broker in front of SQLite.

### 3.4 State and events

**Decided:** up/down and every other fact about the network is state, written
only by the poller and confirmed by polling. Syslog and traps are
observations: they make the poller check sooner, and they are kept for what
polling cannot see.

| Fact | Where | Written by |
|---|---|---|
| Device up/down and reason | `devices.status`, `status_reason` (`icmp`, `snmp`) | availability check |
| Outage history | `device_outages` (`going_down`, `up_again`) | availability check, on each transition |
| Port up/down | `ports.ifOperStatus`, `ifOperStatus_prev` | port polling |
| Sensor and state values | `sensors` | sensor polling |
| Transition history | `eventlog` | poller, on each state change it observes |

- **Event to state.** The receiver stores a trap or syslog line in `events.db`
  and, when a handler matches, appends a `repoll_queue` row. The poller reads
  hints past its cursor, re-polls that port or device within seconds, writes
  the confirmed state and logs the transition in `eventlog`.
- **No event at all.** A lost trap, a device that sends none, or a dead box is
  caught by the availability loop: ICMP every 60 seconds by default, separate
  from the SNMP polling cycle, writing `devices.status` and `device_outages`.
  A failed SNMP poll sets `status_reason` to `snmp`. Worst-case detection of a
  dead device is one availability interval.
- **Flaps.** A port that goes down and up between polls reads `up` at the
  re-poll. The poller then writes "link down reported by trap, up at re-poll"
  to `eventlog`. Flap alerts ("3 or more linkDown traps for a port in 10
  minutes") query `traps` in the attached `events.db`, where the raw count is
  the right source.

### 3.5 External inputs

- **`symbols.db`**, built by lnmsc, vendored from librenms-mibs-python in
  `tools/lnmsc/` (`tools/lnmsc/lnmsc.py <librenms>/mibs --all -o compiled_mibs --index`)
  from LibreNMS's `mibs/` tree at the pinned commit. Only `symbols.db` is used;
  the compiled modules are build output and are not committed. Detection, discovery, the trap path and the
  coverage tools need it. lapsemon records the lnmsc version it was built with
  (`meta` table) and warns when it is older than the version lapsemon expects.
- **One pinned upstream commit** (**Decided**) for the vendored definitions,
  `tests/snmpsim` recordings and `tests/data` expected results, recorded in
  `lapsemon/definitions/UPSTREAM.md`. Expected data from one commit compared
  against definitions from another produces differences that are not bugs.
  Definitions, recordings and expected data are all taken at `4abd981`, so
  nothing was re-vendored for `golden_discover.py`.

## 4. Missing pieces

### 4.1 YAML discovery engine

`defs.py` loads the entries and renders templates, but nothing walks them into
`state.db`. The engine needs: table walks, `skip_values`, `num_oid` rendering,
divisor and multiplier, limits, state translations (`state_indexes`,
`state_translations`, `sensors_to_state_indexes`), and entPhysical linking.

Test harness: `tools/golden_discover.py` runs discovery against
`RecordedProbe` and compares with LibreNMS `tests/data/*.json` (1,564 files).
It scores each module separately (os, sensors, processors, mempools, storage,
then ports and the rest as they land) and skips modules that are not
implemented, so the pass rate means something from the first run.

**Current** (with the symbol index, 1,522 fixtures with a recording; the
baseline was 0 rows exact in every module):

| Module | Fixtures exact | Rows expected | Rows exact | Notes |
|---|---:|---:|---:|---|
| os | 0 of 1,512 | 1,512 | 0 | Core fields only; field accuracy 73.2% |
| sensors | 655 of 963 | 51,803 | 44,559 (86.0%) | yaml 23,907 of 25,590 (93.4%); entity-sensor 3,302 of 3,302 and cisco-* 1,148 of 1,148 where ported |
| processors | 0 of 654 | 2,338 | 0 | not implemented |
| mempools | 0 of 542 | 1,450 | 0 | not implemented |
| storage | 0 of 223 | 1,365 | 0 | not implemented |

Sensor rows by `sensor_source` in `tests/data`: yaml 25,590; the rest come from
PHP code upstream (entity-sensor 3,570, legacy 2,277, cisco-state 870, ups-mib
721 and 20 smaller ones), plus the `state_indexes` rows. entity-sensor is ported
(`lapsemon.entity_sensor`: the base trait and Arista's overrides;
`lapsemon.cisco`: CiscoEntitySensorMib with the IOS-XR override), as are
cisco-count, cisco-temperature and cisco-state (`lapsemon.cisco`); 268
entity-sensor rows belong to OSes whose PHP class overrides it (ASA, Viptela,
Fortiswitch, XOS, Rittal, Arris) and are out of scope until those are ported.
Modules that match interfaces and transceivers (Arista DOM sensors, Cisco
transceiver sensors) use the ports and transceivers in the fixture's own test
data, as upstream's test run has them (`lapsemon.ports`).

**Divergence from LibreNMS (Decided): Cisco threshold check.** Some agents
report CISCO-ENTITY-SENSOR-MIB thresholds that do not fit the sensor. On a
Catalyst 4500 running IOS 12.2(54)SG1, DOM supply-voltage thresholds come at
precision 1 against a sensor at precision 2 (3.0–3.6 V read as 0.30–0.36 V),
and DOM bias-current thresholds are four copies of one placeholder value.
LibreNMS stores these, so the sensors alarm permanently. `lapsemon.cisco.check_thresholds`
compares the raw value with each threshold against the table's own
`entSensorThresholdEvaluation`:
- When the thresholds agree with the evaluation as reported, or the table has no
  evaluation, lapsemon uses them exactly as LibreNMS does.
- When exactly one power-of-ten rescale agrees with every evaluation, lapsemon
  rescales the thresholds.
- Otherwise it drops them.

Every correction is listed under `lapsemon_fixups` in the discovery output and
marked by `lapsemon discover`. Golden parity is unchanged: the one fixture with
evaluations (iosxe_c9800) agrees as reported.

The 1,683 YAML rows still missing:

- **MIB names that do not resolve** (about 1,750 rows across 40 fixtures at the
  first measurement, fewer since): modules lnmsc does not compile (216 of
  4,872), and references such as `cfwConnectionStatValue.protoIp.currentInUse`
  that name an index by enum label.
- **Skip rules on device fields** (`skip_values` with `device: version`): need
  the YAML `os` fields first (airos).
- **User functions that are PHP methods** (`\\LibreNMS\\OS\\Packetlight::convertWattToDbm`
  and five others) and `dateToRuntime`, which depends on the current time: those
  sensors are left out rather than stored with a wrong value.

`lapsemon.discover` runs Core (system OIDs, detection, `type`) and the generic
half of the Os module (`sysContact`, `sysLocation`). Every os row still misses
`icon`, and most miss `hardware`, `version` and `serial`; those come from the
YAML `os` section. `icon` also needs the list of upstream image files
(`Url::findOsImage` checks which exist).

### 4.2 Hand-ported modules

The YAML covers only sensors, processors, mempools, storage and OS fields.
These are PHP upstream and need a Python port each. The tables already exist.

| Module | Tables | Priority |
|---|---|---|
| ports (IF-MIB) | `ports`, `ports_statistics`, `ports_stack` | 1 |
| addresses | `ipv4_addresses`, `ipv4_networks`, `ipv6_addresses`, `ipv6_networks` | 1 |
| BGP | `bgpPeers`, `bgpPeers_cbgp` | 2 |
| LLDP / CDP links | `links` | 2 |
| OSPF, IS-IS | `ospf_*`, `isis_adjacencies` | 2 |
| inventory, optics | `entPhysical`, `transceivers` | 2 |
| ARP / ND, FDB | `ipv4_mac`, `ipv6_nd`, `ports_fdb` | 3 |
| VLANs, VRFs, routes | `vlans`, `ports_vlans`, `vrfs`, `route` | 3 |

Addresses are priority 1 because event source matching depends on them
(Section 5.1, device lookup).

### 4.3 SNMP transport

**Decided:**

- The probe protocol widens to typed results: `get_items` / `walk_items`
  return `(numeric oid, type, value)` with raw bytes for OCTET STRING. String
  formatting for detection rules is a separate layer (it starts as
  `RecordedProbe._format`), so it is the same whichever library sends packets.
  **Done:** `lapsemon.snmp` (`Varbind`, `SnmpTransport`, `Probe`);
  `RecordedTransport` answers from recordings, `RecordedProbe` wraps it.
- Every call takes an optional SNMP `context`. **Done:** a recording `stem`
  with context `ctx` reads `stem@ctx.snmprec`, then `stem_ctx.snmprec` (the
  name the upstream mock builds). LibreNMS uses contexts for
  per-VLAN bridge and FDB data on Cisco (`community@vlan`) and for per-VRF
  tables; the `@` recordings in `tests/snmpsim` are contexts.
- The transport sits behind an interface. pysnmp (pure Python, matches
  librenms-mibs-python) is implemented first and benchmarked on large walks
  (full `ifTable` on a big chassis, BGP and route tables) before the poller is
  built on it. There is no net-snmp fallback (Section 1). If pysnmp is slow on
  large walks, the fix is GETBULK sizing, concurrency and batching within
  pysnmp. **Done:** `lapsemon.transport.PysnmpTransport` (GETBULK or GETNEXT
  walks bounded to the subtree, stop on a non-increasing OID, fall back to a
  get on an empty walk, as snmpwalk does; v1/v2c contexts as `community@ctx`).
  Tested against snmpsim serving recordings: results equal `RecordedTransport`'s.
  The benchmark is still to do.
- Detection rules pass net-snmp option strings (`-OQUs` and similar); the
  formatting layer honours the ones the definitions use.

**Finding (2026-12-10): two formatting profiles.** Upstream checks detection
and discovery through different paths:

- `OSDiscoveryTest` uses the snmprec mock backend: values as stored, only
  `-On` honoured. `Probe.get` / `walk` reproduce this, and golden detection is
  unchanged by the move (2,039 of 2,087 without an index, before and after).
- `OSModulesTest`, which produced `tests/data`, needs a running snmpsim and
  reads values through net-snmp and `RawSnmpResponse`. The baseline shows what
  that adds: quoted strings are unquoted and unescaped (`"1d34"` becomes
  `1d34`), non-printable bytes print as `.`, `Hex-STRING` output goes through
  `StringHelpers::decodeSnmpHexText`, and the `-O` flags in the discovery YAML
  (`-OQUs`, `-OteQUSb` and others) change enum, unit and index output.

`StringHelpers::inferEncoding` is ported (`lapsemon.snmp.infer_encoding`)
and applies to both: valid UTF-8 as is, else `0xDA` to newline, then GB,
Windows-1252 and CP850.

**Decided: value rules, not net-snmp text.** `tests/data` holds what LibreNMS
keeps after parsing net-snmp output, not the output itself. The discovery
engine produces those stored values directly from each `Varbind` and the MIB
metadata in `symbols.db`, with no text round-trip:

| Source | Rule |
|---|---|
| Value type | strings unquoted and unescaped as upstream stores them; integer types as numbers; non-printable bytes handled as the stored data shows |
| `-O` flags in the YAML | `e` enum numbers instead of labels, `U` no units, `t` raw timeticks, `b` numeric indexes, `x` / `a` force hex or ASCII |
| MIB metadata | enum labels, units, display hints (MAC, DateAndTime, hex strings) |
| LibreNMS helpers | `inferEncoding` (done), `decodeSnmpHexText` |

Each rule is ported from upstream source and net-snmp's display logic, never
written from memory, and is confirmed by `golden_discover.py`. Type and flag
rules come first. Display hints are indexed: the vendored lnmsc (3.5.0) writes
`symbols.display_hint`, and `Symbol.display_hint` carries it.

**Done:** `lapsemon.netsnmp` ports net-snmp's value printers (`sprint_realloc_*`
in `snmplib/mib.c`: strings with `-Oa`/`-Ox`/guess, hex lines of 16, enums,
units, timeticks, hinted integers and octets, BITS, OIDs) and
`RawSnmpResponse`'s parse (unquote, `stripslashes`, trim, encoding inference),
then `valuesByIndex`. The printer follows the MIB type when the wire type
matches it and the wire type otherwise, as net-snmp does. Names print from the
module the query names first (LibreNMS loads that MIB). One gap: without `-Ob`
net-snmp decodes indexes from the INDEX clause; lapsemon prints them numerically
(two sensor definitions use such flags). YAML discovery sets `-Ih` almost
everywhere, so display hints rarely apply there.

### 4.4 Device inventory and credentials

Upstream moved credentials off `devices` in October 2026: the SNMP credential
and transport columns are gone, replaced by `secrets` (encrypted with the
Laravel application key) and `device_polling_methods` (one row per device and
method: `method_type`, `enabled`, `affects_availability`, `secret_id`,
`settings`, `last_check_*`). lapsemon keeps `device_polling_methods` with its
upstream columns, except that `secret_id` becomes `credential_name`, a reference
into the Secure Cartography 2 vault. `secrets` is not ported.

**Decided:** lapsemon does not find devices itself (no LibreNMS-style
autodiscovery). Devices come from topology maps produced by Secure
Cartography 2 or netlapse, which export the same `map.json` schema, through a
staging step. `lapsemon device add / list / remove` covers single devices.
Discovery in this document always means per-device discovery of a device
already in `devices`.

**Map fields used**

| Map field | Used for |
|---|---|
| top-level key, `node_details.metadata.sys_name`, `metadata.fqdn` | identity, `devices.hostname`, `devices.sysName` |
| `node_details.ip` | management address (`devices.ip`) |
| `node_details.platform`, `vendor`, `model`, `os_version` | hints shown at review; not used for `os` |
| `node_details.metadata.credential_used` | name of a vault credential; never the secret |
| `peers` (CDP / LLDP neighbors, `connections` port pairs) | peer-only candidates, and the expected topology |

**Staging.** `lapsemon import <map.json>` writes candidates to
`device_staging`, never straight to `devices`:

- Each row holds the source file and its hash, the map key, management IP,
  hostname, sysName, platform hints, credential name, a match result and a
  status (`new`, `changed`, `unchanged`, `gone`, `approved`, `ignored`).
- Matching against existing devices is by sysName, then management IP. A
  re-import of a newer map is a diff: new, changed and gone rows, no
  duplicates.
- Nodes that appear only under another node's `peers` (phones, APs, devices
  the crawl did not log into) are staged as `peer_only` and are not approved
  by default.
- `lapsemon staging list` shows the diff; `lapsemon staging approve` takes
  all, a filter, or a list; `--auto` approves new and changed non-peer rows.
- Approval resolves the credential name in the vault, runs lapsemon's own SNMP
  detection to set `os` (the map's `platform` is only a hint), inserts or
  updates `devices` and its `device_polling_methods` rows, and queues the
  device for discovery.
- CSV lists and NetBox are later adapters into the same table.

**Credentials.** **Decided:** lapsemon reads the Secure Cartography 2 vault
(`~/.seccart2/credentials.db`, `SECCART2_HOME` honoured) read-only, so one set
of credentials serves both tools and a credential name in a map resolves with
no mapping.

- The vault is SQLite with per-credential secrets encrypted by Fernet under a
  key derived from the master password (PBKDF2-HMAC-SHA256, 480,000
  iterations, salt in `vault_metadata`). Types: SSH (password or key), SNMP
  v2c, SNMP v3 (auth and priv protocols, `context_name` in `settings_json`).
- lapsemon does not use seccart2's `CredentialVault` class: it opens
  connections read-write, creates the directory, and may initialise or migrate
  the schema. lapsemon has its own reader that opens
  `file:...credentials.db?mode=ro`, checks the vault `schema_version` it
  supports (1 today), and uses the same key derivation. It never writes, so
  usage counters (`last_used_at`, `use_count`) are not touched and seccart2
  stays the only writer of the file.
- The poller and receiver unlock once at start from `SCNG_VAULT_PASSWORD`,
  supplied under systemd from a mode `600` `EnvironmentFile` or
  `LoadCredential=`. Decrypted credentials are cached in memory by name; the
  cache reloads when the vault file's mtime changes.
- The key derivation and Fernet code are shared with seccart2, not depended on
  as a package (seccart2 pulls in PyQt6, WebEngine and `paramiko<4`); the
  `creds` module depends only on `cryptography` and is a candidate for a
  standalone package both import.
- `state.db` holds no secrets.

**Expected topology.** **Decided:** history is kept per map.

- `topology_imports`: one row per import (`import_id`, map name, source file,
  content hash, imported at, node and link counts). A map is identified by its
  name, set on import and defaulting to the file name, so successive crawls of
  the same network form one history.
- `topology_expected`: the map's peer connections for each import (`import_id`,
  device, local port, remote device, remote port, protocol). Rows are never
  updated; a new import adds a new set. Re-importing a file whose hash matches
  the latest import of that map adds nothing.
- The current expected topology for a map is its latest import.
- `lapsemon topology diff <map>` compares the latest two imports, or any two
  by `import_id`: links added, removed, or moved to another port, plus nodes
  that appeared or disappeared. This needs no polling, so it works from the
  first import.
- Once the links module discovers real neighbors (stage 7), lapsemon also
  compares the latest import with discovered links: a missing, moved or new
  link. LibreNMS has no equivalent.
- Retention follows the imports: the last 30 imports per map are kept by
  default, older ones are pruned with their rows.

SNMPv3 traps use separate credentials: USM users and, for traps, each sender's
engine ID (for informs, the receiver's). **Decided:** trap users are SNMP v3
vault credentials tagged `trap`, with the sender's engine ID in
`settings_json` (not secret). The receiver loads them at start and on vault
change. No `trap_users` table.

### 4.5 Poller

- Availability loop: ICMP every 60 seconds by default, independent of the SNMP
  cycle; writes `devices.status`, `status_reason`, `device_outages`, and the
  ping columns of `device_stats` (`ping_last_timestamp`, `ping_rtt_*`,
  `ping_loss_*`). Upstream moved ping results there from `devices`; the vendored
  alert rules and the `ping_rtt_variance_perc` / `ping_loss_variance_perc`
  macros read them (Section 3.4).
- Scheduler with per-device intervals, and a re-poll path fed by
  `repoll_queue` through the cursor in `event_cursors`.
- Counter to rate conversion: 32 and 64-bit wrap, sysUpTime reset, missed polls.
- Rates are written to `metrics.db` and also onto the state row where upstream
  keeps them (`ports.ifInOctets_rate`, `ifOutOctets_rate` and the other
  `*_rate` columns). Upstream alert macros such as `port_usage_perc` read those
  columns; without them port alerts never fire.
- Series registration in `metrics.db` on discovery.
- One transaction per device per cycle, written by the parent process.
- State changes the poller observes are written to `eventlog`, including flaps
  reported by events (Section 3.4).

### 4.6 Alerting

`alert_rules.json` (240 rules) is vendored and the alert tables are ported.
Column names match upstream, but the rules are not SQLite-ready as they stand:

- They rely on 43 macros from `config_definitions.json`
  (`alert.macros.rule.*`), written in MySQL. For example `device_up` is
  `(%devices.status = 1 && %macros.device)`, `past_5m` is
  `DATE_SUB(NOW(),INTERVAL 5 MINUTE)`, and `port_usage_perc` uses `IF()`.
  The evaluator needs a translation layer: `&&` / `||` to `AND` / `OR`, `IF` to
  `IIF`, date arithmetic to SQLite `datetime()` modifiers.
- 40 rules use the `regex` operator. SQLite has no built-in `REGEXP`; the
  evaluator registers one on its connection.
- Upstream builds joins between tables from the fields a rule uses; that join
  path logic needs a port.
- **Decided:** all stored datetimes are UTC, and the macros are written to
  match.

Also needed: state tracking in `alerts` / `alert_log`, templates, transports.

### 4.7 API and UI

Read-only over the three databases, in short read transactions (Section 3.3),
apart from the administrative writes listed in Section 3.1. Not designed yet.

## 5. Events: syslog and SNMP traps

**Decided:** both are in scope, stored in `events.db` (Section 3.2) and
handled as observations, not state (Section 3.4). **Proposed:** the remaining
detail in 5.3 to 5.6. Sections 5.1 and 5.2 describe upstream as read from a
LibreNMS checkout at commit `62a0b30` (2026-12-10); each statement names its
source file.

### 5.1 Upstream syslog, from source

**Ingest path** (`doc/Extensions/Syslog.md`, `syslog.php`)

- Disabled by default (`enable_syslog` false).
- syslog-ng or rsyslog listens on 514 and pipes one line per message to
  `syslog.php` on stdin. The syslog-ng template is
  `$HOST||$FACILITY||$PRIORITY||$LEVEL||$TAG||$R_YEAR-$R_MONTH-$R_DAY $R_HOUR:$R_MIN:$R_SEC||$MSG||$PROGRAM`.
- The timestamp is the receive time (`$R_` macros), not the device's clock.
- `facility`, `priority` and `level` arrive as names (`local7`, `info`); in the
  test fixtures `tag` is the PRI byte as two hex digits (`0e`, `be`). The
  rsyslog templates fill `level` and `tag` differently, so the columns are not
  consistent across upstream installs.
- The rsyslog section prefers `%fromhost%` (the sending address) over the
  hostname inside the message.
- A JSON sink also exists: `POST /api/v0/syslogsink`, `msg` and `host` required.

**Processing** (`LibreNMS/Syslog/Processor.php`, `Entry.php`)

1. Split on `||`; anything but 8 fields is discarded.
2. Drop the message if it contains any `syslog_filter` substring. Defaults:
   `last message repeated`, `Connection from UDP: [`,
   `ipSystemStatsTable node ipSystemStatsOutFragOKs not implemented`, `diskio.c`.
3. Resolve the host: strip a leading `::ffff:`, then apply the `syslog_xlate`
   name map.
4. Find the device (see lookup below). No device: the message is not stored.
5. Run syslog hooks if `enable_syslog_hooks` is set. Hooks run before the OS
   parse, against `program + ': ' + msg`.
6. OS-specific program / message split for `ios`, `iosxe`, `catos`, `linux`,
   `procurve` and `zywall` only. Every other OS, Junos, EOS and NX-OS
   included, is stored as the syslog daemon split it.
7. `program` is upper-cased, trimmed and cut to 32 characters; `msg` is trimmed.
8. Insert into `syslog`.

**Device lookup** (`Processor::deviceInfo`, `Device::scopeHasIp`,
`scopeOrderByIpOwner`, `tests/Feature/SyslogDeviceLookupTest.php`)

- Matches `hostname`, `sysName`, `devices.ip`, or any `ipv4_addresses` /
  `ipv6_addresses` row.
- A device that owns the identifier (hostname, sysName or device address) wins
  over a device that only has the address on a port; ties go to the lowest
  `device_id`.
- Hits are cached for the life of the process; misses for 60 seconds.

**Hooks** (`doc/Extensions/Syslog.md`, `scripts/syslog-notify-oxidized.php`)

No OS definition ships a hook; they are user configuration. The documented
config-change patterns, used to tell Oxidized to re-fetch a config:

| OS | Regex |
|---|---|
| ios | `/%SYS-(SW[0-9]+-)?5-CONFIG_I/` |
| nxos | `/%VSHD-5-VSHD_SYSLOG_CONFIG_I/` |
| iosxr | `/%GBL-CONFIG-6-DB_COMMIT/` |
| junos | `/UI_COMMIT:/` |
| asa | `/%ASA-(config-)?5-111005/` |

**Alerting** (`alert_rules.json`, already vendored)

Syslog alerts are ordinary alert rules that query the `syslog` table over a
time window (`syslog.timestamp >= macros.past_5m` plus a regex on `syslog.msg`
or `syslog.priority`). Four ship in the collection: authentication failure,
alert priority, emergency priority, ARP table full.

**Retention** (`app/Console/Commands/MaintenanceCleanupSyslog.php`)

`syslog_purge`, default 30 days, deleted in batches of 5,000 rows.

**Tests** (`tests/Feature/SyslogTest.php`)

About 30 input / expected pairs for the OS split step: IOS and CatOS, Linux,
ProCurve, ZyWALL. All are in the `||` format, after the syslog daemon has
parsed the wire message. None cover Junos, EOS or NX-OS.

### 5.2 Upstream traps, from source

(`LibreNMS/Snmptrap/Dispatcher.php`, `Trap.php`, `Handlers/`)

- snmptrapd passes text to a dispatcher that picks one of 193 handler classes
  by trap name. It depends on snmptrapd having MIBs loaded.
- The handler updates a state row (for example `bgpPeers.bgpPeerState`) and
  writes `eventlog`. The dispatcher then re-runs the device's alert rules.
- There is no trap table. Unhandled traps are logged to `eventlog` by default
  (`snmptraps.eventlog` = `unhandled`). Traps with no matching device are dropped.

### 5.3 Receiver

- One process, asyncio, UDP 514 and UDP 162. **Decided:** UDP only in the
  first version; TCP 514 is added when something forwards over it.
- A Python parser for RFC 3164 and RFC 5424 replaces the syslog daemon. It
  produces the same eight fields as the syslog-ng template: names for
  `facility`, `priority` and `level`, the PRI byte in hex for `tag`, receive
  time (UTC) for `timestamp`.
- `host` is the datagram source address, as upstream prefers.
- The processing steps in 5.1 are ported in the same order, including
  `syslog_filter`, `syslog_xlate`, the lookup precedence and the 60-second
  miss cache. Lookups read `state.db` through a read-only attach.
- Trap decoding for v1, v2c and v3, plus informs. Names come from `symbols.db`
  (`SymbolIndex.name_for`), so no MIBs are loaded in the trap path. v3
  credentials are vault credentials tagged `trap` (Section 4.4).
- Difference from upstream: unknown senders are stored with a NULL `device_id`.
- Batched commits every few hundred milliseconds and a per-source rate cap.
- Ports 162 and 514 are privileged. **Proposed:** the receiver runs unprivileged
  with `CAP_NET_BIND_SERVICE` (systemd `AmbientCapabilities`); a port redirect
  to an unprivileged port is the documented alternative.

### 5.4 Event tables in events.db

| Table | Source | Columns |
|---|---|---|
| `syslog` | ported from LibreNMS | `device_id`, `facility`, `priority`, `level`, `tag`, `timestamp`, `program`, `msg`, `seq`; plus `source_ip` |
| `traps` | new | `trap_id`, `received`, `source_ip`, `device_id` (nullable), `trap_oid` (numeric), `trap_name`, `varbinds` (JSON), `handled` |
| `repoll_queue` | new, append-only | `id`, `created`, `device_id`, `entity_type`, `entity_id`, `reason`, `source` (`trap` / `syslog`, with the row id) |

`repoll_queue` has no `taken` column: the poller keeps its position in
`state.db` `event_cursors` (Section 3.3).

Upstream indexes on `syslog` are kept: `(device_id, timestamp)`, `timestamp`,
`(priority, level)`. `traps` gets `(device_id, received)` and `received`.

Retention follows upstream: `syslog_purge` default 30 days, deleted in batches
of 5,000 rows so the write lock is released between batches. `traps` and
`repoll_queue` use the same purge.

### 5.5 Handlers and hooks

- **Decided:** a trap handler stores the trap and appends a re-poll hint. It
  does not write state rows and does not write `eventlog`; the poller does both
  when it confirms the change (Section 3.4). Unhandled traps are kept in
  `traps` with `handled` = 0.
- **Trap handlers** are keyed on the numeric trap OID. Each maps a trap to the
  entity to re-poll. First set: `LinkUp`, `LinkDown`, `BgpEstablished`,
  `BgpBackwardTransition`, `JnxBgpM2Established`, `JnxBgpM2BackwardTransition`,
  `OspfNbrStateChange`, `OspfIfStateChange`, `ColdBoot`, `WarmBoot`,
  `JnxCmCfgChange`, `CiscoConfigManEvent`, `JnxDomAlarmSet`,
  `JnxDomAlarmCleared`, `JnxPowerSupplyFailure`, `JnxPowerSupplyOk`.
- **Syslog hooks** keep the upstream shape (per-OS regex against
  `program + ': ' + msg`) with an internal action in place of a shell script.
  The first hook set is the config-change table in 5.1, and its action is a
  netlapse capture trigger.
- **Syslog alerts** stay as alert rules over the `syslog` table, as upstream.
- Syslog patterns for link, BGP and OSPF events are not in upstream. If wanted
  they are written from captured device messages.

### 5.6 Test data

- Port `SyslogTest.php` (OS split) and `SyslogDeviceLookupTest.php` (lookup
  precedence, miss cache) as pytest cases.
- Upstream has nothing for the wire parser or for Junos, EOS and NX-OS. Those
  fixtures come from real datagrams captured from the gear, Junos in both
  default and `structured-data` format.
- Upstream trap handlers have tests under `tests/Feature/SnmpTraps/`, in
  snmptrapd text format; usable for which entity a trap points at, not for PDU
  decoding.

## 6. Schema

**Decided:** the source for `state.db` is
`lapsemon/definitions/schema/db_schema.yaml`, LibreNMS's validator schema,
vendored at the pinned commit with the definitions (Section 3.5). Upstream
keeps it in step with its migrations.

The previous source, `database/schema/mysql-schema.sql`, is a Laravel schema
dump that upstream regenerates rarely: at `4abd981` it stops at migration
`2025_05_25` and 105 migrations follow it, 34 of them on ported tables.
`tools/mysql2sqlite.py` now reads the YAML by default, and
`tests/test_schema_gen.py` checks that the committed `state_schema.sql` matches
it.

`db_schema.yaml` was checked against a `mysqldump --no-data` of a running
LibreNMS instance (`php82` branch, 430 migrations): the two agree on every
table except the six changed by the 17 migrations that instance lacks. The
YAML marks generated columns but does not carry their expressions; the two in
`device_stats` (`ping_rtt_diff_avg_last`, `ping_rtt_diff_prev_last`) are
supplied by the generator. A dump of a migrated database stays usable as a
cross-check: the dump of that instance, converted with the same table set,
matches the YAML output column for column, index for index and key for key,
except for the three ported tables the 17 missing migrations change
(`sensors`, `ports_fdb`, `isis_adjacencies`).

`state_schema.sql` holds 77 upstream tables: the original 55 plus these 22.

| Added | Why |
|---|---|
| `device_stats` | ping results (Section 4.5); read by vendored alert rules |
| `device_polling_methods` | per-device polling method and vault credential name (Section 4.4) |
| `alert_faults`, `alert_operations`, `alert_operation_segments`, `alert_operation_transport_map` | upstream alerting rework; `alert_rules.alert_operation_id`, `alert_log.fault_id` |
| `ospfv3_instances`, `ospfv3_areas`, `ospfv3_ports`, `ospfv3_nbrs` | OSPFv2 is ported, v3 is not |
| `alert_transport_groups`, `transport_group_transport` | `alert_transport_map.transport_or_group_id` can point at a group |
| `entPhysical_state`, `entityState` | FRU and module operational state |
| `stp`, `ports_stp` | spanning tree state |
| `port_groups`, `port_group_port` | port grouping for alert scoping |
| `component`, `component_prefs`, `component_statuslog` | generic bucket several upstream modules use |
| `customoids` | user-defined OIDs |

lapsemon's own `state.db` tables are not upstream ports and are added with the
stage that uses them: `event_cursors` (Section 3.3, stage 5), `device_staging`,
`topology_imports`, `topology_expected` (Section 4.4, stage 4).

`syslog`, `traps` and `repoll_queue` go in a new `events_schema.sql` for
`events.db` (Section 5.4).

**Decided:** MPLS and pseudowire tables stay out until LSPs or L2 circuits are
monitored; regenerating the schema is cheap.

Left out on purpose: `secrets` (Section 4.4), billing, users / roles /
permissions, sessions, custom maps, dashboards, `poller_cluster*`,
applications, services, wireless, and the vendor-specific tables.

## 7. Storage at scale

The current layout clusters `sample_raw` on `(series_id, ts)` with no index on
`ts`. Two problems follow:

- **Writes.** Each poll cycle dirties about one leaf page per series. At
  150,000 series that is about 150,000 pages (around 600 MB) through the WAL
  per cycle, then written again at checkpoint.
- **Maintenance.** The rollup (`WHERE ts >= done_to`) and the prune `DELETE`
  in `metrics_maint.sql` cannot use the primary key, so each run scans the
  whole table: about 300 million rows at 7-day retention.

Estimate: 150,000 series at 5-minute polling is about 43 million rows a day.

**Decided:** staging plus daily tables.

- Each poll cycle appends to a small `sample_stage` table keyed
  `(ts, series_id)`: sequential writes, a few hundred pages per cycle.
- Once an hour, the poller moves staging into that day's table
  (`sample_YYYYMMDD`, keyed `(series_id, ts)`, `WITHOUT ROWID`) as one sorted
  bulk insert. Each series' leaf page is touched once an hour instead of
  every cycle.
- `rollup_1h` is computed from the staging rows at that move, while they are
  still small; `rollup_1d` from `rollup_1h` as today.
- Retention drops a whole day table (`DROP TABLE`) instead of deleting rows.
  Freed pages go back to the freelist and are reused.
- Graph reads for raw data `UNION ALL` up to 7 day tables plus staging, each
  a range scan on `(series_id, ts)`.

`metrics_maint.sql` is replaced as part of this change.

## 8. Roadmap

| # | Stage | Depends on | Verified by |
|---|---|---|---|
| 1 | YAML discovery engine, widened probe protocol (typed results, context) | done stages | `golden_discover.py` vs `tests/data`, per module |
| 2 | Ports and addresses | 1 | `tests/data` port and address sections |
| 3 | Schema generator from `db_schema.yaml` and regenerated `state.db` (Section 6, done), `write()` helper (done), `events.db` schema, raw storage layout (Section 7) | none | `tests/test_db.py` |
| 4 | SNMP transport with benchmark; read-only vault reader; device add, map import, staging, topology history and `topology diff` | 1 | recordings over snmpsim, the `attached_demo` map from Secure Cartography 2, then lab devices |
| 5 | Poller, availability loop | 2, 3, 4 | recordings replayed over time |
| 6 | Events: receiver, trap handlers, syslog hooks | 2, 3, 5 | ported upstream tests, captured syslog lines, replayed traps |
| 7 | BGP, links, OSPF, IS-IS, inventory modules; topology comparison against imported maps | 5 | `tests/data`; imported map vs discovered links |
| 8 | Alerting, macro translation | 5, 6 | upstream rule collection |
| 9 | API / UI | 5 | |

## 9. Open questions

1. Real series count, to replace the 150,000 estimate. Measured once discovery
   runs on real gear; the storage layout in Section 7 does not depend on it.
2. Whether the receiver ships syslog message search (FTS5). **Proposed:** not
   in the first version. FTS triggers double insert cost during a syslog
   storm, and time-bounded `LIKE` queries cover the first needs.
3. A JSON syslog sink in the API, as upstream has. **Proposed:** deferred until
   the API has authentication.
4. How trap sender engine IDs are learned, beyond entering them by hand
   (Section 4.4).
5. Receiver port binding: `CAP_NET_BIND_SERVICE` or a port redirect
   (Section 5.3).
6. pysnmp walk throughput on the largest tables; the benchmark in Section 4.3
   sets GETBULK sizes and poller concurrency (there is no net-snmp fallback).

Answered since the previous revision: net-snmp (not used, pure Python,
Section 1); discovery value formatting (value rules from typed results,
Section 4.3); golden detection miss rate (none with a
symbol index, Section 2); SNMP library (pysnmp first behind an interface,
Section 4.3); raw sample layout (Section 7); TCP syslog (UDP first,
Section 5.3); MPLS tables (out, Section 6); trap handlers (re-poll hint only,
Section 5.5); expected topology history (kept per map, Section 4.4);
credentials (Secure Cartography 2 vault, read-only, Section 4.4); trap users
(vault credentials tagged `trap`, Section 4.4); schema source
(`db_schema.yaml`, Section 6).
