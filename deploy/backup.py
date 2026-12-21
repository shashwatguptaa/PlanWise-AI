"""Make and verify a consistent SQLite copy. Never replace an existing file."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def copy_database(source: Path, target: Path):
    if not source.is_file():
        raise FileNotFoundError(source)
    target.touch(exist_ok=False, mode=0o600)
    with (
        closing(
            sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db,
        closing(sqlite3.connect(target)) as dest,
    ):
        db.backup(dest)
        if dest.execute("pragma integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Integrity check failed")
        dest.execute("SELECT id FROM user_tasks LIMIT 1")
        if dest.execute("pragma foreign_key_check").fetchone():
            raise ValueError("Foreign key check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path)
    parser.add_argument("--source", type=Path, default=Path("/data/planwise.db"))
    args = parser.parse_args()
    copy_database(args.source, args.target)
    print("Verified", args.target)
