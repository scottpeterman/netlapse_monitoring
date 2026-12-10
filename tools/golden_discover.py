#!/usr/bin/env python3
"""
Discovery against LibreNMS's own recordings and expected data.

For every tests/data/<fixture>.json with discovery data for a scored module
(os, sensors, processors, mempools, storage), runs lapsemon.discover against
tests/snmpsim/<fixture>.snmprec through a RecordedProbe and compares each
module's tables with the 'discovery' section, the way LibreNMS's
OSModulesTest does (exact match after casting integral floats to int).

A module lapsemon does not implement yet is not run; its expected rows all
count as missing, so the score is honest from the first run and each engine
change shows as a gain.

Per module the report gives: fixtures matching exactly (the upstream pass
criterion), rows matching exactly, rows found by their key columns, field
accuracy over the rows found, and extra rows; then which fields miss most and
which OSes have the most missing rows.

    python tools/golden_discover.py ../librenms
    python tools/golden_discover.py ../librenms --symbols ../compiled_mibs/symbols.db -o golden_discover.md --json gd.json
    python tools/golden_discover.py ../librenms --only arista_eos,junos --modules os
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lapsemon.defs import DefinitionStore  # noqa: E402
from lapsemon.discover import IMPLEMENTED, SCORED_MODULES, discover  # noqa: E402
from lapsemon.recorded import RecordedProbe  # noqa: E402
from lapsemon.ports import Ports  # noqa: E402
from lapsemon.sensors import ported_row  # noqa: E402

# Columns that identify a row within its table, for matching rows that differ.
ROW_KEYS = {
    "devices": (),
    "sensors": ("sensor_class", "sensor_type", "sensor_index"),
    "state_indexes": ("state_name", "state_value"),
    "processors": ("processor_type", "processor_index"),
    "mempools": ("mempool_type", "mempool_index"),
    "storage": ("type", "storage_index"),
}


# Rows lapsemon can produce, per module: (table, predicate(os, row)). Other rows
# need PHP code that is not ported.
SCOPES = {"sensors": ("sensors", ported_row, "sensor_source yaml, entity-sensor where the OS does not "
                                             "override it in PHP (the Cisco family is ported), cisco-*")}


def extract_variant(stem: str, os_names: set) -> tuple:
    """ModuleTestHelper::extractVariant: 'os_variant' -> (os, variant) unless the whole stem is an OS."""
    if "_" not in stem or stem in os_names:
        return stem, ""
    os_name, variant = stem.rsplit("_", 1)
    return os_name, variant


def cast(v):
    """Number::cast on floats: json stores 43.0 as 43."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: cast(x) for k, x in v.items()}
    if isinstance(v, list):
        return [cast(x) for x in v]
    return v


def row_key(table: str, row: dict, pos: int) -> tuple:
    cols = ROW_KEYS.get(table)
    if not cols:
        return (pos,)
    return tuple(str(row.get(c)) for c in cols)


def compare_table(table: str, expected: list, actual: list, field_miss: Counter,
                  scope: "tuple | None" = None, os_name: str = "") -> dict:
    exp = {row_key(table, r, i): r for i, r in enumerate(expected)}
    act = {row_key(table, r, i): r for i, r in enumerate(actual)}
    found = exact = fields = fields_ok = in_scope = in_scope_exact = 0
    for k, e in exp.items():
        a = act.get(k)
        scoped = scope is not None and scope[0] == table and scope[1](os_name, e)
        in_scope += scoped
        if a is None:
            continue
        found += 1
        exact += e == a
        in_scope_exact += scoped and e == a
        for col, ev in e.items():
            fields += 1
            if col in a and a[col] == ev:
                fields_ok += 1
            else:
                field_miss[(table, col)] += 1
    return {"expected": len(expected), "found": found, "exact": exact,
            "fields": fields, "fields_ok": fields_ok, "extra": len(set(act) - set(exp)),
            "in_scope": in_scope, "in_scope_exact": in_scope_exact}


def main() -> int:
    p = argparse.ArgumentParser(description="Golden discovery against LibreNMS recordings and tests/data")
    p.add_argument("librenms", help="LibreNMS checkout (needs tests/snmpsim and tests/data)")
    p.add_argument("--symbols", help="symbols.db from lnmsc --index (resolves MIB::name references)")
    p.add_argument("--defs", help="definitions to test (default: bundled)")
    p.add_argument("--modules", help=f"comma-separated modules to score (default: {','.join(SCORED_MODULES)})")
    p.add_argument("--only", help="comma-separated fixture stems or OS names to run")
    p.add_argument("-o", "--out", default="golden_discover.md", help="markdown report")
    p.add_argument("--json", help="also write per-fixture, per-module results as JSON")
    args = p.parse_args()

    root = Path(args.librenms)
    simdir, datadir = root / "tests" / "snmpsim", root / "tests" / "data"
    for d in (simdir, datadir):
        if not d.is_dir():
            print(f"ERROR: {d} not found. Sparse checkout: git -C librenms sparse-checkout add tests/snmpsim tests/data")
            return 2

    modules = [m.strip() for m in args.modules.split(",")] if args.modules else list(SCORED_MODULES)
    unknown = [m for m in modules if m not in SCORED_MODULES]
    if unknown:
        print(f"ERROR: not a scored module: {', '.join(unknown)} (scored: {', '.join(SCORED_MODULES)})")
        return 2
    run_modules = [m for m in modules if m in IMPLEMENTED]

    store = DefinitionStore.load(args.defs) if args.defs else DefinitionStore.load()
    symbols = None
    if args.symbols:
        from lapsemon.symbols import SymbolIndex
        symbols = SymbolIndex(args.symbols)
    os_names = set(store.os)

    fixtures = []          # (stem, os, data with only the scored modules' discovery sections)
    no_recording = []
    for f in sorted(datadir.glob("*.json")):
        stem = f.stem
        os_name, _ = extract_variant(stem, os_names)
        if args.only:
            wanted = {w.strip() for w in args.only.split(",")}
            if stem not in wanted and os_name not in wanted:
                continue
        data = json.loads(f.read_text(encoding="utf-8"))
        exp = {m: data[m]["discovery"] for m in modules
               if isinstance(data.get(m), dict) and isinstance(data[m].get("discovery"), dict)}
        # the ports the fixture's ports module stored: other modules match interfaces against them
        stored = ((data.get("ports") or {}).get("discovery") or {}).get("ports") or []
        # and the transceivers the transceivers module stored (their entity indexes)
        trx = ((data.get("transceivers") or {}).get("discovery") or {}).get("transceivers") or []
        exp_ports = Ports.from_rows(stored, [t.get("index") for t in trx if isinstance(t, dict)])
        if not exp:
            continue
        if not (simdir / f"{stem}.snmprec").is_file():
            no_recording.append(stem)
            continue
        fixtures.append((stem, os_name, exp, exp_ports))

    per_module = {m: {"fixtures": 0, "fixtures_exact": 0, "expected": 0, "found": 0, "exact": 0,
                      "fields": 0, "fields_ok": 0, "extra": 0, "errors": 0, "in_scope": 0,
                      "in_scope_exact": 0} for m in modules}
    field_miss = {m: Counter() for m in modules}
    missing_by_os = {m: Counter() for m in modules}
    detect_wrong = []
    results, t0, last = [], time.monotonic(), 0.0

    for i, (stem, os_name, expected, exp_ports) in enumerate(fixtures, 1):
        probe = RecordedProbe.from_file(simdir / f"{stem}.snmprec", symbols)
        err = ""
        try:
            got = discover(probe, store, [m for m in run_modules if m in expected], ports=exp_ports)
            detected = got.os_name
        except Exception as exc:            # a crash is a result, not the end of the run
            got, detected, err = {}, "<error>", f"{type(exc).__name__}: {exc}"
        try:   # the OS the fixture expects, else the one its name gives
            want_os = expected["os"]["devices"][0]["os"] or os_name
        except (KeyError, IndexError, TypeError):
            want_os = os_name
        if detected != want_os:
            detect_wrong.append((stem, want_os, detected))
        rec = {"fixture": stem, "os": os_name, "detected": detected, "error": err, "modules": {}}
        for m, exp_tables in expected.items():
            pm = per_module[m]
            pm["fixtures"] += 1
            exp_tables = cast(exp_tables)
            implemented = m in IMPLEMENTED
            act_tables = cast(got.get(m)) if implemented and m in got else None
            if implemented and err:
                pm["errors"] += 1
            if act_tables == exp_tables:
                pm["fixtures_exact"] += 1
            stats = {"implemented": implemented, "exact": act_tables == exp_tables, "tables": {}}
            for table, rows in exp_tables.items():
                if not isinstance(rows, list):
                    continue
                t = compare_table(table, rows, (act_tables or {}).get(table) or [], field_miss[m],
                                  SCOPES.get(m), want_os)
                stats["tables"][table] = t
                for k in ("expected", "found", "exact", "fields", "fields_ok", "extra", "in_scope",
                          "in_scope_exact"):
                    pm[k] += t[k]
                missing_by_os[m][os_name] += t["expected"] - t["exact"]
            rec["modules"][m] = stats
        results.append(rec)

        now = time.monotonic()
        if now - last >= 2 or i == len(fixtures):
            last = now
            el = now - t0
            eta = el / i * (len(fixtures) - i)
            print(f"[discover] {i}/{len(fixtures)} {i / len(fixtures) * 100:5.1f}%  "
                  f"elapsed {el:5.1f}s  eta {eta:5.1f}s", flush=True)

    def pct(a: int, b: int) -> str:
        return f"{a / b * 100:.1f}%" if b else "-"

    lines = [
        "# Discovery against LibreNMS recordings", "",
        f"Recordings and expected data: `{root}`  ",
        f"Definitions: {store.source}  ",
        f"Symbol index: {args.symbols or 'none (MIB::name references cannot resolve)'}  ",
        f"Fixtures: {len(fixtures):,} with discovery data for {', '.join(modules)}; "
        f"{len(no_recording)} skipped for lack of a recording", "",
        "Rows exact is the score; a fixture passes upstream only when the whole module matches. "
        "Field accuracy counts only rows found by their key columns.", "",
        "| Module | Implemented | Fixtures exact | Rows expected | Rows exact | Rows found by key | "
        "Field accuracy | Extra rows | Errors | In scope: rows exact |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in modules:
        s = per_module[m]
        lines.append(
            f"| {m} | {'yes' if m in IMPLEMENTED else 'no'} | "
            f"{s['fixtures_exact']:,}/{s['fixtures']:,} ({pct(s['fixtures_exact'], s['fixtures'])}) | "
            f"{s['expected']:,} | {s['exact']:,} ({pct(s['exact'], s['expected'])}) | "
            f"{s['found']:,} ({pct(s['found'], s['expected'])}) | {pct(s['fields_ok'], s['fields'])} | "
            f"{s['extra']:,} | {s['errors']} | "
            + (f"{s['in_scope_exact']:,}/{s['in_scope']:,} ({pct(s['in_scope_exact'], s['in_scope'])}) |"
               if m in SCOPES else "- |"))
    lines += ["", "In scope: " + "; ".join(f"{m}: {desc}" for m, (_, _, desc) in SCOPES.items())
              + ". Other rows come from PHP code upstream that is not ported."]
    lines += ["", f"Detected OS differs from the fixture's OS: {len(detect_wrong)} fixtures"
              f"{'' if args.symbols else ' (snmpget/snmpwalk detection rules need --symbols)'}."]

    for m in modules:
        if m not in IMPLEMENTED:
            continue
        lines += ["", f"## {m}: fields that miss most", "", "| Table | Column | Rows wrong |", "|---|---|---:|"]
        for (table, col), n in field_miss[m].most_common(15):
            lines.append(f"| {table} | {col} | {n:,} |")
    lines += ["", "## Rows not matched, by OS (top 15 per module)", ""]
    for m in modules:
        top = [f"{o} {n:,}" for o, n in missing_by_os[m].most_common(15) if n]
        lines.append(f"- **{m}:** {', '.join(top) if top else 'none'}")
    if detect_wrong:
        lines += ["", "## Detected OS differs", "", "| Fixture | Expected | Detected |", "|---|---|---|"]
        for stem, e, g in detect_wrong[:200]:
            lines.append(f"| {stem} | {e} | {g} |")
    if no_recording:
        lines += ["", f"## Fixtures without a recording ({len(no_recording)})", "", ", ".join(no_recording)]
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")

    print()
    for m in modules:
        s = per_module[m]
        tag = "" if m in IMPLEMENTED else "  (not implemented)"
        scope = (f"  in scope {s['in_scope_exact']:,}/{s['in_scope']:,} {pct(s['in_scope_exact'], s['in_scope'])}"
                 if m in SCOPES and m in IMPLEMENTED else "")
        print(f"{m:<11} rows exact {s['exact']:>7,}/{s['expected']:<7,} {pct(s['exact'], s['expected']):>6}  "
              f"fixtures exact {s['fixtures_exact']:,}/{s['fixtures']:,}{tag}{scope}")
    print(f"Report: {Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
