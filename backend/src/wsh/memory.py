"""The agent's memory of place names crews use ("back gate by the mess" = Mess Ramp).

When a worker confirms the location of a report whose place name the agent did not know,
the agent remembers that phrase. Next time it suggests the place, and the worker still
confirms: a remembered name is a suggestion, never a silent match.

Backends:
- AgentCoreMemory: Amazon Bedrock AgentCore Memory (short-term events), used when
  AGENT_MEMORY_ID is set. Each learned name is one event in the "place-names" session.
- DynamoMemory: the app's own DynamoDB table (PK=ALIAS#<phrase>, SK=LOC#<location_id>).
- InMemoryMemory: tests and the offline demo.
make_memory() always keeps a DynamoDB copy, so names learned before AgentCore was
available are not lost, and recall falls back to it if AgentCore errors.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone

from . import metrics
from .locations import normalize

log = logging.getLogger(__name__)

ACTOR_ID = "pine-ridge-crew"
SESSION_ID = "place-names"
CACHE_SECONDS = 5  # short, so a demo reset is reflected within seconds

# Words that describe a condition, not a place: a phrase containing them is not learned.
NOT_A_PLACE = re.compile(
    r"\b(ic[ey]|frost\w*|slipp\w*|fog\w*|wet|dark|cold|frozen|burst|salted|sanded|leak\w*|broken|"
    r"again|still|now|today|tonight|morning|evening|shift|am|pm|baje)\b|\d", re.I)
# A nickname must name a place: it needs one of these words ("back gate by the mess", not "several boxes").
PLACE_WORD = re.compile(
    r"\b(gate|entrance|door|ramp|path|pathway|walkway|road|lane|steps?|stairs?|staircase|corridor|block|hall|"
    r"room|bay|area|dock|yard|lot|parking|ground|lawn|garden|canteen|cafeteria|mess|hostel|library|lab|building|"
    r"wing|tank|roof|terrace|porch|lobby|toilet|washroom|bathroom|kitchen|store|gym|office|quarters|tower|bridge|"
    r"slope|corner|junction|circle|square|court|field|shed|basement|floor|wall|side|back|front|workshop|garage|"
    r"warehouse|depot|plant|station|cent(?:er|re)|house|dorm|dormitory|laundry|pantry|cellar|shelter|stop|pavilion|"
    r"auditorium|stadium|pool|clinic|dispensary|department|annexe?|quad|courtyard|bench|pole|pump|boiler)s?\b", re.I)
VAGUE = re.compile(r"^(?:there|here|it|this|that|somewhere|everywhere|outside|inside|area|place|side)$", re.I)
PLACE_AFTER = re.compile(
    r"\b(?:near|by|at|behind|outside|beside|next to|in front of|opposite|on)\s+(?:the\s+)?"
    r"([a-z][a-z ]{2,40}?)(?=\s*[,.;!?]|\s+(?:is|are|was|were|has|have|and|but|we|i|it|got|looks?|pe|par)\b|$)", re.I)
PLACE_SUBJECT = re.compile(
    r"^\s*(?:the\s+)?([a-z][a-z ]{2,40}?)\s+(?:is|are|was|were|has|have|looks?|got|pe|par)\b", re.I)


def extract_place_phrase(text: str) -> str:
    """Best guess at the words a worker used for the place; '' if none. Shown to the worker to edit."""
    first = re.split(r"(?<=[.!?])\s+", text.strip())[0] if text.strip() else ""
    found = []
    for pattern in (PLACE_SUBJECT, PLACE_AFTER):
        for m in pattern.finditer(first):
            phrase = re.sub(r"^(?:the|a|an)\s+", "", normalize(m.group(1)))
            if 3 <= len(phrase) <= 40 and not NOT_A_PLACE.search(phrase) and PLACE_WORD.search(phrase) \
                    and not VAGUE.match(phrase):
                found.append(phrase)
    return max(found, key=len) if found else ""  # "back gate by the mess" beats "mess"


def clean_phrase(phrase) -> str:
    if not isinstance(phrase, str):
        return ""
    p = re.sub(r"^(?:the|a|an)\s+", "", normalize(phrase))
    return p if 3 <= len(p) <= 60 and not re.search(r"\d", p) else ""


def match_learned(text: str, learned: list[dict]) -> list[dict]:
    """Learned names that appear in the text, best first. Each: {location_id, phrase, times, last_by}."""
    norm = f" {normalize(text)} "
    hits: dict[str, dict] = {}
    for a in learned:
        if f" {a['phrase']} " in norm:
            best = hits.get(a["location_id"])
            if not best or (len(a["phrase"]), a["times"]) > (len(best["phrase"]), best["times"]):
                hits[a["location_id"]] = a
    return sorted(hits.values(), key=lambda a: (-len(a["phrase"]), -a["times"]))


def _aggregate(rows: list[tuple[str, str, str, str]]) -> list[dict]:
    """rows of (phrase, location_id, author, when) -> one entry per (phrase, location)."""
    out: dict[tuple[str, str], dict] = {}
    for phrase, loc, author, when in rows:
        a = out.setdefault((phrase, loc), {"phrase": phrase, "location_id": loc, "times": 0, "last_by": "", "last_at": ""})
        a["times"] += 1
        if when >= a["last_at"]:
            a["last_by"], a["last_at"] = author, when
    return list(out.values())


class InMemoryMemory:
    name = "in-memory"

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, str]] = []

    def learn(self, phrase: str, location_id: str, author: str) -> None:
        self.rows.append((phrase, location_id, author, datetime.now(timezone.utc).isoformat()))

    def learned(self) -> list[dict]:
        return _aggregate(self.rows)

    def clear(self) -> None:
        self.rows = []


class DynamoMemory:
    name = "dynamodb"

    def __init__(self, table) -> None:
        self.table = table
        self._cache: tuple[float, list[dict]] | None = None

    def learn(self, phrase: str, location_id: str, author: str) -> None:
        with metrics.timed("db"):
            self._learn(phrase, location_id, author)

    def _learn(self, phrase: str, location_id: str, author: str) -> None:
        self.table.update_item(
            Key={"PK": f"ALIAS#{phrase}", "SK": f"LOC#{location_id}"},
            UpdateExpression="ADD #n :one SET #p = :p, #l = :l, #b = :a, #w = :t",
            ExpressionAttributeNames={"#n": "times", "#p": "phrase", "#l": "location_id", "#b": "last_by", "#w": "last_at"},
            ExpressionAttributeValues={":one": 1, ":p": phrase, ":l": location_id, ":a": author,
                                       ":t": datetime.now(timezone.utc).isoformat()},
        )
        self._cache = None

    def learned(self) -> list[dict]:
        if self._cache and time.monotonic() - self._cache[0] < CACHE_SECONDS:
            return self._cache[1]
        from boto3.dynamodb.conditions import Attr

        kwargs = {"FilterExpression": Attr("PK").begins_with("ALIAS#")}
        items = []
        while True:
            with metrics.timed("db"):
                page = self.table.scan(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        out = [{"phrase": i["phrase"], "location_id": i["location_id"], "times": int(i.get("times", 1)),
                "last_by": i.get("last_by", ""), "last_at": i.get("last_at", "")} for i in items]
        self._cache = (time.monotonic(), out)
        return out


class AgentCoreMemory:
    """Amazon Bedrock AgentCore Memory: one short-term event per learned place name."""

    name = "agentcore"

    def __init__(self, memory_id: str, client=None, region: str | None = None) -> None:
        import boto3

        self.memory_id = memory_id
        from botocore.config import Config

        cfg = Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 2, "mode": "standard"})
        self.client = client or boto3.client(
            "bedrock-agentcore", region_name=region or os.environ.get("AWS_REGION"), config=cfg)
        self._cache: tuple[float, list[dict]] | None = None

    def learn(self, phrase: str, location_id: str, author: str) -> None:
        record = {"type": "place_alias", "phrase": phrase, "location_id": location_id, "by": author}
        self.client.create_event(
            memoryId=self.memory_id, actorId=ACTOR_ID, sessionId=SESSION_ID,
            eventTimestamp=datetime.now(timezone.utc),
            payload=[{"conversational": {"role": "USER", "content": {"text": json.dumps(record)}}}],
            clientToken=str(uuid.uuid4()),
        )
        self._cache = None

    def learned(self) -> list[dict]:
        if self._cache and time.monotonic() - self._cache[0] < CACHE_SECONDS:
            return self._cache[1]
        rows, token = [], None
        while True:
            kwargs = {"memoryId": self.memory_id, "actorId": ACTOR_ID, "sessionId": SESSION_ID,
                      "includePayloads": True, "maxResults": 100}
            if token:
                kwargs["nextToken"] = token
            page = self.client.list_events(**kwargs)
            for ev in page.get("events", []):
                when = str(ev.get("eventTimestamp", ""))
                for part in ev.get("payload", []):
                    try:
                        rec = json.loads(part["conversational"]["content"]["text"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if rec.get("type") == "place_alias" and rec.get("phrase") and rec.get("location_id"):
                        rows.append((rec["phrase"], rec["location_id"], rec.get("by", ""), when))
            token = page.get("nextToken")
            if not token:
                break
        out = _aggregate(rows)
        self._cache = (time.monotonic(), out)
        return out

    def clear(self) -> int:
        """Forget every learned place name (demo reset)."""
        n, token = 0, None
        while True:
            kwargs = {"memoryId": self.memory_id, "actorId": ACTOR_ID, "sessionId": SESSION_ID,
                      "includePayloads": False, "maxResults": 100}
            if token:
                kwargs["nextToken"] = token
            page = self.client.list_events(**kwargs)
            for ev in page.get("events", []):
                self.client.delete_event(memoryId=self.memory_id, actorId=ACTOR_ID, sessionId=SESSION_ID,
                                         eventId=ev["eventId"])
                n += 1
            token = page.get("nextToken")
            if not token:
                break
        self._cache = None
        return n


class PlaceMemory:
    """What the service uses. Writes to every backend; reads from the first that answers."""

    def __init__(self, backends: list) -> None:
        self.backends = backends

    @property
    def name(self) -> str:
        return "+".join(b.name for b in self.backends) or "none"

    def learn(self, phrase: str, location_id: str, author: str) -> bool:
        ok = False
        for b in self.backends:
            try:
                b.learn(phrase, location_id, author)
                ok = True
            except Exception:
                log.exception("memory backend %s failed to learn", b.name)
        return ok

    def clear(self) -> None:
        for b in self.backends:
            if hasattr(b, "clear"):
                try:
                    b.clear()
                except Exception:
                    log.exception("memory backend %s failed to clear", b.name)

    def recall(self, text: str) -> list[dict]:
        for b in self.backends:
            try:
                return [{**a, "memory": b.name} for a in match_learned(text, b.learned())]
            except Exception:
                log.exception("memory backend %s failed to recall; trying the next", b.name)
        return []


def make_memory(table=None) -> PlaceMemory:
    backends = []
    memory_id = os.environ.get("AGENT_MEMORY_ID", "").strip()
    if memory_id:
        backends.append(AgentCoreMemory(memory_id))
    backends.append(DynamoMemory(table) if table is not None else InMemoryMemory())
    return PlaceMemory(backends)
