import json
import os

import boto3
import pytest
from moto import mock_aws

from wsh.api import handler, load_locations
from wsh.llm import BedrockLLM, RuleBasedLLM
from wsh.seed import seed
from wsh.service import HandoverService
from wsh.store import DynamoStore


def ev(method, path, body=None, qs=None):
    return {"requestContext": {"http": {"method": method}}, "rawPath": path,
            "queryStringParameters": qs, "body": json.dumps(body) if body is not None else None}


def call(svc, *a, **k):
    r = handler(ev(*a, **k), service=svc)
    return r["statusCode"], json.loads(r["body"])


def test_full_loop_over_http(seeded):
    svc, ids = seeded
    code, draft = call(svc, "POST", "/reports/draft", {"text": "North doors icy again, salted at 9:15"})
    assert code == 200 and draft["link_candidates"][0]["issue_id"] == ids["ne"]
    ex = draft["extraction"]
    code, saved = call(svc, "POST", "/updates", {
        "request_id": "abc", "issue_id": ids["ne"], "location_id": "north-entrance",
        "category": ex["category"], "observation": ex["observation"], "action_taken": ex["action_taken"],
        "status": "monitoring", "author": "Test"})
    assert code == 201
    code, handover = call(svc, "POST", "/handover", {"hours": 1})
    assert code == 200 and any(u["update_id"] == saved["update"]["update_id"] for u in handover["recent_changes"])
    code, _ = call(svc, "POST", f"/issues/{ids['ne']}/status", {"status": "resolved", "author": "T"})
    assert code == 200
    code, _ = call(svc, "POST", f"/issues/{ids['ne']}/status", {"status": "resolved"})
    assert code == 409
    code, issues = call(svc, "GET", "/issues", qs={"status": "open"})
    assert ids["ne"] not in [i["issue_id"] for i in issues]


@pytest.mark.parametrize("method,path,body,expected", [
    ("POST", "/reports/draft", {"text": ""}, 400),
    ("POST", "/updates", {"location_id": "north-entrance"}, 400),
    ("GET", "/issues/iss_nope", None, 404),
    ("GET", "/nowhere", None, 404),
    ("POST", "/handover", {"hours": 9999}, 400),
    ("GET", "/issues", None, 200),
    ("OPTIONS", "/ask", None, 204),
])
def test_http_errors(seeded, method, path, body, expected):
    svc, _ = seeded
    assert call(svc, method, path, body)[0] == expected


def test_invalid_json_body(seeded):
    svc, _ = seeded
    r = handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/ask", "body": "{not json"},
                service=svc)
    assert r["statusCode"] == 400


def test_bedrock_failure_falls_back_to_rules():
    class Broken:
        def converse(self, **kw):
            raise RuntimeError("throttled")

    llm = BedrockLLM(model_id="x", client=Broken())
    out = llm.extract_report("Mess ramp icy, sanded at 7:00")
    assert out["fallback"] is True and out["category"] == "slippery_surface"


def test_bedrock_bad_category_is_cleaned():
    class Weird:
        def converse(self, **kw):
            text = '{"category": "dragons", "suggested_status": "maybe", "observation": "x"}'
            return {"output": {"message": {"content": [{"text": "Sure! " + text}]}}}

    out = BedrockLLM(model_id="x", client=Weird()).extract_report("anything")
    assert out["category"] == "other" and out["suggested_status"] == "open"


@mock_aws
def test_dynamo_store_round_trip():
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
    svc = HandoverService(store, load_locations(), RuleBasedLLM())
    ids = seed(store)
    assert {i.issue_id for i in store.list_issues("open")} == {ids["ne"], ids["geyser"]}
    assert len(store.list_updates(ids["ne"])) == 2
    svc.set_status(ids["ne"], {"status": "resolved", "request_id": "q1"})
    assert ids["ne"] not in {i.issue_id for i in store.list_issues("open")}
    assert svc.set_status(ids["ne"], {"status": "resolved", "request_id": "q1"})["duplicate"] is True
    assert svc.ask("Has the north entrance been reported before?")["grounded"] is True


def test_bedrock_circuit_breaker_skips_calls_after_failure():
    calls = []

    class Flaky:
        def converse(self, **kw):
            calls.append(1)
            raise RuntimeError("Operation not allowed")

    llm = BedrockLLM(model_id="x", client=Flaky(), cooldown_s=60)
    for _ in range(5):
        assert llm.extract_report("Mess ramp icy, sanded at 7:00")["fallback"] is True
    assert len(calls) == 1  # only the first request waited on Bedrock

    llm._down_until = 0  # cooldown over: tries Bedrock again
    llm.extract_report("Mess ramp icy")
    assert len(calls) == 2


def test_bedrock_success_path_returns_model_json():
    class Good:
        def converse(self, **kw):
            assert "Mess ramp" in kw["messages"][0]["content"][0]["text"]
            text = ('{"category": "slippery_surface", "also_mentions": [], "observation": "Mess ramp icy", '
                    '"action_taken": "Sanded", "action_time": "7:00", "remaining_concern": "", "suggested_status": "monitoring"}')
            return {"output": {"message": {"content": [{"text": text}]}}}

    out = BedrockLLM(model_id="x", client=Good()).extract_report("Mess ramp icy, sanded at 7:00")
    assert out["action_taken"] == "Sanded" and "fallback" not in out


def test_bedrock_client_fails_fast_inside_api_limit(monkeypatch):
    """A hung model must fall back to rules well before API Gateway's 30 s limit."""
    from wsh.llm import BedrockLLM

    monkeypatch.setenv("BEDROCK_REGION", "ap-south-1")
    cfg = BedrockLLM().client.meta.config
    assert cfg.read_timeout + cfg.connect_timeout <= 15
    assert cfg.retries["total_max_attempts"] == 1  # no hidden retries


def test_warmup_ping_touches_store_and_returns_quietly(seeded, svc):
    from wsh.api import handler

    assert handler({"warmup": True}, service=svc) == {"warm": True}
