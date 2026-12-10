# Vendored lnmsc

Source: librenms-mibs-python by Scott Peterman, `lnmsc.py` 3.4.0 plus `overrides/`
License: MIT (see `LICENSE` here). The GPL-3.0 PyQt6 MIB browser and the report
tools are not vendored.

Local changes (version 3.5.0), to be carried back to librenms-mibs-python:

- `symbols.display_hint`: the TEXTUAL-CONVENTION DISPLAY-HINT of each scalar and
  column (`1x:`, `255a`, `2d-1m-1d,1d:1d:1d.1d,1a1d:1d`), read from the pysnmp
  syntax class. `lapsemon.symbols` reads indexes with or without the column.

## Use

lapsemon needs only `symbols.db`. The compiled `.py` modules are build output:
they stay out of git (`compiled_mibs/` is ignored) and lapsemon never imports
them. Build from the LibreNMS `mibs/` tree at the commit in
`lapsemon/definitions/UPSTREAM.md`:

```bash
pip install -e ".[mibs]"
python3 tools/lnmsc/lnmsc.py librenms/mibs --all -o compiled_mibs --index
```

`--index-only -o compiled_mibs` rebuilds `symbols.db` from an existing output
directory. Requirements: `pysmi` and `pysnmp`, both pure Python.

## Re-sync

Copy `lnmsc.py` and `overrides/` from librenms-mibs-python, keep the local changes
above until upstream has them, and update the version line here.
