"""Storage for issues and their append-only history.

InMemoryStore runs tests and the offline demo; DynamoStore runs on AWS.
DynamoDB single table:
  PK=ISSUE#<id>  SK=META                      -> issue record (GSI1PK=STATUS#<status>, GSI1SK=updated_at)
  PK=ISSUE#<id>  SK=UPDATE#<created_at>#<id>  -> one history entry
  PK=REQ#<request_id> SK=REQ                  -> idempotency marker for double submits

Issue writes use optimistic locking: put_issue() succeeds only if the stored
version still equals issue.version (or the issue is new when version is 0), then
stores version + 1. Otherwise it raises StaleWrite and nothing is written.
"""
from __future__ import annotations

import os
import threading
from typing import Protocol

from .models import Issue, StaleWrite, Update


class Store(Protocol):
    def put_issue(self, issue: Issue) -> None: ...
    def get_issue(self, issue_id: str) -> Issue | None: ...
    def list_issues(self, status: str | None = None) -> list[Issue]: ...
    def add_update(self, update: Update) -> None: ...
    def list_updates(self, issue_id: str, since: str | None = None) -> list[Update]: ...
    def remember_request(self, request_id: str, result: dict) -> bool: ...
    def recall_request(self, request_id: str) -> dict | None: ...
    def clear(self) -> int: ...


class InMemoryStore:
    def __init__(self) -> None:
        self.issues: dict[str, Issue] = {}
        self.updates: dict[str, list[Update]] = {}
        self.requests: dict[str, dict] = {}
        self._lock = threading.Lock()

    def put_issue(self, issue: Issue) -> None:
        with self._lock:
            current = self.issues.get(issue.issue_id)
            stored_version = current.version if current else 0
            if stored_version != issue.version:
                raise StaleWrite(f"issue {issue.issue_id} changed (have v{issue.version}, stored v{stored_version})")
            issue.version += 1
            self.issues[issue.issue_id] = Issue.from_dict(issue.to_dict())

    def get_issue(self, issue_id: str) -> Issue | None:
        i = self.issues.get(issue_id)
        return Issue.from_dict(i.to_dict()) if i else None

    def list_issues(self, status: str | None = None) -> list[Issue]:
        out = [Issue.from_dict(i.to_dict()) for i in self.issues.values()]
        if status:
            out = [i for i in out if i.status == status]
        return sorted(out, key=lambda i: i.updated_at, reverse=True)

    def add_update(self, update: Update) -> None:
        self.updates.setdefault(update.issue_id, []).append(Update.from_dict(update.to_dict()))

    def list_updates(self, issue_id: str, since: str | None = None) -> list[Update]:
        ups = sorted(self.updates.get(issue_id, []), key=lambda u: (u.created_at, u.update_id))
        return [u for u in ups if u.created_at >= since] if since else ups

    def remember_request(self, request_id: str, result: dict) -> bool:
        if request_id in self.requests:
            return False
        self.requests[request_id] = result
        return True

    def recall_request(self, request_id: str) -> dict | None:
        return self.requests.get(request_id)

    def clear(self) -> int:
        n = len(self.issues) + sum(len(u) for u in self.updates.values()) + len(self.requests)
        self.issues, self.updates, self.requests = {}, {}, {}
        return n


class DynamoStore:
    def __init__(self, table_name: str | None = None, client=None):
        import boto3

        self.table = (client or boto3.resource("dynamodb")).Table(table_name or os.environ["TABLE_NAME"])

    def put_issue(self, issue: Issue) -> None:
        from botocore.exceptions import ClientError

        expected = issue.version
        item = {**issue.to_dict(), "version": expected + 1}
        item.update(
            PK=f"ISSUE#{issue.issue_id}", SK="META",
            GSI1PK=f"STATUS#{issue.status}", GSI1SK=issue.updated_at,
        )
        if expected == 0:
            cond = {"ConditionExpression": "attribute_not_exists(PK)"}
        else:
            cond = {"ConditionExpression": "version = :v", "ExpressionAttributeValues": {":v": expected}}
        try:
            self.table.put_item(Item=item, **cond)
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise StaleWrite(f"issue {issue.issue_id} changed since it was read") from e
            raise
        issue.version = expected + 1

    def get_issue(self, issue_id: str) -> Issue | None:
        item = self.table.get_item(Key={"PK": f"ISSUE#{issue_id}", "SK": "META"}, ConsistentRead=True).get("Item")
        return Issue.from_dict(item) if item else None

    def list_issues(self, status: str | None = None) -> list[Issue]:
        from boto3.dynamodb.conditions import Attr, Key

        items: list[dict] = []
        if status:
            kwargs = {"IndexName": "GSI1", "KeyConditionExpression": Key("GSI1PK").eq(f"STATUS#{status}"),
                      "ScanIndexForward": False}
            op = self.table.query
        else:
            kwargs = {"FilterExpression": Attr("SK").eq("META")}
            op = self.table.scan
        while True:
            page = op(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        issues = [Issue.from_dict(i) for i in items]
        return sorted(issues, key=lambda i: i.updated_at, reverse=True)

    def add_update(self, update: Update) -> None:
        item = update.to_dict()
        item.update(PK=f"ISSUE#{update.issue_id}", SK=f"UPDATE#{update.created_at}#{update.update_id}")
        self.table.put_item(Item=item)

    def list_updates(self, issue_id: str, since: str | None = None) -> list[Update]:
        """The issue's timeline, oldest first. With since (ISO time), only updates from then on: the sort
        key starts with the time (UPDATE#<created_at>#<id>), so DynamoDB reads just that part."""
        from boto3.dynamodb.conditions import Key

        sk = Key("SK").between(f"UPDATE#{since}", "UPDATE#~") if since else Key("SK").begins_with("UPDATE#")
        kwargs = {"KeyConditionExpression": Key("PK").eq(f"ISSUE#{issue_id}") & sk}
        items: list[dict] = []
        while True:
            page = self.table.query(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return [Update.from_dict(i) for i in items]

    def remember_request(self, request_id: str, result: dict) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.table.put_item(
                Item={"PK": f"REQ#{request_id}", "SK": "REQ", "result": result},
                ConditionExpression="attribute_not_exists(PK)",
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def recall_request(self, request_id: str) -> dict | None:
        item = self.table.get_item(Key={"PK": f"REQ#{request_id}", "SK": "REQ"}).get("Item")
        return item["result"] if item else None

    def clear(self) -> int:
        """Delete every item in the table (demo reset only)."""
        n = 0
        kwargs = {"ProjectionExpression": "PK, SK"}
        with self.table.batch_writer() as batch:
            while True:
                page = self.table.scan(**kwargs)
                for item in page.get("Items", []):
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
                    n += 1
                if "LastEvaluatedKey" not in page:
                    break
                kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return n
