"""Load the fictional demo scenario, with times relative to now so the handover window always fits.

Run against DynamoDB:  TABLE_NAME=... python -m wsh.seed
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Issue, Update


def seed(store, path: Path | None = None, now: datetime | None = None) -> dict[str, str]:
    path = path or Path(__file__).resolve().parent / "data" / "scenario.json"
    now = now or datetime.now(timezone.utc)
    rows = sorted(json.loads(path.read_text(encoding="utf-8"))["updates"], key=lambda r: -r["hours_ago"])
    issues: dict[str, Issue] = {}
    for r in rows:
        at = (now - timedelta(hours=r["hours_ago"])).isoformat(timespec="seconds")
        issue = issues.get(r["key"])
        if issue is None:
            issue = Issue(location_id=r["location_id"], category=r["category"], title=r["title"], created_at=at)
            issues[r["key"]] = issue
        u = Update(issue_id=issue.issue_id, kind="report", observation=r["observation"], author=r["author"],
                   created_at=at, action_taken=r.get("action_taken", ""), action_time=r.get("action_time", ""),
                   remaining_concern=r.get("remaining_concern", ""), status_after=r["status"])
        issue.status = r["status"]
        issue.report_count += 1
        issue.updated_at = at
        if u.action_taken:
            issue.last_action = u.action_taken
        issue.last_concern = u.remaining_concern
        store.add_update(u)
    for issue in issues.values():
        store.put_issue(issue)
    return {k: i.issue_id for k, i in issues.items()}


if __name__ == "__main__":
    from .store import DynamoStore

    print(json.dumps(seed(DynamoStore()), indent=2))
