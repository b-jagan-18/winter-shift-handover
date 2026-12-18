import os
import threading

import boto3
import pytest
from moto import mock_aws

from wsh.api import load_locations
from wsh.llm import RuleBasedLLM
from wsh.models import Conflict, StaleWrite
from wsh.reset import main as reset_main
from wsh.reset import reset
from wsh.seed import seed
from wsh.service import HandoverService
from wsh.store import DynamoStore, InMemoryStore


def payload(rid, **kw):
    p = {"request_id": rid, "location_id": "north-entrance", "category": "slippery_surface",
         "observation": f"report {rid}", "status": "open", "author": "T"}
    p.update(kw)
    return p


class RacingStore(InMemoryStore):
    """Runs `on_first_put` (another worker's write) just before our first issue write lands."""

    def __init__(self):
        super().__init__()
        self.on_first_put = None
        self.puts = 0

    def put_issue(self, issue):
        self.puts += 1
        hook, self.on_first_put = self.on_first_put, None
        if hook:
            hook()
        super().put_issue(issue)


@pytest.fixture
def racing():
    store = RacingStore()
    svc = HandoverService(store, load_locations(), RuleBasedLLM())
    ids = seed(store)
    return svc, store, ids


# ---------- store level ----------
def test_memory_store_rejects_stale_copy():
    store = InMemoryStore()
    ids = seed(store)
    a, b = store.get_issue(ids["ne"]), store.get_issue(ids["ne"])
    a.title = "first"
    store.put_issue(a)
    b.title = "second"
    with pytest.raises(StaleWrite):
        store.put_issue(b)
    assert store.get_issue(ids["ne"]).title == "first"


# ---------- service level ----------
def test_two_workers_reporting_at_once_both_kept(racing):
    svc, store, ids = racing
    before = store.get_issue(ids["ne"]).report_count
    store.on_first_put = lambda: svc.confirm_update(payload("other", issue_id=ids["ne"], observation="Ravi: icy"))
    svc.confirm_update(payload("mine", issue_id=ids["ne"], observation="Meena: still icy"))
    issue = svc.get_issue(ids["ne"])
    assert issue["issue"]["report_count"] == before + 2
    texts = [u["observation"] for u in issue["timeline"]]
    assert "Ravi: icy" in texts and "Meena: still icy" in texts
    assert store.puts >= 3  # ours, theirs, our retry


def test_resolve_race_second_worker_gets_clear_conflict(racing):
    svc, store, ids = racing
    store.on_first_put = lambda: svc.set_status(ids["ne"], {"status": "resolved", "author": "Ravi"})
    with pytest.raises(Conflict, match="already resolved"):
        svc.set_status(ids["ne"], {"status": "resolved", "author": "Meena"})
    statuses = [u["status_after"] for u in svc.get_issue(ids["ne"])["timeline"] if u["kind"] == "status"]
    assert statuses == ["resolved"]  # only one "resolved" entry, not two


def test_report_racing_a_resolve_reopens_and_keeps_both(racing):
    svc, store, ids = racing
    store.on_first_put = lambda: svc.set_status(ids["ne"], {"status": "resolved", "author": "Ravi"})
    svc.confirm_update(payload("late", issue_id=ids["ne"], observation="Icy again", status="open"))
    issue = svc.get_issue(ids["ne"])
    assert issue["issue"]["status"] == "open"
    assert [u["status_after"] for u in issue["timeline"]][-2:] == ["resolved", "open"]


def test_gives_up_after_retries_without_saving_history(racing):
    svc, store, ids = racing

    def always_stale(issue):
        raise StaleWrite("busy")

    store.put_issue = always_stale
    before = len(svc.get_issue(ids["ne"])["timeline"])
    with pytest.raises(Conflict, match="someone else"):
        svc.confirm_update(payload("x", issue_id=ids["ne"]))
    assert len(svc.get_issue(ids["ne"])["timeline"]) == before
    assert store.recall_request("x") is None  # the worker can safely press Save again


def test_many_threads_on_one_issue_lose_nothing():
    store = InMemoryStore()
    svc = HandoverService(store, load_locations(), RuleBasedLLM())
    ids = seed(store)
    before = store.get_issue(ids["ne"]).report_count
    errors = []

    def worker(n):
        try:
            svc.confirm_update(payload(f"t{n}", issue_id=ids["ne"]))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    saved = 12 - len(errors)
    assert all(isinstance(e, Conflict) for e in errors)
    assert store.get_issue(ids["ne"]).report_count == before + saved
    assert len(store.list_updates(ids["ne"])) == 2 + saved


# ---------- DynamoDB ----------
def make_table():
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
    return DynamoStore("wsh", client=ddb)


@mock_aws
def test_dynamo_conditional_write_blocks_stale_copy():
    store = make_table()
    ids = seed(store)
    a, b = store.get_issue(ids["ne"]), store.get_issue(ids["ne"])
    store.put_issue(a)
    with pytest.raises(StaleWrite):
        store.put_issue(b)
    assert store.get_issue(ids["ne"]).version == 2


@mock_aws
def test_dynamo_new_issue_cannot_overwrite_existing():
    store = make_table()
    ids = seed(store)
    clone = store.get_issue(ids["ne"])
    clone.version = 0  # pretends to be brand new with an id that already exists
    with pytest.raises(StaleWrite):
        store.put_issue(clone)


@mock_aws
def test_reset_wipes_and_reseeds():
    store = make_table()
    svc = HandoverService(store, load_locations(), RuleBasedLLM())
    seed(store)
    svc.confirm_update(payload("junk", location_id="mess-ramp", observation="tester junk"))
    out = reset(store)
    assert out["deleted_items"] > 0 and set(out["seeded_issues"]) == {"ne", "geyser", "fog", "walk"}
    assert len(store.list_issues()) == 4
    assert all(i.title != "tester junk" for i in store.list_issues())
    assert store.recall_request("junk") is None


def test_reset_refuses_without_yes(capsys):
    with pytest.raises(SystemExit):
        reset_main([])
    assert "--yes" in capsys.readouterr().err
