"""Is a new report the same problem as an open issue at that place, or a different one?

Every open issue at the same place is compared. Each gets a similarity score from 0 to 1:
  - a base of 0.40 for the same type of issue, or 0.25 for a different type;
  - +0.35 if both describe the same specific condition (a leak, a frozen pipe, flickering lights),
    or -0.25 if they clearly describe different ones (no hot water vs a geyser that keeps tripping);
  - +0.15 if the report says the problem is back or continuing ("again", "still");
  - up to +0.20 for shared wording.

A condition the report says is absent or over ("no ice on the steps", "fog has cleared", "lights stopped
flickering", "barf nahi hai") is not a new occurrence of it. A report whose only matching condition has
cleared is an update to that issue (it may be resolved); a report about some other active condition that
merely says the old one is gone is a different problem.

The decision uses fixed thresholds: 0.70 or more is "likely" the same problem, 0.45 to 0.70 is
"possible", and below 0.45 is "new" (a different problem). For close calls (two or more open issues
of that type at the place, or a score between the thresholds) the AI compares the actual descriptions
and its judgement is used when it is confident. It is always a suggestion: the worker decides.
"""
from __future__ import annotations

import re

from .locations import canon

LIKELY = 0.70
POSSIBLE = 0.45

# Specific conditions within an issue type. Two reports with no condition in common are likely
# different problems even at the same place.
CONDITIONS = [
    ("ice", r"\b(ic[ey]|iced|black ice|frost\w*|snow|slipp\w*|fisal\w*|barf|refroze|frozen again|jam gaya)\b"),
    ("wet floor", r"\b(wet|puddle\w*|water (?:collect\w*|pool\w*|on the (?:floor|ground))|paani jama|geela)\b"),
    ("leak", r"\b(leak\w*|drip\w*|seep\w*|tapk\w*|tapak\w*)\b"),
    ("frozen pipe", r"\b(frozen pipe|pipe\w* (?:is |are )?frozen|burst|no water|water (?:flow )?(?:has )?stopped)\b"),
    ("no hot water", r"\b(cold water|lukewarm|not heating|no hot water|garam nahi|thanda|not getting hot|heater\w* (?:off|not)|"
                     r"(?:geysers?|heaters?|boilers?|radiators?|showers?|hot water)(?: \w+){0,5}? (?:is |are |was |were |still |stays? )*"
                     r"(?:cold|not working|off|dead))\b"),
    ("tripping", r"\b(trip\w*|breaker\w*|spark\w*|shock\w*|burning smell)\b"),
    ("flickering", r"\b(flicker\w*)\b"),
    ("lights out", r"\b((?:flood ?)?(?:lights?|lamps?|lamp posts?|bulbs?)(?: \w+){0,3} (?:out|off|not working|dead|broken|fused)|"
                   r"dark|andhera|fused|no light)\b"),
    ("fog", r"\b(fog\w*|mist\w*|kohra|dhund\w*|visibility|can'?t see)\b"),
    ("blocked", r"\b(block\w*|boxes|obstruct\w*|clutter\w*)\b"),
    ("jammed", r"\b(jammed|stuck|won'?t (?:open|close)|can'?t (?:open|get in)|lock\w*)\b"),
    ("damage", r"\b(crack\w*|broken glass|shatter\w*|dent\w*|hole)\b"),
    ("low stock", r"\b(low|running out|run out|almost (?:empty|finished|out)|khatam|left)\b"),
]
_STOP = set("""a an the is are was were be been of to in on at by for near and or it its this that there
again still now very some we i our they has have had not no but so with from after before up down out
also just more than then""".split())


# A condition mentioned only to say it isn't there, or is over. Checked inside one clause, so
# "no salt, steps are icy" still counts the ice.
_CLAUSE_RE = re.compile(r"[.;:!?,\n]|\b(?:but|so|and|though|however|because|while|lekin|par|aur|magar)\b", re.I)
# Just before the condition: "no ice", "no more ice", "not slippery", "isn't very icy", "stopped flickering".
_NEG_BEFORE = re.compile(
    r"\b(?:(?:no|without|zero|free of|koi)(?:\s+\w+)?|(?:no longer|not|isn'?t|aren'?t|wasn'?t|weren'?t|never|"
    r"stopped|nothing|nahi|nahin|nhi)(?:\s+\w+){0,2})\s*$", re.I)
# Just after it: "fog has cleared", "ice melted", "leak fixed", "puddle dried up", "ice-free", "barf nahi hai",
# "kohra chhat gaya". A "not" in between ("ice not cleared yet") keeps the condition active.
_CLEARED_AFTER = re.compile(
    r"^(?P<gap>(?:\s*-?\s*\w+){0,3}?)\s*-?\s*(?:has |have |is |are |was |were |got |now |all |completely |fully )*"
    r"(?:cleared|clear|gone|lifted|melted|stopped|fixed|resolved|repaired|dried|dry|removed|over|"
    r"free|normal|fine|ok|okay|good|went away|disappeared|"
    r"chhat gay\w*|hat gay\w*|pighal gay\w*|khatam(?: ho gay\w*)?|theek ho gay\w*|thik ho gay\w*|band ho gay\w*)\b", re.I)
# "barf nahi hai", "kohra ab nahi": not there. ("barf nahi hati", not removed, stays active.)
_NAHI_AFTER = re.compile(r"^\s+(?:ab\s+)?(?:nahi|nahin|nhi)(?:\s+(?:hai|hain|he|h|tha|thi)\b|\s*$)", re.I)
# "No salt left" means the stock ran out: a "no" never clears these.
_NEVER_CLEARED = {"low stock"}
_STILL_NOT = re.compile(r"\b(?:not|n'?t|never|nahi|nahin|nhi|yet)\b", re.I)


def _cleared(clause: str, start: int, end: int) -> bool:
    if _NEG_BEFORE.search(clause[:start]):
        return True
    after = clause[end:]
    if _NAHI_AFTER.match(after):
        return True
    m = _CLEARED_AFTER.match(after)
    return bool(m) and not _STILL_NOT.search(m.group("gap"))


def condition_states(text: str) -> tuple[set[str], set[str]]:
    """(active, cleared): conditions the text describes as present, and ones it says are absent or over.
    A condition mentioned both ways ("the leak was fixed but it's dripping again") counts as active."""
    active, cleared = set(), set()
    for clause in _CLAUSE_RE.split(text or ""):
        if not clause or not clause.strip():
            continue
        for name, pat in CONDITIONS:
            for m in re.finditer(pat, clause, re.I):
                gone = name not in _NEVER_CLEARED and _cleared(clause, m.start(), m.end())
                (cleared if gone else active).add(name)
    return active, cleared - active


def conditions(text: str) -> set[str]:
    """Every condition the text talks about, present or cleared (what an issue is about)."""
    active, cleared = condition_states(text)
    return active | cleared


def _active_text(text: str) -> str:
    """The text without the words of conditions it says are absent, so "no ice" shares no words with "ice"."""
    kept = []
    for clause in _CLAUSE_RE.split(text or ""):
        if not clause:
            continue
        spans = [(m.start(), m.end()) for name, pat in CONDITIONS for m in re.finditer(pat, clause, re.I)
                 if name not in _NEVER_CLEARED and _cleared(clause, m.start(), m.end())]
        for a, b in sorted(spans, reverse=True):
            clause = clause[:a] + " " + clause[b:]
        kept.append(clause)
    return " ".join(kept)


def _words(text: str, place_words: set[str]) -> set[str]:
    return {w for w in canon(text or "").split() if len(w) > 2 and w not in _STOP and w not in place_words}


CONTINUING_RE = re.compile(r"\b(again|still|back|returned|came back|phir se|fir se|abhi bhi|ab bhi)\b", re.I)


def score(report_text: str, issue_text: str, place_words: set[str] = frozenset(),
          same_type: bool = True) -> tuple[float, str]:
    """(similarity 0-1, reason) for a report against one open issue at the same place."""
    return _score(report_text, issue_text, place_words, same_type)[:2]


def score_details(report_text: str, issue_text: str, place_words: set[str] = frozenset(),
                  same_type: bool = True) -> dict:
    """score() plus whether the report says that issue's condition has cleared (a resolution update)."""
    sim, reason, clears = _score(report_text, issue_text, place_words, same_type)
    return {"similarity": sim, "reason": reason, "clears": clears}


def _score(report_text, issue_text, place_words, same_type) -> tuple[float, str, bool]:
    s = 0.40 if same_type else 0.25
    rc, gone = condition_states(report_text)
    ic = conditions(issue_text)
    shared, cleared_here = rc & ic, (gone & ic) - rc
    clears = False
    if shared:
        s += 0.35
        reason = "both describe " + " and ".join(sorted(shared))
    elif rc and ic:
        s -= 0.25
        reason = f"this report is about {', '.join(sorted(rc))}; that issue is about {', '.join(sorted(ic))}"
        if cleared_here:
            reason += f"; the report says the {_and(cleared_here)} is gone, so that issue may be resolved"
    elif cleared_here:
        # Only says that issue's condition is over ("fog has cleared"): an update to it, not a new problem.
        s += 0.35
        clears = True
        reason = f"the report says the {_and(cleared_here)} has cleared: an update to that issue"
    elif gone and ic:
        s -= 0.10
        reason = f"the report says there is no {_and(gone)}; that issue is about {_and(ic)}"
    else:
        reason = "same place and type" if same_type else "same place"
    # "Again"/"still" is evidence only about the same condition (or when the report names none):
    # "still wet" in a wet-floor report says nothing about an ice issue.
    if CONTINUING_RE.search(report_text or "") and (shared or not rc) and not (clears or (gone and not rc)):
        s += 0.15
        if not shared:
            reason += "; the report says it's back or continuing"
    a, b = _words(_active_text(report_text), place_words), _words(issue_text, place_words)
    if a and b:
        overlap = len(a & b) / len(a | b)
        s += 0.20 * min(1.0, overlap * 3)
    return round(max(0.0, min(1.0, s)), 2), reason, clears


def _and(names: set[str]) -> str:
    return " and ".join(sorted(names))


def decide(confidence: float) -> str:
    return "likely" if confidence >= LIKELY else "possible" if confidence >= POSSIBLE else "new"
