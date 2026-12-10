# Claude sandbox notes

Setup for a Claude sandbox session working on this project.

## Setup

```bash
pip install --break-system-packages -e ".[dev]"
python3 -m pytest -q
```

Expected: 26 tests pass in about a second.

## Quirks

- **No network devices are reachable.** Nothing here can be tested against
  live SNMP. Tests use sample sysDescr/sysObjectID strings and a `NullProbe`.
  When the SNMP transport lands, test it against recorded walk files.
- **The definitions are bundled.** `DefinitionStore.load()` needs no LibreNMS
  checkout. Only re-syncing (`lapsemon/definitions/UPSTREAM.md`) or regenerating
  the schema (`tools/mysql2sqlite.py`) needs one; GitHub is reachable:
  `git clone --depth 1 --filter=blob:none --sparse https://github.com/librenms/librenms.git`
  then `git -C librenms sparse-checkout set resources/definitions database/schema`.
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
- **Everything is headless.** No GUI, no services to start.
- **Databases are scratch.** `data/` and `*.db` are git-ignored; tests write
  to pytest's tmp_path.
