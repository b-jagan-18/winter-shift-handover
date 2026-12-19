"""Duplicate detection: same problem as an open issue at that place, or a different one?"""
import pytest

from wsh import duplicates as dup


@pytest.mark.parametrize("report, issue, same", [
    ("North doors slippery again", "Ice on North Entrance steps. Thin ice on the steps. Still slippery", True),
    ("tap in hostel b washroom is leaking", "Frozen pipe in Hostel B. Pipe frozen, no water", False),
    ("geyser keeps tripping the breaker", "Hostel B geysers not heating. Two geysers give lukewarm water", False),
    ("geysers still giving cold water", "Hostel B geysers not heating. Two geysers give lukewarm water", True),
    ("lights flickering again on the walkway", "Flickering lights on Main Walkway. Lights flicker at night", True),
    ("water collecting on the floor after mopping", "Ice on the steps. Thin ice, slippery", False),
])
def test_similarity_separates_same_and_different_problems(report, issue, same):
    sim, reason = dup.score(report, issue)
    assert (dup.decide(sim) in ("likely", "possible")) is same, (sim, reason)
    assert reason


def test_thresholds():
    assert dup.decide(0.85) == "likely" and dup.decide(0.6) == "possible" and dup.decide(0.3) == "new"


def _draft(svc, text):
    return svc.draft_report(text)


def test_draft_links_the_same_problem(seeded):
    svc, ids = seeded
    d = _draft(svc, "North entrance steps are slippery again, salted at 7")
    assert d["duplicate"]["decision"] == "likely" and d["duplicate"]["issue_id"] == ids["ne"]
    assert d["duplicate"]["method"] == "similarity" and d["duplicate"]["reason"]


def test_draft_spots_a_different_problem_at_the_same_place(seeded):
    svc, ids = seeded
    d = _draft(svc, "Hostel B geyser keeps tripping the breaker and sparking")
    assert d["duplicate"]["decision"] == "new" and d["duplicate"]["issue_id"] == ids["geyser"]


def test_no_duplicate_check_without_an_open_issue_of_that_type(seeded):
    svc, _ = seeded
    assert _draft(svc, "Mess ramp is icy")["duplicate"] is None
    assert _draft(svc, "The entrance is icy")["duplicate"] is None  # place unclear: the worker chooses first


def test_ai_decides_close_calls(seeded):
    svc, ids = seeded
    # Two open lighting issues at Main Walkway make the call close.
    for rid, obs in [("l1", "Lamp post near the library is dead"), ("l2", "Lights flickering along the walkway")]:
        svc.confirm_update({"request_id": rid, "location_id": "main-walkway", "category": "lighting",
                            "observation": obs, "status": "open", "author": "T"})
    open_lights = {i["title"]: i["issue_id"] for i in svc.list_issues() if i["category"] == "lighting"}
    asked = []

    def compare(report, issues):
        asked.append([i["issue_id"] for i in issues])
        return [{"issue_id": open_lights["Lights flickering along the walkway"], "same_probability": 0.92,
                 "reason": "both describe flickering lights"},
                {"issue_id": open_lights["Lamp post near the library is dead"], "same_probability": 0.1,
                 "reason": "a dead lamp post is different"}]

    svc.llm.compare_duplicates = compare
    d = _draft(svc, "Main walkway lights are out again")
    assert asked and len(asked[0]) == 2
    assert d["duplicate"]["method"] == "ai" and d["duplicate"]["decision"] == "likely"
    assert d["duplicate"]["issue_id"] == open_lights["Lights flickering along the walkway"]
    assert [c["similarity"] for c in d["duplicate"]["candidates"]] == [0.92, 0.1]


def test_ai_failure_keeps_the_similarity_decision(seeded):
    svc, _ = seeded
    svc.llm.compare_duplicates = lambda report, issues: None
    d = _draft(svc, "Hostel B geysers lukewarm again")
    assert d["duplicate"]["method"] == "similarity" and d["duplicate"]["decision"] in ("likely", "possible")


def test_cold_geyser_is_the_same_as_not_heating(seeded):
    svc, _ = seeded
    d = svc.draft_report("Geyser in Hostel B is cold.")
    assert d["duplicate"] and d["duplicate"]["decision"] in ("likely", "possible"), d["duplicate"]
    assert d["duplicate"]["title"].startswith("Hostel B geysers")
