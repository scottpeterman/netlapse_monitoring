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


def _find_symbols(path: "str | None") -> "str | None":
    import os
    for cand in (path, os.environ.get("LAPSEMON_SYMBOLS"), "compiled_mibs/symbols.db"):
        if cand and os.path.exists(cand):
            return cand
    return None


def _credentials(args: argparse.Namespace):
    import getpass
    import os
    from lapsemon.transport import SnmpCredentials
    if args.v3_user:
        auth = os.environ.get("LAPSEMON_AUTH_KEY") if args.auth_protocol else None
        priv = os.environ.get("LAPSEMON_PRIV_KEY") if args.priv_protocol else None
        if args.auth_protocol and not auth:
            auth = getpass.getpass("SNMPv3 auth passphrase: ")
        if args.priv_protocol and not priv:
            priv = getpass.getpass("SNMPv3 privacy passphrase: ")
        return SnmpCredentials.v3(args.v3_user, args.auth_protocol, auth, args.priv_protocol, priv)
    community = os.environ.get("LAPSEMON_COMMUNITY") or getpass.getpass("SNMP community: ")
    return SnmpCredentials.v1(community) if args.v1 else SnmpCredentials.v2c(community)


def _cmd_discover(args: argparse.Namespace) -> int:
    from lapsemon.discover import IMPLEMENTED, discover
    from lapsemon.snmp import Probe
    from lapsemon.transport import PysnmpTransport, SnmpConnectionError
    symbols_path = _find_symbols(args.symbols)
    symbols = None
    if symbols_path:
        from lapsemon.symbols import SymbolIndex
        symbols = SymbolIndex(symbols_path)
    else:
        print("warning: no symbols.db (--symbols or LAPSEMON_SYMBOLS); MIB names cannot resolve, "
              "so most sensors will be missing", file=sys.stderr)
    store = DefinitionStore.load(args.definitions)
    modules = [m.strip() for m in args.modules.split(",")] if args.modules else list(IMPLEMENTED)
    t0 = time.monotonic()
    with PysnmpTransport(args.host, _credentials(args), port=args.port, timeout=args.timeout,
                         retries=args.retries, max_repetitions=args.max_repetitions) as transport:
        probe = Probe(transport, symbols, name=args.host)
        try:
            result = discover(probe, store, modules)
        except SnmpConnectionError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        stats = dict(transport.stats)
    elapsed = time.monotonic() - t0
    out = {"host": args.host, "os": result.os_name, "elapsed_seconds": round(elapsed, 2),
           "snmp": stats, "modules": dict(result)}
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1, default=str)
    dev = (result.get("os") or {}).get("devices", [{}])[0]
    print(f"{args.host}: os={result.os_name} type={dev.get('type')} sysName={dev.get('sysName')}")
    print(f"  sysDescr: {(dev.get('sysDescr') or '')[:120]}")
    sensors = (result.get("sensors") or {}).get("sensors", [])
    if "sensors" in result:
        from collections import Counter
        by_src = Counter(s["sensor_source"] for s in sensors)
        print(f"  sensors: {len(sensors)} ({', '.join(f'{k} {v}' for k, v in by_src.items()) or 'none'})")
        fixups = {(f["sensor_class"], f["sensor_type"], f["sensor_index"]): f["threshold_fixup"]
                  for f in result["sensors"].get("lapsemon_fixups") or []}
        for s in sensors:
            cur = s["sensor_current"]
            if s["sensor_class"] == "state":
                label = next((t["state_descr"] for t in (result["sensors"].get("state_indexes") or [])
                              if t["state_name"] == s["state_name"] and t["state_value"] == cur), "")
                cur = f"{cur} {label}".strip()
            lim = "" if s["sensor_class"] == "state" else f"  [{s['sensor_limit_low']} .. {s['sensor_limit']}]"
            fix = fixups.get((s["sensor_class"], str(s["sensor_type"]), str(s["sensor_index"])))
            note = "" if not fix else ("  (device thresholds dropped: inconsistent)" if fix[0] == "dropped"
                                       else f"  (device thresholds rescaled x10^{fix[1]})")
            print(f"    {s['sensor_class']:<12} {str(s['sensor_descr'])[:48]:<48} {cur}{lim}{note}")
    print(f"  {stats['requests']} SNMP requests, {stats['varbinds']} varbinds, {elapsed:.1f}s"
          + (f"; JSON in {args.json}" if args.json else ""))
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

    p = sub.add_parser("discover", help="discover one live device over SNMP and print what was found",
                       description="Secrets come from LAPSEMON_COMMUNITY, LAPSEMON_AUTH_KEY and "
                                   "LAPSEMON_PRIV_KEY, or a prompt; never from the command line.")
    p.add_argument("host")
    p.add_argument("--port", type=int, default=161)
    p.add_argument("--v1", action="store_true", help="SNMPv1 (default v2c)")
    p.add_argument("--v3-user", help="SNMPv3 user name (selects v3)")
    p.add_argument("--auth-protocol", choices=["md5", "sha", "sha224", "sha256", "sha384", "sha512"])
    p.add_argument("--priv-protocol", choices=["des", "3des", "aes", "aes128", "aes192", "aes256",
                                               "aes192c", "aes256c"])
    p.add_argument("--timeout", type=float, default=2.0, help="seconds per request (default 2)")
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--max-repetitions", type=int, default=25, help="GETBULK size (default 25)")
    p.add_argument("--symbols", help="symbols.db (default: $LAPSEMON_SYMBOLS or compiled_mibs/symbols.db)")
    p.add_argument("--definitions", default=None, help="definitions (default: bundled)")
    p.add_argument("--modules", help="comma-separated modules (default: all implemented)")
    p.add_argument("--json", help="write the full result as JSON")
    p.set_defaults(func=_cmd_discover)
    return ap


def main(argv: "list | None" = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
