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


# ---------- negation: a condition that is absent or over is not a new occurrence of it ----------
ICE = "Ice on North Entrance steps. Thin ice on the steps. Still slippery"
FOG = "Fog at the loading area. Visibility very low"
FLICKER = "Flickering lights on Main Walkway. Lights flicker at night"


@pytest.mark.parametrize("text, active, cleared", [
    ("Ice on the steps again", {"ice"}, set()),                                  # active
    ("North Entrance floor is wet after cleaning. No ice on the steps.", {"wet floor"}, {"ice"}),
    ("The steps are no longer slippery", set(), {"ice"}),
    ("steps are ice-free now", set(), {"ice"}),
    ("Ice on the steps has melted", set(), {"ice"}),
    ("Ice not cleared yet on the steps", {"ice"}, set()),                        # "not cleared" keeps it active
    ("No one salted the icy steps", {"ice"}, set()),                              # "no" about someone else
    ("Fog has cleared at the loading area", set(), {"fog"}),
    ("Loading area visibility fine now, no fog", set(), {"fog"}),
    ("Walkway lights stopped flickering", set(), {"flickering"}),
    ("Tap is not leaking anymore", set(), {"leak"}),
    ("barf nahi hai steps pe", set(), {"ice"}),                                   # Hinglish
    ("kohra chhat gaya loading area mein", set(), {"fog"}),
    ("paani nahi tapak raha", set(), {"leak"}),
    ("barf nahi hati abhi", {"ice"}, set()),                                      # not removed: still there
    ("geyser garam nahi ho raha", {"no hot water"}, set()),                       # "nahi" is the problem itself
    ("Still slippery, no salt left", {"ice", "low stock"}, set()),                # no salt left = ran out
    ("The leak was fixed but it's dripping again", {"leak"}, set()),             # mentioned both ways: active
])
def test_condition_states_read_negation(text, active, cleared):
    assert dup.condition_states(text) == (active, cleared)


def test_negated_condition_does_not_match_the_issue():
    """The live bug: 'No ice' scored 79% against the ice issue."""
    d = dup.score_details("North Entrance floor is wet after cleaning. No ice on the steps.", ICE)
    assert dup.decide(d["similarity"]) == "new", d
    assert not d["clears"]
    assert "wet floor" in d["reason"] and "ice is gone" in d["reason"]  # the explanation matches the evidence


@pytest.mark.parametrize("report, issue", [
    ("Fog has cleared at the loading area", FOG),
    ("Walkway lights stopped flickering", FLICKER),
    ("No ice on the north entrance steps now, salt worked", ICE),
    ("kohra chhat gaya", FOG),
])
def test_resolution_report_links_to_the_issue(report, issue):
    d = dup.score_details(report, issue)
    assert dup.decide(d["similarity"]) in ("likely", "possible") and d["clears"], d
    assert "cleared" in d["reason"]


@pytest.mark.parametrize("report, issue", [
    ("North entrance steps icy again", ICE),
    ("Ice is back on the steps after it melted yesterday", ICE),
    ("fog still thick at the loading area", FOG),
    ("lights flickering again on the walkway", FLICKER),
])
def test_genuine_recurring_problem_still_matches(report, issue):
    d = dup.score_details(report, issue)
    assert dup.decide(d["similarity"]) == "likely" and not d["clears"], d
    assert d["reason"].startswith("both describe")


def test_negated_other_condition_is_not_evidence():
    sim, reason = dup.score("no leak, just water on the floor", "Frozen pipe in Hostel B. Pipe frozen, no water")
    assert "leak" not in reason or "no leak" in reason
    assert dup.decide(sim) == "new"


def test_draft_with_no_ice_is_a_new_problem(seeded):
    svc, ids = seeded
    d = svc.draft_report("North Entrance floor is wet after cleaning. No ice on the steps.")
    assert d["duplicate"]["issue_id"] == ids["ne"]
    assert d["duplicate"]["decision"] == "new" and d["duplicate"]["similarity"] < dup.POSSIBLE, d["duplicate"]
    assert d["duplicate"]["clears"] is False


def test_draft_saying_fog_cleared_is_an_update_to_the_fog_issue(seeded):
    svc, ids = seeded
    d = svc.draft_report("Fog has cleared at the loading area, visibility is fine now")
    assert d["duplicate"]["issue_id"] == ids["fog"] and d["duplicate"]["decision"] == "likely"
    assert d["duplicate"]["clears"] is True


def test_ai_prompt_explains_negation():
    from wsh.llm import DUPLICATE_PROMPT
    assert "no ice" in DUPLICATE_PROMPT and "NOT a new occurrence" in DUPLICATE_PROMPT


# ---------- a location chosen by hand gets the same check ----------
def _place(svc, location_id, text, category, **extra):
    return svc.check_place({"text": text, "location_id": location_id, "category": category, **extra})


def test_place_check_uses_the_chosen_location(seeded):
    svc, ids = seeded
    text = "Fog near the gate, can't see the trucks. Cones placed."
    first = svc.draft_report(text)
    assert first["duplicate"] is None or first["duplicate"]["issue_id"] != ids["ne"]
    r = _place(svc, "loading-area", text, "low_visibility")
    assert r["duplicate"]["issue_id"] == ids["fog"] and r["duplicate"]["decision"] == "likely"
    r = _place(svc, "north-entrance", text, "low_visibility")
    assert all(l["location_name"] == "North Entrance" for l in r["link_candidates"])
    # The ice issue is a different problem from fog: never chosen on its type or place alone.
    assert r["duplicate"]["issue_id"] == ids["ne"] and r["duplicate"]["decision"] == "new"


def test_place_check_with_no_issues_there(seeded):
    svc, _ = seeded
    r = _place(svc, "south-entrance", "Ice on the south entrance steps", "slippery_surface")
    assert r["link_candidates"] == [] and r["duplicate"] is None


def test_place_check_with_several_candidates_picks_on_evidence(seeded):
    svc, _ = seeded
    for rid, obs in [("l1", "Lamp post near the library is dead"), ("l2", "Lights flickering along the walkway")]:
        svc.confirm_update({"request_id": rid, "location_id": "main-walkway", "category": "lighting",
                            "observation": obs, "status": "open", "author": "T"})
    svc.llm.compare_duplicates = lambda report, issues: None  # no AI: the similarity decision stands
    r = _place(svc, "main-walkway", "lights flickering again", "lighting")
    assert len([l for l in r["link_candidates"] if l["category"] == "lighting"]) == 2
    assert r["duplicate"]["title"] == "Lights flickering along the walkway"
    assert [c["title"] for c in r["duplicate"]["candidates"]][0] == "Lights flickering along the walkway"


def test_place_check_uses_the_edited_fields(seeded):
    svc, ids = seeded
    # The source text is vague; the worker's edited observation says what it is.
    r = _place(svc, "north-entrance", "North entrance problem", "slippery_surface",
               observation="Steps icy again near the door")
    assert r["duplicate"]["issue_id"] == ids["ne"] and r["duplicate"]["decision"] == "likely"


def test_place_check_rejects_unknown_place(seeded):
    from wsh.models import ValidationError
    svc, _ = seeded
    with pytest.raises(ValidationError):
        _place(svc, "nowhere", "Ice", "slippery_surface")


def test_still_about_another_condition_is_not_continuing_evidence():
    """Live: the AI wrote the concern "Still wet"; the explanation claimed the ice was back or continuing."""
    report = "North Entrance floor is wet after cleaning. No ice on the steps. The North Entrance floor is wet after cleaning. Still wet"
    d = dup.score_details(report, ICE)
    assert dup.decide(d["similarity"]) == "new"
    assert "back or continuing" not in d["reason"], d["reason"]
    # but "still" about the same condition is still evidence
    assert "both describe ice" in dup.score_details("steps still icy", ICE)["reason"]
    assert "back or continuing" in dup.score("it's back again", ICE)[1]
