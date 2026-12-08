#!/usr/bin/env python3
"""Delete old measurement rows from the HomeWizard SQLite database.

Intended to be run independently (for example from cron). It reads the same
config.ini as home-wizard-interface.py and removes rows whose received_at
timestamp is older than the given number of days.

The database is owned by home-wizard-interface.py. This script never creates
or migrates it; if the database or measurement table is missing there is
nothing to clean up.
"""

import argparse
import configparser
import sqlite3
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("config.ini")
DELETE_BATCH_SIZE = 10_000


def load_db_path():
    config = configparser.ConfigParser(interpolation=None)
    if not config.read(CONFIG_PATH):
        raise SystemExit(f"config file not found: {CONFIG_PATH}")

    database = config["database"]
    db_dir = Path(database["directory"]).expanduser()
    if not db_dir.is_absolute():
        db_dir = CONFIG_PATH.parent / db_dir
    return db_dir / database["filename"]


def parse_args():
    parser = argparse.ArgumentParser(
        description="Delete measurement records older than N days (based on received_at)."
    )
    parser.add_argument(
        "days",
        type=int,
        help="delete records where received_at is older than now minus this many days",
    )
    args = parser.parse_args()
    if args.days < 0:
        parser.error("days must not be negative")
    return args


def main():
    args = parse_args()
    db_path = load_db_path()

    if not db_path.exists():
        print(f"database not found: {db_path}; nothing to delete")
        return

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout = 5000")

    try:
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'measurement'"
        ).fetchone()
        if not table_exists:
            print(f"table 'measurement' not found in {db_path}; nothing to delete")
            return

        cutoff = conn.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-' || ? || ' days')",
            (args.days,),
        ).fetchone()[0]

        deleted = 0
        while True:
            # Delete in batches so a large first cleanup doesn't hold a write
            # lock for a long time while the logger wants to insert.
            cursor = conn.execute(
                "DELETE FROM measurement WHERE id IN ("
                "SELECT id FROM measurement WHERE received_at < ? LIMIT ?"
                ")",
                (cutoff, DELETE_BATCH_SIZE),
            )
            conn.commit()
            deleted += cursor.rowcount
            if cursor.rowcount < DELETE_BATCH_SIZE:
                break

        print(f"database: {db_path}")
        print(f"cutoff (received_at <): {cutoff}")
        print(f"deleted rows: {deleted}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
