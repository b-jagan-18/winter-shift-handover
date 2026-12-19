"""The rule-based fallback is what crews see whenever Bedrock is unavailable, so its output must be clean."""
import pytest

from wsh.llm import RuleBasedLLM

rules = RuleBasedLLM()

CASES = [
    ("North doors are slippery again. We sanded them at 21:15 but salt is running out.",
     dict(category="slippery_surface", observation="North doors are slippery again", action_taken="Sanded them",
          action_time="21:15", remaining_concern="Salt is running out", suggested_status="open")),
    ("north doors slippery again we sanded them at 21:15 but salt running out",
     dict(observation="North doors slippery again", action_taken="Sanded them", action_time="21:15",
          remaining_concern="Salt running out", suggested_status="open")),
    ("Thick fog at the loading bay, can't see the vans. Put out cones at 5:40 am.",
     dict(category="low_visibility", action_taken="Put out cones", action_time="5:40 am",
          remaining_concern="", suggested_status="monitoring")),
    ("Mess ramp icy, sanded at 7:00",
     dict(observation="Mess ramp icy", action_taken="Sanded", action_time="7:00", suggested_status="monitoring")),
    ("Pipe frozen in the hostel C washroom, wrapped it and called the plumber at 10 am, still no water",
     dict(category="plumbing", observation="Pipe frozen in the hostel C washroom",
          action_taken="Wrapped it and called the plumber", remaining_concern="Still no water", suggested_status="open")),
    ("Main walkway is dry now, all clear.", dict(action_taken="", suggested_status="resolved")),
    ("Hostel B geyser still gives cold water after the electrician left. Students complaining.",
     dict(category="heating", action_taken="", remaining_concern="Students complaining", suggested_status="open")),
]


@pytest.mark.parametrize("text,expected", CASES, ids=[c[0][:30] for c in CASES])
def test_rule_extraction(text, expected):
    out = rules.extract_report(text)
    for key, value in expected.items():
        assert out[key] == value, f"{key}: {out[key]!r} != {value!r}"


def test_mentions_and_two_concerns():
    out = rules.extract_report("North entrance is icy again. We salted it around 6:30, but it was slippery "
                               "by the end of the shift. Salt supplies are low.")
    assert out["also_mentions"] == ["supplies"]
    assert out["remaining_concern"] == "It was slippery by the end of the shift; Salt supplies are low"


@pytest.mark.parametrize("text", ["", "   ", "!!!", "a" * 2000, "12:30", "salted"])
def test_odd_input_never_crashes(text):
    out = rules.extract_report(text)
    assert set(out) >= {"category", "observation", "action_taken", "action_time", "remaining_concern", "suggested_status"}


def test_rules_pass_the_realistic_eval_set():
    """The same 15 messy, Hinglish, multi-issue and injection reports used to evaluate Bedrock."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("bedrock_eval", Path(__file__).resolve().parents[1] / "eval" / "bedrock_eval.py")
    ev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ev)
    failures = {text: ev.check(rules.extract_report(text), expect) for text, expect in ev.CASES}
    assert {t: p for t, p in failures.items() if p} == {}


def test_hinglish_clock_time_is_split_from_the_action_and_low_salt_is_a_concern():
    from wsh.llm import RuleBasedLLM

    ex = RuleBasedLLM().extract_report("Mess ramp pe bahut fisal raha hai, namak dala 7 baje but abhi bhi slippery. Salt almost khatam.")
    assert ex["action_taken"] == "Namak dala"
    assert ex["action_time"] == "7:00"
    assert "khatam" in ex["remaining_concern"].lower()
    assert ex["suggested_status"] == "open"


@pytest.mark.parametrize("text, want", [
    ("Maintenance Store Room door is stuck and staff cannot access equipment.", "other"),
    ("Water collecting near South Entrance and making the ground slippery.", "slippery_surface"),
    ("Water dripping from the ceiling near Main Walkway, making the floor wet.", "slippery_surface"),
    ("Pipe frozen in hostel C washroom, no water", "plumbing"),
    ("The tap in the hostel b washroom is leaking", "plumbing"),
    ("Mess ramp is frozen again", "slippery_surface"),
])
def test_water_is_not_automatically_a_pipe_problem(text, want):
    """Tester bug #2: water or a jammed door must not be filed as a pipe problem."""
    from wsh.llm import RuleBasedLLM

    assert RuleBasedLLM().extract_report(text)["category"] == want
