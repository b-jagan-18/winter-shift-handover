import pytest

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


@pytest.mark.parametrize("text, want", [
    ("The geysers near Hostel B are not working.", "hostel-b-geysers"),
    ("geysers in hostel b are cold", "hostel-b-geysers"),
    ("Several boxes are blocking the loading areas.", "loading-area"),
    ("The pathway near the Northern entrance is covered with ice.", "north-entrance"),
    ("Southern entrance doors are icy", "south-entrance"),
])
def test_variants_of_known_places_match(text, want):
    """Tester bug #1: plurals, 'Northern', and any word order still find the place."""
    r = dirs.resolve(text)
    assert r.status == "matched" and r.location_id == want


def test_one_clear_typo_match_is_suggested_but_not_trusted():
    r = dirs.resolve("Loding area is foggy")
    assert r.status == "ambiguous" and r.suggested_id == "loading-area"
    assert dirs.resolve("The entrance is icy").suggested_id is None  # north or south: the worker chooses


def test_fuzzy_needs_name_words_not_little_words():
    from wsh.api import load_locations
    d = load_locations()
    assert d.resolve("near the hostel is icy").status == "unknown"
    assert d.resolve("hostel is cold").candidates == []
    # real typos still match
    r = d.resolve("Loding area foggy")
    assert r.candidates and r.candidates[0]["location_id"] == "loading-area"
    assert d.resolve("hostel b geyser broken").location_id == "hostel-b-geysers"
