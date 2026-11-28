"""Small SQLite CLI used to demonstrate UASEF's delivery workflow."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys


SCHEMA_VERSION = 1


def schema_version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def migrate(db):
    db.execute("BEGIN IMMEDIATE")
    version = schema_version(db)
    if version == 0:
        db.execute("CREATE TABLE work_orders (id INTEGER PRIMARY KEY, title TEXT NOT NULL, assignee TEXT)")
        db.execute("PRAGMA user_version = 1")
    elif version != SCHEMA_VERSION:
        raise ValueError(f"Unsupported database schema {version}")
    return {"schema_version": SCHEMA_VERSION}


def required_text(value, label):
    value = value.strip()
    if not 1 <= len(value) <= 200:
        raise ValueError(f"{label} must be between 1 and 200 characters")
    return value


def order_id(value):
    try:
        identifier = int(value)
        if 1 <= identifier < 2**63:
            return identifier
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Expected a positive SQLite work order ID")


def order(db, order_id):
    row = db.execute("SELECT id, title, assignee FROM work_orders WHERE id=?", (order_id,)).fetchone()
    if row is None:
        raise ValueError(f"Work order {order_id} does not exist")
    return dict(row)


def execute(db, args):
    if args.action == "migrate":
        return migrate(db)
    if schema_version(db) != SCHEMA_VERSION:
        raise ValueError("Initialize a supported database with migrate first")
    if args.action == "create":
        title = required_text(args.title, "Title")
        created = db.execute("INSERT INTO work_orders (title) VALUES (?)", (title,))
        return order(db, created.lastrowid)
    if args.action == "assign":
        assignee = required_text(args.assignee, "Assignee")
        db.execute("UPDATE work_orders SET assignee=? WHERE id=?", (assignee, args.id))
    return order(db, args.id)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Manage local work orders")
    parser.add_argument("--database", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("migrate", help="Create or verify the database schema")
    actions.add_parser("create", help="Create an unassigned order").add_argument("title")
    assign = actions.add_parser("assign", help="Assign an order")
    assign.add_argument("id", type=order_id)
    assign.add_argument("assignee")
    actions.add_parser("show", help="Read a work order").add_argument("id", type=order_id)
    args = parser.parse_args(argv)

    try:
        path = args.database.resolve()
        mode = "rwc" if args.action == "migrate" else "rw"
        with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)) as db:
            db.row_factory = sqlite3.Row
            with db:
                result = execute(db, args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
