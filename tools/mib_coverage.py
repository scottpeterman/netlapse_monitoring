#!/usr/bin/env python3
"""
How many MIB::name references in the OS definitions resolve to an OID.

For every OS: collect each MIB::name its detection and discovery definitions
use, resolve it along that OS's LibreNMS MIB search path with
lapsemon.symbols, and classify what does not resolve. With the lnmsc
compilation_report.json alongside symbols.db, modules that are missing from
the index are traced to their compile failure.

    python tools/mib_coverage.py ../compiled_mibs/symbols.db
    python tools/mib_coverage.py ../compiled_mibs/symbols.db -o coverage.md --json coverage.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lapsemon.defs import DefinitionStore, _SYMBOL_RE  # noqa: E402
from lapsemon.symbols import SymbolIndex  # noqa: E402

STATUS_TEXT = {
    "ok": "resolved",
    "alias": "resolved via lnmsc rename",
    "outside_path": "module exists, not on the OS's MIB path",
    "no_symbol": "module found, symbol not defined in it",
    "compile_failed": "module failed to compile",
    "dep_failed": "module blocked by a failing dependency",
    "not_in_tree": "module not in the LibreNMS MIB tree",
}
RESOLVED = ("ok", "alias")


def refs_in(node, mib_dir=None, out=None):
    """(ref, rule mib_dir) for every MIB::name in a YAML tree."""
    out = [] if out is None else out
    if isinstance(node, str):
        out.extend((r, mib_dir) for r in _SYMBOL_RE.findall(node))
    elif isinstance(node, dict):
        local = node.get("mib_dir") if isinstance(node.get("mib_dir"), str) else mib_dir
        for v in node.values():
            refs_in(v, local, out)
    elif isinstance(node, (list, tuple)):
        for v in node:
            refs_in(v, mib_dir, out)
    return out


def load_compile_failures(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    out = {}
    for f in data.get("failures", []):
        if f["status"] == "failed":
            out.setdefault(f["module"], ("compile_failed",
                                         f"[{f.get('stage')}] {f.get('error', '')}"[:200]))
        else:
            b = (f.get("blockers") or [{}])[0]
            out.setdefault(f["module"], ("dep_failed",
                                         f"{b.get('module')}: [{b.get('stage')}] "
                                         f"{b.get('error', '')}"[:200]))
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="MIB reference coverage for the OS definitions")
    p.add_argument("symbols", help="symbols.db written by lnmsc --index")
    p.add_argument("--defs", help="definitions dir/checkout/cache (default: bundled)")
    p.add_argument("--compile-report", help="lnmsc compilation_report.json "
                   "(default: next to symbols.db)")
    p.add_argument("-o", "--out", default="mib_coverage.md", help="markdown report")
    p.add_argument("--json", help="also write the full result as JSON")
    args = p.parse_args()

    idx = SymbolIndex(args.symbols)
    store = DefinitionStore.load(args.defs) if args.defs else DefinitionStore.load()
    failures = load_compile_failures(Path(args.compile_report) if args.compile_report
                                     else Path(args.symbols).parent / "compilation_report.json")

    rows = []      # (os, ref, where, status, detail)
    for name, osdef in sorted(store.os.items()):
        refs = [(r, d, "detection") for r, d in refs_in(osdef.raw)]
        if store.has_discovery(name):
            refs += [(r, d, "discovery") for r, d in refs_in(store.discovery(name).raw)]
        seen = set()
        for ref, rule_dir, where in refs:
            if (ref, rule_dir) in seen:
                continue
            seen.add((ref, rule_dir))
            groups = idx.groups_for_os(osdef, [rule_dir] if rule_dir else [])
            exp = idx.explain(ref, groups)
            status, detail = exp.status, exp.detail
            if status == "no_module":
                module = ref.split("::", 1)[0]
                status, detail = failures.get(module, ("not_in_tree", detail))
            rows.append((name, ref, where, status, detail))

    total = len(rows)
    by_status = Counter(r[3] for r in rows)
    resolved = sum(by_status[s] for s in RESOLVED)
    distinct = {r[1] for r in rows}
    distinct_ok = {r[1] for r in rows if r[3] in RESOLVED}

    per_os = defaultdict(Counter)
    for r in rows:
        per_os[r[0]]["total"] += 1
        per_os[r[0]]["ok" if r[3] in RESOLVED else "bad"] += 1

    unresolved = defaultdict(lambda: {"os": set(), "status": "", "detail": ""})
    for os_name, ref, _, status, detail in rows:
        if status in RESOLVED:
            continue
        u = unresolved[ref]
        u["os"].add(os_name)
        u["status"], u["detail"] = status, detail

    by_module = defaultdict(lambda: {"refs": set(), "os": set(), "status": Counter(), "detail": ""})
    for ref, u in unresolved.items():
        m = by_module[ref.split("::", 1)[0]]
        m["refs"].add(ref)
        m["os"] |= u["os"]
        m["status"][u["status"]] += 1
        m["detail"] = m["detail"] or u["detail"]

    lines = [
        "# MIB reference coverage",
        "",
        f"Symbol index: `{args.symbols}` (lnmsc {idx.meta.get('lnmsc', '?')}, "
        f"{idx.meta.get('generated', '?')})  ",
        f"Definitions: {store.source}",
        "",
        "| | |",
        "|---|---|",
        f"| References (OS x MIB::name) | {total:,} |",
        f"| Resolved | {resolved:,} ({resolved / total * 100:.1f}%) |" if total else "| Resolved | 0 |",
        f"| Distinct MIB::name | {len(distinct):,}, {len(distinct_ok):,} resolve "
        f"({len(distinct_ok) / max(1, len(distinct)) * 100:.1f}%) |",
        f"| OSes with references | {len(per_os)} |",
        f"| OSes fully resolved | {sum(1 for c in per_os.values() if not c['bad'])} |",
        "",
        "## By outcome",
        "",
        "| Outcome | References |",
        "|---|---:|",
    ]
    for status, n in by_status.most_common():
        lines.append(f"| {STATUS_TEXT.get(status, status)} | {n:,} |")

    lines += ["", "## Unresolved, by module", "",
              "Fixing a module here fixes every reference listed against it.", "",
              "| Module | Refs | OSes | Why | Detail |", "|---|---:|---:|---|---|"]
    for mod, m in sorted(by_module.items(), key=lambda kv: (-len(kv[1]["os"]), kv[0])):
        why = ", ".join(STATUS_TEXT.get(s, s) for s, _ in m["status"].most_common())
        lines.append(f"| `{mod}` | {len(m['refs'])} | {len(m['os'])} | {why} | "
                     f"{m['detail'].replace('|', '/')} |")

    lines += ["", "## OSes with unresolved references", "",
              "| OS | References | Unresolved |", "|---|---:|---:|"]
    for os_name, c in sorted(per_os.items(), key=lambda kv: (-kv[1]["bad"], kv[0])):
        if c["bad"]:
            lines.append(f"| {os_name} | {c['total']} | {c['bad']} |")

    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps({
            "summary": {"references": total, "resolved": resolved,
                        "distinct": len(distinct), "distinct_resolved": len(distinct_ok),
                        "by_status": dict(by_status)},
            "rows": [dict(zip(("os", "ref", "where", "status", "detail"), r)) for r in rows],
        }, indent=1), encoding="utf-8")

    print(f"References: {total:,}  resolved {resolved:,} "
          f"({resolved / max(1, total) * 100:.1f}%)  distinct {len(distinct):,} "
          f"({len(distinct_ok) / max(1, len(distinct)) * 100:.1f}% resolve)")
    for status, n in by_status.most_common():
        print(f"  {STATUS_TEXT.get(status, status):45s} {n:6,}")
    print(f"Report: {Path(args.out).resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
