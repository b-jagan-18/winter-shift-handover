from wsh.api import load_locations

dirs = load_locations()


def test_exact_alias_matches():
    r = dirs.resolve("The entrance by the library is icy again")
    assert r.status == "matched" and r.location_id == "north-entrance"


def test_name_matches_case_and_punctuation():
    assert dirs.resolve("NORTH ENTRANCE: slippery!!").location_id == "north-entrance"


def test_two_places_in_one_report_is_ambiguous():
    r = dirs.resolve("North doors and the loading bay are both icy")
    assert r.status == "ambiguous"
    assert {c["location_id"] for c in r.candidates} == {"north-entrance", "loading-area"}


def test_typo_is_only_a_candidate_never_auto_matched():
    r = dirs.resolve("nort entrence is slippery")
    assert r.status == "ambiguous"
    assert r.candidates[0]["location_id"] == "north-entrance"
    assert r.location_id is None


def test_unknown_place():
    r = dirs.resolve("It is very cold today")
    assert r.status == "unknown" and r.candidates == []


def test_longer_alias_beats_contained_shorter_one():
    # "north door" is inside "north doors"; must still be one place
    assert dirs.resolve("north doors frozen").location_id == "north-entrance"
