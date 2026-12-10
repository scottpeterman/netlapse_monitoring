# Claude sandbox notes

Setup for a Claude sandbox session working on this project.

## Setup

```bash
pip install --break-system-packages -e ".[dev]"
python3 -m pytest -q
```

Expected: 39 tests pass in a few seconds.

## Quirks

- **No network devices are reachable.** Nothing here can be tested against
  live SNMP. Tests use sample sysDescr/sysObjectID strings and a `NullProbe`.
  When the SNMP transport lands, test it against recorded walk files.
- **The definitions are bundled.** `DefinitionStore.load()` needs no LibreNMS
  checkout, and neither does regenerating the schema:
  `python3 tools/mysql2sqlite.py -o lapsemon/schema/state_schema.sql` reads the
  vendored `db_schema.yaml`. Only re-syncing (`lapsemon/definitions/UPSTREAM.md`)
  needs a checkout; GitHub is reachable:
  `git clone --depth 1 --filter=blob:none --sparse https://github.com/librenms/librenms.git`
  then `git -C librenms sparse-checkout set resources/definitions`.
- **Existing data directories are not migrated.** `init` only creates missing
  tables (`IF NOT EXISTS`), so a `state.db` made before a schema change keeps its
  old columns. Delete it and run `lapsemon init` again.
- **Load YAML only through `lapsemon.defs`.** The files are YAML 1.2; plain
  `yaml.safe_load` turns `on`/`off` state labels into booleans and fails on
  two files.
- **SQLite 3.38 or newer** is required (`unixepoch()` in metrics_schema.sql).
  Check with `python3 -c "import sqlite3; print(sqlite3.sqlite_version)"`.
- **Symbol index for real resolution.** Tests use a hand-built index. For the
  coverage tool, build a real `symbols.db` with librenms-mibs-python (needs
  the LibreNMS `mibs/` tree, about 5 minutes on 2 cores, ~240 MB):
  `python lnmsc.py librenms/mibs --all -o /tmp/compiled --index`, then
  `python3 tools/mib_coverage.py /tmp/compiled/symbols.db`.
- **Golden detection needs the LibreNMS recordings** (`tests/snmpsim`, 153 MB;
  `tests/data` is 356 MB more and only needed for discovery comparisons). Sparse
  checkout as in the README, then `python3 tools/golden_detect.py librenms --symbols
  /tmp/compiled/symbols.db`. About 2,100 recordings in under a minute.
- **Everything is headless.** No GUI, no services to start.
- **Databases are scratch.** `data/` and `*.db` are git-ignored; tests write
  to pytest's tmp_path.
