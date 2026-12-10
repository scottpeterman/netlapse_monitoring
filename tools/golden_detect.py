#!/usr/bin/env python3
"""
OS detection against LibreNMS's own SNMP recordings.

Mirrors LibreNMS tests/Unit/OSDiscoveryTest: every tests/snmpsim/*.snmprec
without '@' in its name is assigned to the OS whose name it starts with
('arista_eos_7280r' -> arista_eos), detected with lapsemon.defs through a
RecordedProbe, and compared. A symbols.db (lnmsc --index) lets snmpget /
snmpwalk rules that name MIB objects resolve; without one those rules can
only match numeric OIDs.

    python tools/golden_detect.py ../librenms
    python tools/golden_detect.py ../librenms --symbols ../compiled_mibs/symbols.db -o golden_detect.md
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
from lapsemon.recorded import RecordedProbe  # noqa: E402

EXCLUDED_OS = {"default", "generic", "ping"}
EXCLUDED_FILES = {"snmpquerymock_regression", "snmprec_regression"}


def expected_os(stem: str, os_names: list) -> str | None:
    """LibreNMS osProvider rule: file == os or starts with 'os_'. Longest name wins."""
    best = None
    for os_name in os_names:
        if stem == os_name or stem.startswith(os_name + "_"):
            if best is None or len(os_name) > len(best):
                best = os_name
    return best


def main() -> int:
    p = argparse.ArgumentParser(description="Golden OS detection against LibreNMS snmprec files")
    p.add_argument("librenms", help="LibreNMS checkout (needs tests/snmpsim)")
    p.add_argument("--symbols", help="symbols.db from lnmsc --index (resolves MIB::name rules)")
    p.add_argument("--defs", help="definitions to test (default: bundled)")
    p.add_argument("-o", "--out", default="golden_detect.md", help="markdown report")
    p.add_argument("--json", help="also write per-file results as JSON")
    p.add_argument("--only", help="comma-separated file stems or OS names to run")
    args = p.parse_args()

    simdir = Path(args.librenms) / "tests" / "snmpsim"
    if not simdir.is_dir():
        print(f"ERROR: {simdir} not found. Sparse checkout: git -C librenms sparse-checkout add tests/snmpsim")
        return 2

    store = DefinitionStore.load(args.defs) if args.defs else DefinitionStore.load()
    symbols = None
    if args.symbols:
        from lapsemon.symbols import SymbolIndex
        symbols = SymbolIndex(args.symbols)

    os_names = sorted(n for n in store.os if n not in EXCLUDED_OS)
    files = sorted(f for f in simdir.glob("*.snmprec")
                   if "@" not in f.stem and f.stem not in EXCLUDED_FILES)
    if args.only:
        wanted = {w.strip() for w in args.only.split(",")}
        files = [f for f in files if f.stem in wanted or expected_os(f.stem, os_names) in wanted]

    results, t0, last = [], time.monotonic(), 0.0
    for i, f in enumerate(files, 1):
        exp = expected_os(f.stem, os_names)
        probe = RecordedProbe.from_file(f, symbols)
        descr, oid = probe.sys_descr(), probe.sys_object_id()
        try:
            got = store.detect(descr, oid, probe=probe)
            err = ""
        except Exception as exc:     # a crash is a result, not the end of the run
            got, err = "<error>", f"{type(exc).__name__}: {exc}"
        results.append({"file": f.stem, "expected": exp, "got": got, "ok": got == exp,
                        "sysObjectID": oid, "sysDescr": descr[:160], "error": err,
                        "unresolved": sorted(set(probe.unresolved))})
        now = time.monotonic()
        if now - last >= 2 or i == len(files):
            last = now
            el = now - t0
            ok = sum(r["ok"] for r in results)
            eta = el / i * (len(files) - i)
            print(f"[detect] {i}/{len(files)} {i / len(files) * 100:5.1f}%  pass {ok}  "
                  f"elapsed {el:5.1f}s  eta {eta:5.1f}s", flush=True)

    total = len(results)
    passed = sum(r["ok"] for r in results)
    fails = [r for r in results if not r["ok"]]
    no_os = [r for r in fails if r["expected"] is None]
    with_unres = [r for r in fails if r["unresolved"]]
    os_tested = {r["expected"] for r in results if r["expected"]}
    os_without = sorted(set(os_names) - os_tested)
    confusion = Counter((r["expected"], r["got"]) for r in fails)

    lines = [
        "# OS detection against LibreNMS recordings", "",
        f"Recordings: `{simdir}`  ",
        f"Definitions: {store.source}  ",
        f"Symbol index: {args.symbols or 'none (MIB::name rules cannot resolve)'}", "",
        "| | |", "|---|---|",
        f"| Recordings tested | {total:,} |",
        f"| Detected as expected | {passed:,} ({passed / max(1, total) * 100:.2f}%) |",
        f"| Wrong OS | {len(fails) - len(no_os):,} |",
        f"| No matching OS for the file name | {len(no_os)} |",
        f"| Failures that asked for MIB names the probe could not resolve | {len(with_unres)} |",
        f"| OSes with at least one recording | {len(os_tested)} of {len(os_names)} |",
        "", "## Wrong OS, grouped", "",
        "| Expected | Got | Files |", "|---|---|---:|",
    ]
    for (e, g), n in confusion.most_common():
        lines.append(f"| {e} | {g} | {n} |")
    lines += ["", "## Failures", "",
              "| File | Expected | Got | sysObjectID | Unresolved MIB names | sysDescr |",
              "|---|---|---|---|---|---|"]
    for r in fails:
        lines.append(f"| {r['file']} | {r['expected']} | {r['got']} | `{r['sysObjectID']}` | "
                     f"{', '.join(r['unresolved'][:3])} | "
                     f"{(r['error'] or r['sysDescr']).replace('|', '/')[:100]} |")
    if os_without:
        lines += ["", f"## OSes with no recording ({len(os_without)})", "",
                  ", ".join(os_without)]
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")

    print(f"\nDetected as expected: {passed:,}/{total:,} ({passed / max(1, total) * 100:.2f}%)")
    print(f"Report: {Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
