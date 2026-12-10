#!/usr/bin/env python3
"""
mysql2sqlite.py - port selected tables from the LibreNMS MySQL schema dump
(database/schema/mysql-schema.sql) to a SQLite schema.

Usage:
    python3 mysql2sqlite.py librenms/database/schema/mysql-schema.sql -o state_schema.sql
    python3 mysql2sqlite.py mysql-schema.sql -o state_schema.sql --tables devices,ports,sensors
    python3 mysql2sqlite.py mysql-schema.sql --list

Mapping:
    *int                      -> INTEGER   (AUTO_INCREMENT pk -> INTEGER PRIMARY KEY)
    varchar/char/*text        -> TEXT
    enum('a','b')             -> TEXT + CHECK (col IN ('a','b'))
    double/float              -> REAL
    decimal                   -> NUMERIC
    timestamp/datetime/date   -> TEXT (ISO-8601 UTC, DEFAULT CURRENT_TIMESTAMP kept)
    *blob/varbinary           -> BLOB
    KEY / UNIQUE KEY          -> CREATE [UNIQUE] INDEX (names made database-unique)
    FOREIGN KEY               -> kept as written (needs PRAGMA foreign_keys=ON)
    ON UPDATE current_timestamp() is dropped: the writer sets those columns.
"""

import argparse
import re
import sys
from pathlib import Path

# Core network-monitoring set. Laravel plumbing, users/permissions, billing,
# applications, custom maps and vendor one-offs are left out.
DEFAULT_TABLES = [
    # inventory
    "locations", "devices", "devices_attribs", "device_groups", "device_group_device",
    "device_relationships", "device_outages", "availability", "entPhysical", "transceivers",
    # interfaces and L2
    "ports", "ports_statistics", "ports_stack", "vlans", "ports_vlans", "ports_fdb", "links",
    # addressing and L3
    "vrfs", "ipv4_networks", "ipv4_addresses", "ipv6_networks", "ipv6_addresses",
    "ipv4_mac", "ipv6_nd", "route",
    # health
    "sensors", "state_indexes", "state_translations", "sensors_to_state_indexes",
    "processors", "mempools", "storage",
    # routing protocols
    "bgpPeers", "bgpPeers_cbgp", "ospf_instances", "ospf_areas", "ospf_ports", "ospf_nbrs",
    "isis_adjacencies",
    # events and alerting
    "eventlog", "alert_rules", "alerts", "alert_log", "alert_templates", "alert_template_map",
    "alert_transports", "alert_transport_map", "alert_device_map", "alert_group_map",
    "alert_location_map", "alert_schedule", "alert_schedulables",
    # reference data
    "pdb_ix", "pdb_ix_peers", "vendor_ouis",
]

INT_TYPES = {"tinyint", "smallint", "mediumint", "int", "integer", "bigint"}
TEXT_TYPES = {"varchar", "char", "text", "tinytext", "mediumtext", "longtext"}
REAL_TYPES = {"double", "float"}
TIME_TYPES = {"timestamp", "datetime", "date", "time"}
BLOB_TYPES = {"blob", "tinyblob", "mediumblob", "longblob", "varbinary", "binary"}

COL_RE = re.compile(r"^\s+`(?P<name>[^`]+)`\s+(?P<type>[a-zA-Z]+)(?P<args>\((?:[^()']|'[^']*')*\))?(?P<rest>.*?),?\s*$")
PK_RE = re.compile(r"^\s+PRIMARY KEY \((?P<cols>.+)\),?\s*$")
KEY_RE = re.compile(r"^\s+(?P<uniq>UNIQUE )?KEY `(?P<name>[^`]+)` \((?P<cols>.+)\),?\s*$")
FK_RE = re.compile(
    r"^\s+CONSTRAINT `[^`]+` FOREIGN KEY \((?P<cols>[^)]+)\) REFERENCES `(?P<ref>[^`]+)` \((?P<refcols>[^)]+)\)(?P<actions>.*?),?\s*$"
)


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def split_cols(cols: str) -> list:
    """`a`,`b`(50) -> ['a', 'b'] (index prefix lengths are dropped)."""
    return re.findall(r"`([^`]+)`", cols)


def parse_tables(sql: str) -> dict:
    tables = {}
    current = None
    for line in sql.splitlines():
        m = re.match(r"^CREATE TABLE `([^`]+)` \($", line)
        if m:
            current = {"name": m.group(1), "cols": [], "pk": None, "keys": [], "fks": []}
            continue
        if current is None:
            continue
        if line.startswith(")"):
            tables[current["name"]] = current
            current = None
            continue
        m = PK_RE.match(line)
        if m:
            current["pk"] = split_cols(m.group("cols"))
            continue
        m = KEY_RE.match(line)
        if m:
            current["keys"].append((bool(m.group("uniq")), m.group("name"), split_cols(m.group("cols"))))
            continue
        m = FK_RE.match(line)
        if m:
            current["fks"].append(
                (split_cols(m.group("cols")), m.group("ref"), split_cols(m.group("refcols")), m.group("actions").strip())
            )
            continue
        m = COL_RE.match(line)
        if m:
            current["cols"].append(m.groupdict())
            continue
        if line.strip():
            raise SystemExit(f"unparsed line in table {current['name']}: {line!r}")
    return tables


def convert_column(col: dict, sole_pk: bool) -> tuple:
    """Return (ddl_fragment, had_on_update)."""
    name, mtype = col["name"], col["type"].lower()
    args, rest = col["args"] or "", col["rest"] or ""
    check = ""

    if mtype in INT_TYPES:
        stype = "INTEGER"
    elif mtype in TEXT_TYPES:
        stype = "TEXT"
    elif mtype == "enum":
        stype = "TEXT"
        check = f" CHECK ({q(name)} IN {args})"
    elif mtype in REAL_TYPES:
        stype = "REAL"
    elif mtype == "decimal":
        stype = "NUMERIC"
    elif mtype in TIME_TYPES:
        stype = "TEXT"
    elif mtype in BLOB_TYPES:
        stype = "BLOB"
    else:
        raise SystemExit(f"unmapped MySQL type {mtype!r} on column {name!r}")

    on_update = bool(re.search(r"ON UPDATE current_timestamp\(\)", rest, re.I))
    auto_inc = "AUTO_INCREMENT" in rest

    rest = re.sub(r"\s+ON UPDATE current_timestamp\(\)", "", rest, flags=re.I)
    rest = re.sub(r"\s+unsigned\b", "", rest)
    rest = re.sub(r"\s+zerofill\b", "", rest)
    rest = re.sub(r"\s+CHARACTER SET \w+", "", rest)
    rest = re.sub(r"\s+COLLATE \w+", "", rest)
    rest = re.sub(r"\s+COMMENT '(?:[^']|'')*'", "", rest)
    rest = re.sub(r"\s+AUTO_INCREMENT", "", rest)
    rest = re.sub(r"current_timestamp\(\)", "CURRENT_TIMESTAMP", rest, flags=re.I)
    rest = rest.strip()

    if sole_pk and auto_inc:
        # rowid alias; NOT NULL is implied
        rest = re.sub(r"\bNOT NULL\b", "", rest).strip()
        return f"{q(name)} INTEGER PRIMARY KEY" + (f" {rest}" if rest else ""), on_update

    return f"{q(name)} {stype}" + (f" {rest}" if rest else "") + check, on_update


def convert_table(t: dict, selected: set) -> tuple:
    name = t["name"]
    pk = t["pk"] or []
    auto_cols = {c["name"] for c in t["cols"] if "AUTO_INCREMENT" in (c["rest"] or "")}
    inline_pk = len(pk) == 1 and pk[0] in auto_cols

    lines, touched = [], []
    for col in t["cols"]:
        frag, on_update = convert_column(col, inline_pk and col["name"] == pk[0])
        lines.append("  " + frag)
        if on_update:
            touched.append(col["name"])

    if pk and not inline_pk:
        lines.append("  PRIMARY KEY (" + ", ".join(q(c) for c in pk) + ")")

    for cols, ref, refcols, actions in t["fks"]:
        if ref not in selected:
            raise SystemExit(f"table {name} has a foreign key to {ref}, which is not selected; add it to --tables")
        frag = f"  FOREIGN KEY ({', '.join(q(c) for c in cols)}) REFERENCES {q(ref)} ({', '.join(q(c) for c in refcols)})"
        if actions:
            frag += " " + actions
        lines.append(frag)

    out = [f"CREATE TABLE IF NOT EXISTS {q(name)} (", ",\n".join(lines), ");"]

    for uniq, kname, cols in t["keys"]:
        ix = kname if kname.lower().startswith(name.lower()) else f"{name}_{kname}"
        ix = "ix_" + ix
        out.append(
            f"CREATE {'UNIQUE ' if uniq else ''}INDEX IF NOT EXISTS {q(ix)} ON {q(name)} ({', '.join(q(c) for c in cols)});"
        )
    return "\n".join(out), touched


def main() -> int:
    ap = argparse.ArgumentParser(description="Port LibreNMS MySQL tables to a SQLite schema")
    ap.add_argument("source", type=Path, help="path to database/schema/mysql-schema.sql")
    ap.add_argument("-o", "--output", type=Path, help="output .sql file (default: stdout)")
    ap.add_argument("--tables", help="comma-separated table list (default: built-in core set)")
    ap.add_argument("--all", action="store_true", help="convert every table in the dump")
    ap.add_argument("--list", action="store_true", help="list tables in the dump and exit")
    ap.add_argument("--source-ref", default="", help="commit or version string recorded in the header")
    args = ap.parse_args()

    tables = parse_tables(args.source.read_text(encoding="utf-8"))

    if args.list:
        for name in tables:
            print(f"{'*' if name in DEFAULT_TABLES else ' '} {name}  ({len(tables[name]['cols'])} cols)")
        return 0

    if args.all:
        wanted = list(tables)
    elif args.tables:
        wanted = [t.strip() for t in args.tables.split(",") if t.strip()]
    else:
        wanted = DEFAULT_TABLES

    missing = [t for t in wanted if t not in tables]
    if missing:
        raise SystemExit("not in the dump (renamed or removed upstream?): " + ", ".join(missing))

    selected = set(wanted)
    # parents before children so the file reads top-down; SQLite itself does not care
    ordered, seen = [], set()

    def visit(name):
        if name in seen:
            return
        seen.add(name)
        for _, ref, _, _ in tables[name]["fks"]:
            if ref in selected and ref != name:
                visit(ref)
        ordered.append(name)

    for name in wanted:
        visit(name)

    body, touched_all = [], {}
    for name in ordered:
        ddl, touched = convert_table(tables[name], selected)
        body.append(ddl)
        if touched:
            touched_all[name] = touched

    header = [
        "-- state.db schema: ported from the LibreNMS MySQL schema by mysql2sqlite.py",
        "-- Source: librenms/database/schema/mysql-schema.sql" + (f" @ {args.source_ref}" if args.source_ref else ""),
        "-- LibreNMS is GPL-3.0-or-later; this derived schema carries the same license.",
        f"-- Tables: {len(ordered)}",
        "--",
        "-- Per connection: PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;",
        "-- Timestamps are TEXT, ISO-8601 UTC (CURRENT_TIMESTAMP format).",
        "--",
        "-- MySQL ON UPDATE current_timestamp() was dropped. The writer must set these on update:",
    ]
    for name, cols in touched_all.items():
        header.append(f"--   {name}: {', '.join(cols)}")
    header += ["", "PRAGMA journal_mode=WAL;", "PRAGMA synchronous=NORMAL;", ""]

    text = "\n".join(header) + "\n" + "\n\n".join(body) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"wrote {args.output}: {len(ordered)} tables", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
