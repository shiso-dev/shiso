"""Compare the schema of two SHISO databases, for example one migrated by the old files and one by
the new ones.

Usage: compare_schema.py <first> <second> [--accepted <file.toml>]
Each database is a PostgreSQL connection string (`dbname=shiso_a host=... user=...`, or a URL); the
password comes from PGPASSWORD. What is compared: scripts/schema_snapshot.sql.

A difference is one line: `- ` only the first database has it, `+ ` only the second. The file of
accepted differences names each line with its reason; an entry that no longer occurs fails too:

    [[accepted]]
    difference = '''- index public.child.old_name: CREATE INDEX ...'''
    reason = "The table was renamed; the new files use its new name."
"""

import argparse
import sys
import tomllib
from pathlib import Path

import psycopg

SQL = Path(__file__).with_name("schema_snapshot.sql")


def snapshot(connection: psycopg.Connection) -> set[str]:
    # With no search path every name is written with its schema.
    connection.execute("SELECT set_config('search_path', '', true)")
    return {line for (line,) in connection.execute(SQL.read_text(encoding="utf-8"))}


def differences(first: set[str], second: set[str]) -> list[str]:
    lines = [(line, "- ") for line in first - second] + [(line, "+ ") for line in second - first]
    return [sign + line for line, sign in sorted(lines)]


def read_accepted(path: Path) -> set[str]:
    entries = tomllib.loads(path.read_text(encoding="utf-8")).get("accepted", [])
    for entry in entries:
        if not entry.get("reason", "").strip():
            raise SystemExit(f"{path}: no reason for: {entry.get('difference')}")
    return {entry["difference"] for entry in entries}


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare the schema of two SHISO databases.")
    parser.add_argument("first")
    parser.add_argument("second")
    parser.add_argument("--accepted", type=Path, help="TOML file of accepted differences")
    args = parser.parse_args()
    snapshots = []
    for conninfo in (args.first, args.second):
        with psycopg.connect(conninfo) as connection:
            snapshots.append(snapshot(connection))
    found = differences(*snapshots)
    accepted = read_accepted(args.accepted) if args.accepted else set()
    new = [line for line in found if line not in accepted]
    stale = sorted(accepted - set(found))
    for line in new:
        print(line)
    for line in stale:
        print(f"accepted, but no longer a difference: {line}")
    print(
        f"{len(snapshots[0])} and {len(snapshots[1])} lines: {len(found)} differences, "
        f"{len(found) - len(new)} accepted, {len(stale)} out of date"
    )
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main())
