"""AWS Lambda entry point for an API Gateway HTTP API (payload format 2.0).

Routes:
  GET  /locations
  POST /reports/draft            {text}                -> draft only, nothing saved
  POST /updates                  {request_id, location_id, category, observation, status, ...}
  GET  /issues?status=open
  GET  /issues/{id}
  POST /issues/{id}/status       {status, note, author, request_id}
  POST /handover                 {since?, hours?}
  POST /ask                      {question}
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .llm import make_llm
from .locations import Location, LocationDirectory
from .models import Conflict, NotFound, ValidationError
from .service import HandoverService

log = logging.getLogger()
log.setLevel(logging.INFO)

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent / "data"))
CORS = {
    "Access-Control-Allow-Origin": os.environ.get("ALLOWED_ORIGIN", "*"),
    "Access-Control-Allow-Headers": "content-type",
    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    "Content-Type": "application/json",
}


def load_locations(path: Path | None = None) -> LocationDirectory:
    raw = json.loads((path or DATA_DIR / "locations.json").read_text(encoding="utf-8"))
    return LocationDirectory([Location(**loc) for loc in raw])


_service: HandoverService | None = None


def get_service() -> HandoverService:
    global _service
    if _service is None:
        from .store import DynamoStore, InMemoryStore

        from .memory import make_memory

        store = DynamoStore() if os.environ.get("TABLE_NAME") else InMemoryStore()
        memory = make_memory(store.table if isinstance(store, DynamoStore) else None)
        _service = HandoverService(store, load_locations(), make_llm(), memory)
    return _service


def _resp(status: int, body) -> dict:
    return {"statusCode": status, "headers": CORS, "body": json.dumps(body, default=str)}


def _body(event: dict) -> dict:
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        import base64

        raw = base64.b64decode(raw).decode("utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValidationError("body must be valid JSON") from e
    if not isinstance(data, dict):
        raise ValidationError("body must be a JSON object")
    return data


def handler(event: dict, context=None, service: HandoverService | None = None) -> dict:
    svc = service or get_service()
    if event.get("warmup"):
        # Scheduled ping: keep a container ready with its clients and DynamoDB connection open,
        # so the first person to open the app doesn't wait for a cold start.
        svc.list_issues("open")
        return {"warm": True}
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/").rstrip("/") or "/"
    params = event.get("queryStringParameters") or {}
    parts = [p for p in path.split("/") if p]
    try:
        if method == "OPTIONS":
            return _resp(204, {})
        if method == "GET" and parts == ["locations"]:
            return _resp(200, [loc.to_dict() for loc in svc.locations.locations])
        if method == "POST" and parts == ["reports", "draft"]:
            return _resp(200, svc.draft_report(_body(event).get("text")))
        if method == "POST" and parts == ["updates"]:
            return _resp(201, svc.confirm_update(_body(event)))
        if method == "GET" and parts == ["issues"]:
            return _resp(200, svc.list_issues(params.get("status")))
        if method == "GET" and len(parts) == 2 and parts[0] == "issues":
            return _resp(200, svc.get_issue(parts[1]))
        if method == "POST" and len(parts) == 3 and parts[0] == "issues" and parts[2] == "status":
            return _resp(200, svc.set_status(parts[1], _body(event)))
        if method == "POST" and parts == ["handover"]:
            b = _body(event)
            hours = b.get("hours", 12)
            if not isinstance(hours, (int, float)) or not 0 < hours <= 168:
                raise ValidationError("hours must be between 0 and 168")
            return _resp(200, svc.handover(since=b.get("since"), hours=hours))
        if method == "POST" and parts == ["ask"]:
            return _resp(200, svc.ask(_body(event).get("question")))
        return _resp(404, {"error": "no such route"})
    except ValidationError as e:
        return _resp(400, {"error": str(e)})
    except NotFound as e:
        return _resp(404, {"error": str(e)})
    except Conflict as e:
        return _resp(409, {"error": str(e)})
    except Exception:
        log.exception("unhandled error")
        return _resp(500, {"error": "internal error"})
