"""lapsemon command line."""

from __future__ import annotations

import argparse
import json
import sys
import time

from lapsemon import __version__, db
from lapsemon.defs import DefinitionStore


def _cmd_init(args: argparse.Namespace) -> int:
    state, metrics = db.init_all(args.data_dir)
    for path in (state, metrics):
        conn = db.connect(path, readonly=True)
        try:
            print(f"{path}: {len(db.table_names(conn))} tables")
        finally:
            conn.close()
    return 0


def _cmd_maint(args: argparse.Namespace) -> int:
    conn = db.connect(f"{args.data_dir}/{db.METRICS_DB}")
    try:
        result = db.run_maintenance(conn, raw_keep=args.raw_days * db.DAY, hour_keep=args.hour_days * db.DAY)
    finally:
        conn.close()
    print(json.dumps(result))
    return 0


def _cmd_defs(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    store = DefinitionStore.load(args.definitions)
    elapsed = time.perf_counter() - t0

    if args.defs_cmd == "stats":
        out = store.stats()
        out["load_seconds"] = round(elapsed, 2)
        print(json.dumps(out, indent=2))
    elif args.defs_cmd == "validate":
        problems = store.validate()
        for p in problems:
            print(p)
        print(f"{len(problems)} problem(s) across {len(store.os)} OS definitions", file=sys.stderr)
        return 1 if problems else 0
    elif args.defs_cmd == "detect":
        name = store.detect(args.sysdescr, args.sysobjectid)
        od = store.os.get(name)
        print(f"{name}\t{od.text if od else ''}\tdiscovery={'yes' if store.has_discovery(name) else 'no'}")
    elif args.defs_cmd == "show":
        if args.os not in store.os:
            print(f"unknown os: {args.os}", file=sys.stderr)
            return 2
        od = store.get(args.os)
        disc = store.discovery(args.os)
        print(f"{od.name}: {od.text}  type={od.type} group={od.group} mib_dir={od.mib_dir} slow_detect={od.slow}")
        if disc.os_fields:
            print("os fields:", json.dumps(disc.os_fields))
        print("tables walked:")
        for t in disc.tables():
            print("  ", t)
        for item in disc.items():
            cls = f"{item.module}.{item.sensor_class}" if item.sensor_class else item.module
            print(f"{cls:28} {str(item.get('value') or item.get('oid')):52} num_oid={item.get('num_oid')}")
    elif args.defs_cmd == "symbols":
        for sym in store.discovery(args.os).symbols():
            print(sym)
    elif args.defs_cmd == "cache":
        store.dump_cache(args.output)
        print(f"wrote {args.output}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="lapsemon", description="Single-server network monitoring on LibreNMS definitions")
    ap.add_argument("--version", action="version", version=f"lapsemon {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create state.db and metrics.db")
    p.add_argument("--data-dir", default="data")
    p.set_defaults(func=_cmd_init)

    p = sub.add_parser("maint", help="roll up and prune metrics.db")
    p.add_argument("--data-dir", default="data")
    p.add_argument("--raw-days", type=int, default=7, help="days of raw samples to keep")
    p.add_argument("--hour-days", type=int, default=90, help="days of 1h rollups to keep")
    p.set_defaults(func=_cmd_maint)

    p = sub.add_parser("defs", help="query the OS definitions")
    p.add_argument("--definitions", default=None, help="checkout, definitions dir or cache .json (default: bundled)")
    dsub = p.add_subparsers(dest="defs_cmd", required=True)
    dsub.add_parser("stats")
    dsub.add_parser("validate")
    d = dsub.add_parser("detect")
    d.add_argument("--sysdescr", default="")
    d.add_argument("--sysobjectid", default="")
    s = dsub.add_parser("show")
    s.add_argument("os")
    y = dsub.add_parser("symbols")
    y.add_argument("os")
    c = dsub.add_parser("cache")
    c.add_argument("output")
    p.set_defaults(func=_cmd_defs)
    return ap


def main(argv: "list | None" = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
