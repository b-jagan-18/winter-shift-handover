import json
import os

import boto3
import pytest
from moto import mock_aws

from wsh.api import load_locations
from wsh.llm import RuleBasedLLM
from wsh.memory import AgentCoreMemory, DynamoMemory, InMemoryMemory, PlaceMemory, extract_place_phrase
from wsh.reset import reset
from wsh.seed import seed
from wsh.service import HandoverService
from wsh.store import DynamoStore, InMemoryStore


@pytest.mark.parametrize("text,phrase", [
    ("Ice near the back gate by the mess, salted at 6.", "back gate by the mess"),
    ("Back gate by the mess is slippery again", "back gate by the mess"),
    ("Thick fog behind the workshop, cones out at 5", "workshop"),
    ("Canteen steps are icy", "canteen steps"),
    ("back gate pe fisalan hai", "back gate"),
    ("Everything quiet tonight", ""),
    ("It is very cold today", ""),
])
def test_extract_place_phrase(text, phrase):
    assert extract_place_phrase(text) == phrase


@pytest.fixture
def svc():
    return HandoverService(InMemoryStore(), load_locations(), RuleBasedLLM(), PlaceMemory([InMemoryMemory()]))


def confirm(svc, draft, rid, location_id="mess-ramp", **kw):
    payload = {"request_id": rid, "location_id": location_id, "category": draft["extraction"]["category"],
               "observation": draft["extraction"]["observation"] or "x", "status": "open", "author": "Ravi",
               "place_phrase": draft["place_phrase"]}
    payload.update(kw)
    return svc.confirm_update(payload)


def test_learns_a_new_place_name_and_suggests_it_next_time(svc):
    first = svc.draft_report("Ice near the back gate by the mess, salted at 6.")
    assert first["location"]["status"] == "unknown" and first["place_phrase"] == "back gate by the mess"
    saved = confirm(svc, first, "r1")
    assert saved["learned"] == {"phrase": "back gate by the mess", "location_id": "mess-ramp",
                                "location_name": "Mess Ramp", "memory": "in-memory"}

    again = svc.draft_report("Back gate by the mess is slippery again")
    assert again["location"]["status"] == "remembered"
    assert again["suggested_location_id"] == "mess-ramp"
    assert again["remembered_places"][0]["last_by"] == "Ravi"
    # still a suggestion: never silently matched, the worker confirms
    assert again["location"]["location_id"] is None and "location" in again["missing_fields"]
    # and it links to the issue saved at that place
    assert again["link_candidates"][0]["issue_id"] == saved["issue"]["issue_id"]


def test_does_not_learn_official_names_or_twice(svc):
    d = svc.draft_report("Ice near the back gate by the mess")
    assert confirm(svc, d, "a")["learned"]
    assert "learned" not in confirm(svc, d, "b")  # already remembered
    assert "learned" not in confirm(svc, d, "c", place_phrase="north doors", location_id="north-entrance")
    assert "learned" not in confirm(svc, d, "d", place_phrase="12 gate")  # digits: not a name
    assert "learned" not in confirm(svc, d, "e", place_phrase="")


def test_double_submit_learns_once(svc):
    d = svc.draft_report("Ice near the back gate by the mess")
    confirm(svc, d, "same")
    out = confirm(svc, d, "same")
    assert out["duplicate"] is True
    assert len(svc.memory.backends[0].rows) == 1


def test_memory_failure_never_blocks_a_save():
    class Broken:
        name = "broken"

        def learn(self, *a):
            raise RuntimeError("AccessDenied")

        def learned(self):
            raise RuntimeError("AccessDenied")

    svc = HandoverService(InMemoryStore(), load_locations(), RuleBasedLLM(), PlaceMemory([Broken()]))
    d = svc.draft_report("Ice near the back gate by the mess")
    assert d["remembered_places"] == []
    out = confirm(svc, d, "r")
    assert out["issue"]["issue_id"] and "learned" not in out


def test_recall_falls_back_to_the_next_backend():
    class Down:
        name = "agentcore"

        def learn(self, *a):
            raise RuntimeError("AccessDenied")

        def learned(self):
            raise RuntimeError("AccessDenied")

    backup = InMemoryMemory()
    mem = PlaceMemory([Down(), backup])
    assert mem.learn("back gate", "mess-ramp", "Ravi") is True  # stored in the backup
    assert mem.recall("back gate is icy")[0]["memory"] == "in-memory"


class FakeAgentCore:
    def __init__(self):
        self.events = []

    def create_event(self, **kw):
        assert kw["actorId"] and kw["sessionId"] == "place-names" and kw["memoryId"] == "mem-1"
        self.events.append({"eventId": f"e{len(self.events)}", "eventTimestamp": kw["eventTimestamp"],
                            "payload": kw["payload"]})
        return {"event": self.events[-1]}

    def list_events(self, **kw):
        return {"events": list(self.events)}

    def delete_event(self, **kw):
        self.events = [e for e in self.events if e["eventId"] != kw["eventId"]]


def test_agentcore_backend_stores_and_reads_events():
    fake = FakeAgentCore()
    mem = AgentCoreMemory("mem-1", client=fake)
    mem.learn("back gate", "mess-ramp", "Ravi")
    mem.learn("back gate", "mess-ramp", "Meena")
    fake.events.append({"eventId": "junk", "eventTimestamp": "x",
                        "payload": [{"conversational": {"role": "USER", "content": {"text": "not json"}}}]})
    mem._cache = None
    learned = mem.learned()
    assert learned == [{"phrase": "back gate", "location_id": "mess-ramp", "times": 2,
                        "last_by": learned[0]["last_by"], "last_at": learned[0]["last_at"]}]
    text = json.loads(fake.events[0]["payload"][0]["conversational"]["content"]["text"])
    assert text == {"type": "place_alias", "phrase": "back gate", "location_id": "mess-ramp", "by": "Ravi"}
    assert mem.clear() == 3 and fake.events == []


@mock_aws
def test_dynamo_backend_counts_and_reset_clears():
    os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
    ddb = boto3.resource("dynamodb", region_name="ap-south-1")
    ddb.create_table(
        TableName="wsh", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("PK", "SK", "GSI1PK", "GSI1SK")],
        GlobalSecondaryIndexes=[{"IndexName": "GSI1", "Projection": {"ProjectionType": "ALL"},
                                 "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"},
                                               {"AttributeName": "GSI1SK", "KeyType": "RANGE"}]}],
    )
    store = DynamoStore("wsh", client=ddb)
    mem = PlaceMemory([DynamoMemory(store.table)])
    svc = HandoverService(store, load_locations(), RuleBasedLLM(), mem)
    seed(store)
    d = svc.draft_report("Ice near the back gate by the mess")
    confirm(svc, d, "r1")
    mem.backends[0].learn("back gate by the mess", "mess-ramp", "Meena")
    mem.backends[0]._cache = None
    hit = mem.recall("back gate by the mess is icy")[0]
    assert hit["location_id"] == "mess-ramp" and hit["times"] == 2 and hit["last_by"] == "Meena"
    assert len(store.list_issues()) == 5  # aliases don't show up as issues
    reset(store, mem)
    mem.backends[0]._cache = None
    assert mem.recall("back gate by the mess is icy") == []
