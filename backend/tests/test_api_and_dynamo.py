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


# ---------- backup AI model (used when Bedrock refuses) ----------
class _Refused:
    def converse(self, **kw):
        raise RuntimeError("ValidationException: Operation not allowed")


def _fake_backup(reply: dict | str, calls: list):
    from wsh.llm import OpenAICompatibleModel

    def opener(req, timeout):
        calls.append(json.loads(req.data))
        assert req.full_url.endswith("/chat/completions") and req.headers["Authorization"] == "Bearer k"
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return json.dumps({"choices": [{"message": {"content": content}}]}).encode()

    return OpenAICompatibleModel("gemini", "https://example.test/v1", "gemini-x", key="k", opener=opener)


def test_backup_model_takes_over_when_bedrock_refuses():
    calls = []
    backup = _fake_backup({"category": "slippery_surface", "observation": "Mess ramp icy", "action_taken": "Sanded",
                           "action_time": "7:00", "remaining_concern": "", "suggested_status": "monitoring"}, calls)
    llm = BedrockLLM(model_id="x", client=_Refused(), backup=backup)
    out = llm.extract_report("Mess ramp icy, sanded at 7:00")
    assert out["engine"] == "gemini" and "fallback" not in out and out["action_taken"] == "Sanded"
    assert calls[0]["model"] == "gemini-x" and calls[0]["response_format"] == {"type": "json_object"}
    llm.extract_report("again")  # Bedrock is cooling down: goes straight to the backup
    assert len(calls) == 2


def test_rules_take_over_when_every_ai_model_fails():
    backup = _fake_backup("not json at all", [])
    out = BedrockLLM(model_id="x", client=_Refused(), backup=backup).extract_report("Mess ramp icy, sanded at 7:00")
    assert out["fallback"] is True and out["engine"] == "rules" and out["category"] == "slippery_surface"


def test_backup_answers_and_handover_are_still_grounded(seeded, svc):
    calls = []
    svc.llm = BedrockLLM(model_id="x", client=_Refused(), backup=_fake_backup(
        {"answer": "Made up.", "cites": ["upd_does_not_exist"], "summary": "Made up."}, calls))
    a = svc.ask("what about the north entrance?")
    assert a["grounded"] is False  # an invented citation is never shown as an answer
    h = svc.handover(hours=12)
    assert h["engine"] == "rules" and h["summary"] != "Made up."  # uncited summary replaced by the rules
    assert calls  # the backup really was asked


def test_backup_model_is_off_without_a_key(monkeypatch):
    from wsh.llm import make_backup_model

    monkeypatch.delenv("BACKUP_AI_KEY", raising=False)
    monkeypatch.delenv("BACKUP_AI_KEY_PARAM", raising=False)
    assert make_backup_model() is None
    monkeypatch.setenv("BACKUP_AI_KEY_PARAM", "/x/key")
    m = make_backup_model()
    assert m.name == "gemini" and m.key_param == "/x/key" and "generativelanguage.googleapis.com" in m.base_url


def test_backup_tries_its_second_model_when_the_first_is_busy():
    from wsh.llm import OpenAICompatibleModel

    tried = []

    def opener(req, timeout):
        model = json.loads(req.data)["model"]
        tried.append(model)
        if model == "busy-model":
            raise RuntimeError("HTTP Error 503: high demand")
        return json.dumps({"choices": [{"message": {"content": '{"summary": "ok", "cites": []}'}}]}).encode()

    m = OpenAICompatibleModel("gemini", "https://example.test/v1", "busy-model, good-model", key="k", opener=opener)
    assert m.complete("sys", "user") == {"summary": "ok", "cites": []}
    assert tried == ["busy-model", "good-model"]


def test_backup_model_list_defaults_in_code(monkeypatch):
    from wsh.llm import DEFAULT_BACKUP_MODELS, make_backup_model

    monkeypatch.setenv("BACKUP_AI_KEY", "k")
    for value in ("default", ""):
        monkeypatch.setenv("BACKUP_AI_MODEL", value)
        assert make_backup_model().models == DEFAULT_BACKUP_MODELS.split(",")
    monkeypatch.setenv("BACKUP_AI_MODEL", "my-model")
    assert make_backup_model().models == ["my-model"]


def test_ai_hinglish_time_is_normalised():
    backup = _fake_backup({"category": "slippery_surface", "observation": "Mess ramp slippery", "action_taken": "Put salt",
                           "action_time": "7 baje", "remaining_concern": "", "suggested_status": "open"}, [])
    out = BedrockLLM(model_id="x", client=_Refused(), backup=backup).extract_report("mess ramp, 7 baje namak dala")
    assert out["action_time"] == "7:00"


def test_answer_records_go_to_the_model_oldest_first():
    calls = []
    llm = BedrockLLM(model_id="x", client=_Refused(), backup=_fake_backup({"answer": "a", "cites": []}, calls))
    recs = [{"update_id": f"upd_{n}", "created_at": t, "location_name": "Loading Area", "issue_title": "Fog",
             "issue_status": "open", "observation": n, "status_after": "open"}
            for n, t in [("newest", "2026-12-19T03:00:00+00:00"), ("oldest", "2026-12-18T01:00:00+00:00")]]
    llm.answer("is the loading area safe?", recs)
    sent = json.loads(calls[0]["messages"][1]["content"])["records"]
    assert [r["observation"] for r in sent] == ["oldest", "newest"]


def test_a_rate_limited_model_rests_while_the_others_answer():
    import urllib.error

    from wsh.llm import OpenAICompatibleModel

    tried = []

    def opener(req, timeout):
        model = json.loads(req.data)["model"]
        tried.append(model)
        if model == "limited":
            raise urllib.error.HTTPError(req.full_url, 429, "quota", {}, None)
        return json.dumps({"choices": [{"message": {"content": '{"summary": "ok", "cites": []}'}}]}).encode()

    m = OpenAICompatibleModel("gemini", "https://example.test/v1", "limited,spare", key="k", opener=opener)
    assert m.complete("s", "u1") == {"summary": "ok", "cites": []}
    assert m.complete("s", "u2") == {"summary": "ok", "cites": []}
    assert tried == ["limited", "spare", "spare"]  # the limited model is skipped for a minute


def test_repeated_requests_reuse_the_ai_answer():
    calls = []
    backup = _fake_backup({"category": "slippery_surface", "observation": "Mess ramp icy", "action_taken": "",
                           "action_time": "", "remaining_concern": "", "suggested_status": "open"}, calls)
    llm = BedrockLLM(model_id="x", client=_Refused(), backup=backup)
    first = llm.extract_report("Mess ramp icy")
    second = llm.extract_report("Mess ramp icy")
    assert first == second and len(calls) == 1  # one AI call for the same report
    second["category"] = "changed"
    assert llm.extract_report("Mess ramp icy")["category"] == "slippery_surface"  # callers get a copy


def test_just_treated_ice_is_kept_under_watch():
    backup = _fake_backup({"category": "slippery_surface", "observation": "South entrance ice", "action_taken": "Cleared and sanded",
                           "action_time": "8", "remaining_concern": "", "suggested_status": "resolved"}, [])
    llm = BedrockLLM(model_id="x", client=_Refused(), backup=backup)
    assert llm.extract_report("South entrance ice cleared with shovel at 8, sanded, looks fine now")["suggested_status"] == "monitoring"
    backup2 = _fake_backup({"category": "slippery_surface", "observation": "Walkway", "action_taken": "Sanded",
                            "action_time": "", "remaining_concern": "", "suggested_status": "resolved"}, [])
    llm2 = BedrockLLM(model_id="x", client=_Refused(), backup=backup2)
    assert llm2.extract_report("Main walkway sanded earlier, dry now, all clear")["suggested_status"] == "resolved"


# ---------- performance: cards first, fewer reads, timing logs ----------
def test_handover_cards_first_skips_the_ai(seeded, svc):
    class CountingLLM(RuleBasedLLM):
        calls = 0

        def write_handover(self, sections):
            CountingLLM.calls += 1
            return super().write_handover(sections)

    svc.llm = CountingLLM()
    cards = svc.handover(hours=12, with_summary=False)
    assert CountingLLM.calls == 0 and cards["summary"] is None and cards["summary_pending"] is True
    full = svc.handover(hours=12)
    assert CountingLLM.calls == 1 and full["summary"]
    for key in ("unresolved", "recent_changes", "relevant_history", "suggested_checks"):
        assert cards[key] == full[key]  # same cards, same order


def test_handover_reads_each_thing_once(seeded, svc):
    calls = {"list_issues": 0, "list_updates": []}
    real_issues, real_updates = svc.store.list_issues, svc.store.list_updates

    def list_issues(*a, **k):
        calls["list_issues"] += 1
        return real_issues(*a, **k)

    def list_updates(issue_id, since=None):
        calls["list_updates"].append((issue_id, since))
        return real_updates(issue_id, since)

    svc.store.list_issues, svc.store.list_updates = list_issues, list_updates
    out = svc.handover(hours=12)
    ids = [c[0] for c in calls["list_updates"]]
    assert calls["list_issues"] == 1 and len(ids) == len(set(ids))  # no timeline read twice
    resolved = {i.issue_id for i in real_issues() if i.status == "resolved"}
    assert not resolved & set(ids)  # the resolved walkway hasn't changed in 12 h: nothing read
    assert out["unresolved"]


def test_recent_only_timeline_read(seeded, svc):
    issue_id = next(i.issue_id for i in svc.store.list_issues() if i.title == "Ice on North Entrance steps")
    everything = svc.store.list_updates(issue_id)
    later = svc.store.list_updates(issue_id, since=everything[-1].created_at)
    assert [u.update_id for u in later] == [everything[-1].update_id]


@mock_aws
def test_dynamo_recent_only_timeline_read():
    from wsh.models import Issue, Update

    ddb = boto3.resource("dynamodb", region_name="ap-south-1")
    ddb.create_table(
        TableName="wsh2", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("PK", "SK", "GSI1PK", "GSI1SK")],
        GlobalSecondaryIndexes=[{"IndexName": "GSI1", "Projection": {"ProjectionType": "ALL"},
                                 "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"},
                                               {"AttributeName": "GSI1SK", "KeyType": "RANGE"}]}],
    )
    dynamo_store = DynamoStore("wsh2", client=ddb)

    issue = Issue(location_id="mess-ramp", category="slippery_surface", title="t")
    dynamo_store.put_issue(issue)
    for t in ("2026-12-18T01:00:00+00:00", "2026-12-19T01:00:00+00:00"):
        dynamo_store.add_update(Update(issue_id=issue.issue_id, kind="report", observation=t, author="a",
                                       created_at=t, status_after="open"))
    assert [u.observation for u in dynamo_store.list_updates(issue.issue_id, since="2026-12-18T12:00:00+00:00")] == \
        ["2026-12-19T01:00:00+00:00"]


def test_every_request_is_timed_without_logging_reports(seeded, svc, caplog):
    import logging

    from wsh.api import handler
    from wsh.metrics import TimedStore

    svc.store = TimedStore(svc.store)
    caplog.set_level(logging.INFO, logger="wsh.timing")
    event = {"requestContext": {"http": {"method": "POST"}}, "rawPath": "/reports/draft",
             "body": json.dumps({"text": "SECRET-REPORT-TEXT mess ramp icy"})}
    resp = handler(event, service=svc)
    line = json.loads(caplog.records[-1].getMessage())
    assert line["timing"] == "POST /reports/draft" and line["status"] == 200
    assert line["db_calls"] >= 1 and line["total_ms"] >= line["db_ms"] >= 0
    assert "SECRET" not in caplog.text and "db;dur=" in resp["headers"]["Server-Timing"]
    handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/issues/iss_123"}, service=svc)
    assert json.loads(caplog.records[-1].getMessage())["timing"] == "GET /issues/{id}"  # ids aren't logged


def test_a_used_up_daily_limit_rests_the_model_for_hours():
    import io
    import urllib.error

    from wsh.llm import OpenAICompatibleModel, _rest_seconds

    tried = []
    day = '{"error": {"code": 429, "details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}, {"retryDelay": "51448s"}]}}'

    def opener(req, timeout):
        model = json.loads(req.data)["model"]
        tried.append((model, timeout))
        if model == "daily-limited":
            raise urllib.error.HTTPError(req.full_url, 429, "quota", {}, io.BytesIO(day.encode()))
        return json.dumps({"choices": [{"message": {"content": '{"summary": "ok", "cites": []}'}}]}).encode()

    m = OpenAICompatibleModel("gemini", "https://example.test/v1", "daily-limited,gemini-helium", key="k", opener=opener)
    assert m.complete("s", "u") == {"summary": "ok", "cites": []}
    assert tried == [("daily-limited", 5.0), ("gemini-helium", 10.0)]  # the slow model gets longer
    rest = m._down["daily-limited"] - __import__("time").monotonic()
    assert 21500 < rest <= 21600  # skipped for hours (Google said 14 h; capped at 6 h), not retried every minute
    minute = urllib.error.HTTPError("u", 429, "rpm", {}, io.BytesIO(b'{"quotaId": "PerMinute"}'))
    minute.detail = '{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}'
    assert _rest_seconds(minute) == 60.0


def test_an_empty_answer_is_asked_again_and_the_model_is_not_rested():
    from wsh.llm import OpenAICompatibleModel

    replies = iter(["", '{"summary": "ok", "cites": []}'])
    tried = []

    def opener(req, timeout):
        tried.append(json.loads(req.data)["model"])
        return json.dumps({"choices": [{"message": {"content": next(replies)}}]}).encode()

    m = OpenAICompatibleModel("gemini", "https://example.test/v1", "only-model", key="k", opener=opener)
    assert m.complete("s", "u") == {"summary": "ok", "cites": []}
    assert tried == ["only-model", "only-model"] and not m._down and not m.all_resting()


def test_one_bad_answer_does_not_pause_the_ai_for_the_next_request():
    replies = iter(["no json here", "still not json", json.dumps({
        "category": "slippery_surface", "observation": "Mess ramp icy", "action_taken": "", "action_time": "",
        "remaining_concern": "", "suggested_status": "open"})])
    from wsh.llm import OpenAICompatibleModel

    def opener(req, timeout):
        return json.dumps({"choices": [{"message": {"content": next(replies)}}]}).encode()

    backup = OpenAICompatibleModel("gemini", "https://example.test/v1", "m1", key="k", opener=opener)
    llm = BedrockLLM(model_id="x", client=_Refused(), backup=backup)
    assert llm.extract_report("first report")["engine"] == "rules"  # two bad answers: rules this time
    assert llm.extract_report("Mess ramp icy")["engine"] == "gemini"  # but the AI is tried again at once


def test_new_key_in_ssm_is_picked_up_and_clears_rests(monkeypatch):
    """A warm server uses a key saved later with set_ai_key.ps1, and gives every model a fresh try."""
    import urllib.error

    from wsh.llm import OpenAICompatibleModel

    saved = {"key": "old"}
    tried = []

    def opener(req, timeout):
        tried.append(req.headers["Authorization"])
        if req.headers["Authorization"] == "Bearer old":
            raise urllib.error.HTTPError(req.full_url, 429, "daily quota", {}, None)
        return json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]}).encode()

    m = OpenAICompatibleModel("gemini", "https://example.test/v1", "a,b", key_param="/p", opener=opener)
    monkeypatch.setattr(m, "_read_key", lambda: saved["key"])
    with pytest.raises(RuntimeError):
        m.complete("s", "u")
    assert m.all_resting()
    saved["key"] = "new"
    m._key_at -= m.KEY_REFRESH_S  # a minute later
    assert m.complete("s", "u") == {"ok": True}
    assert tried[-1] == "Bearer new" and not m.all_resting()


def test_key_kept_when_ssm_cannot_be_reached(monkeypatch):
    from wsh.llm import OpenAICompatibleModel

    m = OpenAICompatibleModel("gemini", "https://example.test/v1", "a", key_param="/p",
                              opener=lambda req, timeout: json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode())
    monkeypatch.setattr(m, "_read_key", lambda: "k1")
    assert m._api_key() == "k1"

    def down():
        raise OSError("network")
    monkeypatch.setattr(m, "_read_key", down)
    m._key_at -= m.KEY_REFRESH_S
    assert m._api_key() == "k1"


def test_place_check_over_http(seeded):
    svc, ids = seeded
    code, r = call(svc, "POST", "/reports/place", {"text": "Fog again, cones placed", "location_id": "loading-area",
                                                   "category": "low_visibility"})
    assert code == 200 and r["duplicate"]["issue_id"] == ids["fog"] and r["location_id"] == "loading-area"
    code, r = call(svc, "POST", "/reports/place", {"text": "x", "location_id": "nowhere", "category": "other"})
    assert code == 400
