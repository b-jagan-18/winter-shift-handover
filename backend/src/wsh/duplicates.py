"""Is a new report the same problem as an open issue at that place, or a different one?

Every open issue at the same place is compared. Each gets a similarity score from 0 to 1:
  - a base of 0.40 for the same type of issue, or 0.25 for a different type;
  - +0.35 if both describe the same specific condition (a leak, a frozen pipe, flickering lights),
    or -0.25 if they clearly describe different ones (no hot water vs a geyser that keeps tripping);
  - +0.15 if the report says the problem is back or continuing ("again", "still");
  - up to +0.20 for shared wording.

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
    ("leak", r"\b(leak\w*|drip\w*|seep\w*|tapk\w*)\b"),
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


def conditions(text: str) -> set[str]:
    return {name for name, pat in CONDITIONS if re.search(pat, text or "", re.I)}


def _words(text: str, place_words: set[str]) -> set[str]:
    return {w for w in canon(text or "").split() if len(w) > 2 and w not in _STOP and w not in place_words}


CONTINUING_RE = re.compile(r"\b(again|still|back|returned|came back|phir se|fir se|abhi bhi|ab bhi)\b", re.I)


def score(report_text: str, issue_text: str, place_words: set[str] = frozenset(),
          same_type: bool = True) -> tuple[float, str]:
    """(similarity 0-1, reason) for a report against one open issue at the same place."""
    s = 0.40 if same_type else 0.25
    rc, ic = conditions(report_text), conditions(issue_text)
    shared = rc & ic
    if shared:
        s += 0.35
        reason = "both describe " + " and ".join(sorted(shared))
    elif rc and ic:
        s -= 0.25
        reason = f"this report is about {', '.join(sorted(rc))}; that issue is about {', '.join(sorted(ic))}"
    else:
        reason = "same place and type" if same_type else "same place"
    if CONTINUING_RE.search(report_text or ""):
        s += 0.15
        if not shared:
            reason += "; the report says it's back or continuing"
    a, b = _words(report_text, place_words), _words(issue_text, place_words)
    if a and b:
        overlap = len(a & b) / len(a | b)
        s += 0.20 * min(1.0, overlap * 3)
    return round(max(0.0, min(1.0, s)), 2), reason


def decide(confidence: float) -> str:
    return "likely" if confidence >= LIKELY else "possible" if confidence >= POSSIBLE else "new"
