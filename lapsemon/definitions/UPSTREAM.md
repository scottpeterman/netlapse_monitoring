# Vendored LibreNMS definitions

Source: https://github.com/librenms/librenms, directory `resources/definitions/`
Commit: 4abd981b23314166e9b53e15e6f43dce66338e0d (2026-12-09)
License: GPL-3.0-or-later (see LICENSE at the repository root)

Files are unmodified copies.

`tools/golden_detect.py` and `tools/golden_discover.py` use LibreNMS's
`tests/snmpsim` recordings and `tests/data` expected results from the same commit;
the README has the sparse fetch.

| Path | Used by |
|---|---|
| `os_detection/*.yaml` | `lapsemon.defs` - OS detection rules and per-OS settings |
| `os_discovery/*.yaml` | `lapsemon.defs` - sensor, processor, mempool, storage and OS-field discovery |
| `schema/*.json` | upstream JSON Schemas for the YAML files (reference) |
| `alert_rules.json` | upstream alert rule collection (reference, for the alerting stage) |
| `config_definitions.json` | upstream config defaults (reference) |
| `permissions.yaml` | upstream web permissions (reference) |

To re-sync from a LibreNMS checkout, run from the repository root:

```bash
rm -rf lapsemon/definitions/os_detection lapsemon/definitions/os_discovery lapsemon/definitions/schema
cp -r librenms/resources/definitions/os_detection librenms/resources/definitions/os_discovery librenms/resources/definitions/schema lapsemon/definitions/
cp librenms/resources/definitions/alert_rules.json librenms/resources/definitions/config_definitions.json librenms/resources/definitions/permissions.yaml lapsemon/definitions/
git -C librenms rev-parse HEAD
python -m lapsemon defs validate
```

Then update the commit line above.
