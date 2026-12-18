"""Wipe the demo table and reload the fictional scenario, with times relative to now.

    TABLE_NAME=<table> python -m wsh.reset --yes

Use before recording a video take or after testers have filled the table with junk.
It deletes EVERY item in the table, so it refuses to run without --yes.
"""
from __future__ import annotations

import argparse
import json

from .seed import seed


def reset(store, memory=None) -> dict:
    deleted = store.clear()  # also removes place names learned in DynamoDB
    if memory is not None:
        memory.clear()  # and in AgentCore Memory, so each demo take starts fresh
    ids = seed(store)
    return {"deleted_items": deleted, "seeded_issues": ids}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes", action="store_true", help="confirm deleting every item in the table")
    p.add_argument("--table", help="table name (default: TABLE_NAME env var)")
    args = p.parse_args(argv)
    if not args.yes:
        p.error("this deletes every item in the table; add --yes to confirm")

    from .memory import make_memory
    from .store import DynamoStore

    store = DynamoStore(args.table)
    print(json.dumps(reset(store, make_memory(store.table)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
