"""What the app does: draft a report, confirm it, hand over, answer questions.

Human in control: draft_report() never saves. Only confirm_update() and
set_status(), called with explicit worker input, change any record.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

from . import duplicates as dup
from . import metrics
from .locations import LocationDirectory, canon
from .memory import InMemoryMemory, PlaceMemory, clean_phrase, extract_place_phrase
from .models import (
    CATEGORIES, MAX_TEXT, STATUSES, Conflict, Issue, NotFound, StaleWrite, Update, ValidationError, now_iso,
)

STOPWORDS = set(
    "a an the is are was were be been of to in on at by for near and or what whats what's which "
    "still any has have had this that it its there anything something who did do does open "
    "issue issues reported report before".split()
)
NOT_FOUND_ANSWER = "I don't have a saved report about that."
ALL_CLEAR_HANDOVER = ("All clear: there are no open issues right now, so nothing needs attention at the start of "
                      "this shift. If anything has changed, report it so the next crew knows.")
SUMMARY_TTL_S = 600.0
# Questions about the whole site rather than one place or problem.
GENERAL_RE = re.compile(
    r"\b(open|still|status|summar\w*|overview|urgent\w*|priorit\w*|first|danger\w*|safe\w*|unsafe|risk\w*|"
    r"hazard\w*|anything|everything|all|problems?|issues?|pending|outstanding|attention|worry|concern\w*|"
    r"going on|campus|site|handover|koi|kya|sab|kuch|dikkat|pareshani)\b", re.I)
# Questions about a recent time window.
RECENT_RE = re.compile(r"\b(last night|tonight|today|this morning|morning|night|evening|yesterday|recent\w*|latest|"
                       r"new|shift|crew|happened|abhi|aaj|kal raat|raat)\b", re.I)
# Status words in a question ("which issues are resolved?").
STATUS_FILTERS = [
    ("resolved", r"\b(resolved|fixed|closed|solved|cleared|sorted)\b"),
    ("monitoring", r"\b(monitor\w*|watch\w*|keep(?:ing)? an eye)\b"),
    ("open", r"\b(open|unresolved|pending|outstanding|not (?:yet )?(?:fixed|resolved)|still)\b"),
]
# Words asking for a complete list or a count.
ALL_RE = re.compile(r"\b(all|every|everything|total|count|how many|number of|list|regardless|summar\w*|overview|"
                    r"across|whole|entire|saved|sab|saare|kitne)\b", re.I)


_MONTHS = {m: n for n, names in enumerate([("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
                                            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
                                            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
                                            ("dec", "december")], start=1) for m in names}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_IST = timezone(timedelta(hours=5, minutes=30))


def _calendar_day(q: str, now: datetime) -> tuple[datetime, str] | None:
    """'December 18, 2026' / '18 Dec' / '18th december' / '18/12' / '18-12-2026' / 'on the 18th' -> (IST midnight, label)."""
    today = now.astimezone(_IST)
    day = month = year = None
    m = (re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RE})\b\.?(?:,?\s+(\d{{4}}))?", q)
         or re.search(rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", q))
    if m:
        a, b, y = m.groups()
        day, month = (int(a), _MONTHS[b]) if a.isdigit() else (int(b), _MONTHS[a])
        year = int(y) if y else None
    else:
        m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", q)  # day/month, as written in India
        if m and not re.search(r"\d\s*(?:am|pm)\b", q[m.end():m.end() + 4]):
            day, month = int(m.group(1)), int(m.group(2))
            year = int(m.group(3)) if m.group(3) else None
            if year is not None and year < 100:
                year += 2000
        else:
            m = re.search(r"\bon\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", q)
            if m:
                day, month = int(m.group(1)), today.month
    if day is None:
        return None
    try:
        start = datetime(year or today.year, month, day, tzinfo=_IST)
    except ValueError:
        return None
    if year is None and start > today:
        start = start.replace(year=start.year - 1)  # "18 Dec" asked in January means last December
    return start, f"on {start.day} {start:%b} {start.year}"


def _time_window(q: str, now: datetime) -> tuple[datetime | None, datetime | None, str]:
    """A question's time filter -> (from, until, description). until=None means up to now.
    Handles calendar dates, 'today', 'yesterday', 'last night', 'last N hours/days', 'this week'."""
    midnight = now.astimezone(_IST).replace(hour=0, minute=0, second=0, microsecond=0)
    day = _calendar_day(q, now)
    if day:
        return day[0], day[0] + timedelta(days=1), day[1]
    m = re.search(r"\b(?:last|past|previous)\s+(\d{1,3})\s*(hours?|hrs?|h|days?|d|minutes?|mins?)\b", q)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = timedelta(days=n) if unit.startswith("d") else timedelta(minutes=n) if unit.startswith("m") else timedelta(hours=n)
        return now - delta, None, f"in the last {n} {unit}"
    if re.search(r"\b(today|aaj)\b", q):
        return midnight, None, f"today ({midnight.day} {midnight:%b} {midnight.year})"
    if re.search(r"\b(last night|tonight|kal raat|overnight)\b", q):
        return midnight - timedelta(hours=6), None, "since 6 PM yesterday"
    if re.search(r"\b(yesterday|kal)\b", q):
        y = midnight - timedelta(days=1)
        return y, midnight, f"yesterday ({y.day} {y:%b} {y.year})"
    if re.search(r"\b(this week|past week|last week)\b", q):
        return now - timedelta(days=7), None, "in the last 7 days"
    return None, None, ""


STATUS_RE = re.compile(r"\b(open|resolved|fixed|safe|ok|okay|fine|clear|working|problem|issue|wrong)\b", re.I)
TOPIC_LABEL = {"slippery_surface": "ice or slippery surfaces", "low_visibility": "fog or visibility problems",
               "heating": "heating or hot-water problems", "plumbing": "pipe or tap problems",
               "lighting": "lighting problems", "supplies": "supply shortages", "other": "issues"}

# Words that make a time question about the site's work.
WORK_RE = re.compile(r"\b(happen\w*|crew|shift|new|latest|update\w*|done|did|report\w*|change\w*|fixed|"
                     r"treated|kiya|hua)\b", re.I)
# Everyday words for each issue type that the report-reading rules don't cover.
TOPIC_WORDS = [
    ("slippery_surface", r"\b(slip\w*|fall\w*|walk\w*|path\w*|snow|frozen)\b"),
    ("heating", r"\b(hot water|warm|garam|paani|shower|bath\w*)\b"),
    ("plumbing", r"\b(water|pipe\w*|tap\w*|leak\w*|drain\w*)\b"),
    ("lighting", r"\b(light\w*|dark\w*|bulb\w*|see at night)\b"),
    ("low_visibility", r"\b(fog\w*|see|visib\w*|deliver\w*|vans?|trucks?)\b"),
    ("supplies", r"\b(running low|run out|stock|left|enough|salt|sand|supply|supplies|namak)\b"),
]


_FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)
# Requests for writing, not questions about the site.
CREATIVE_RE = re.compile(r"^\s*(?:please\s+)?(?:write|compose|make|create|sing|tell me|give me)\b.{0,30}?"
                         r"\b(?:poems?|story|stories|jokes?|songs?|essay|haiku|rap|limerick)\b", re.I)

# Place words too general to say "there's no report about it" ("any ice on this side?").
_GENERIC_PLACE = {"side", "back", "front", "area", "floor", "wall", "corner", "stop", "place", "ground", "house",
                  "station", "plant", "store", "room", "field", "court", "center", "centre", "building", "block"}
# Words that never belong to the name of a thing ("is the library open?" -> "library").
_NOT_SUBJECT = STOPWORDS | {
    "is", "are", "was", "were", "be", "been", "anyone", "someone", "somebody", "who", "how", "why", "when", "where",
    "here", "there", "near", "around", "inside", "outside", "behind", "beside", "next", "from", "with", "about",
    "fix", "fixed", "fixing", "repair", "repaired", "check", "checked", "clean", "cleaned", "working", "work", "broken",
    "safe", "unsafe", "ok", "okay", "fine", "closed", "now", "right", "currently", "yet", "already", "please", "tell",
    "me", "us", "know", "can", "could", "should", "would", "will", "we", "you", "they", "our", "your", "my", "some",
    "problem", "problems", "wrong", "happening", "happened", "going", "on", "in", "at", "by", "the", "a", "an",
    "fire", "smoke", "today", "tonight", "yesterday", "morning", "night", "evening", "status", "update", "latest",
}


def _utc_iso(t: datetime) -> str:
    """The same ISO form the store writes ('2026-12-19T14:43:20+00:00'), so time-ordered keys compare right."""
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")

# "Salt is low", "running out of grit", "namak khatam": a supply word near a running-low word.
# Plain "low" is not enough ("low visibility" is about fog, not supplies).
_SUPPLY = r"(?:salt|sand|grit|supplies|supply|stock|fuel|blankets?|namak|ret|cleaner|bags?|chemicals?)"
_LOWWORD = r"(?:low|running low|running out|run out|out|almost (?:empty|finished|gone|out)|khatam|finished|short)"
LOW_SUPPLY_RE = re.compile(
    rf"\b{_SUPPLY}\b[^.;!?]{{0,40}}?\b{_LOWWORD}\b|\b(?:low on|running out of|run out of|out of|short of)\s+(?:\w+\s+){{0,2}}?{_SUPPLY}\b",
    re.I)


def _short_title(title, observation: str, limit: int = 60) -> str:
    """The AI's short title if it gave one, else the observation, cut at a word boundary (no mid-word cuts)."""
    text = (title if isinstance(title, str) and title.strip() else observation).strip()
    text = re.sub(r"\s+", " ", text).rstrip(" .")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return text[:1].upper() + text[1:] if text else observation[:limit]


def _parse_time(iso: str) -> datetime:
    try:
        t = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return datetime.fromtimestamp(0, timezone.utc)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _clean_text(text, field="text") -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{field} is required")
    text = text.strip()
    if len(text) > MAX_TEXT:
        raise ValidationError(f"{field} is longer than {MAX_TEXT} characters")
    return text


def _parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _stamp_after(previous: str) -> str:
    """Now, but strictly later than the issue's last change, so the timeline order always
    matches the order in which changes were actually saved (even after a retry)."""
    ts = datetime.now(timezone.utc)
    prev = _parse_time(previous)
    if ts <= prev:
        ts = prev + timedelta(microseconds=1)
    return ts.isoformat(timespec="microseconds")


class HandoverService:
    def __init__(self, store, locations: LocationDirectory, llm, memory: PlaceMemory | None = None):
        self.store = store
        self.locations = locations
        self.llm = llm
        self.memory = memory or PlaceMemory([InMemoryMemory()])
        # Handover summaries by data version + time window (see _summary_key). Cleared on every saved
        # report or status change; entries also expire, and only AI summaries are kept.
        self._summaries: dict[str, tuple[float, dict]] = {}

    # ---------- reporting ----------
    def draft_report(self, text) -> dict:
        text = _clean_text(text)
        extraction = self.llm.extract_report(text)
        resolution = self.locations.resolve(text)
        location = resolution.to_dict()
        place_phrase, remembered = "", []
        if resolution.status != "matched":
            # Unknown or unsure place: offer what the agent remembers. Only a truly unknown place
            # gets a phrase to learn, so a variant of a known name never becomes a nickname.
            place_phrase = extract_place_phrase(text) if resolution.status == "unknown" else ""
            remembered = [
                {**r, "name": self.locations.name_of(r["location_id"])}
                for r in self.memory.recall(text) if self.locations.get(r["location_id"])
            ]
            known = {c["location_id"] for c in location["candidates"]}
            location["candidates"] = [
                {"location_id": r["location_id"], "name": r["name"], "score": 1.0, "matched": r["phrase"], "source": "memory"}
                for r in remembered if r["location_id"] not in known
            ] + location["candidates"]
            if location["status"] == "unknown" and remembered:
                location["status"] = "remembered"
        missing = []
        if resolution.status != "matched":
            missing.append("location")
        links = self._links([c["location_id"] for c in location["candidates"]], extraction.get("category"))
        place_known = resolution.location_id or (remembered[0]["location_id"] if len({r["location_id"] for r in remembered}) == 1
                                                 else resolution.suggested_id)
        duplicate = self._duplicate_check(text, extraction, links, place_known) if place_known else None
        return {
            "source_text": text,
            "extraction": extraction,
            "location": location,
            "remembered_places": remembered,
            "suggested_location_id": (remembered[0]["location_id"] if len({r["location_id"] for r in remembered}) == 1
                                      else resolution.suggested_id),
            "place_phrase": place_phrase,
            "link_candidates": links,
            "duplicate": duplicate,
            "missing_fields": missing,
            # The worker must look at it before saving if anything is uncertain.
            "needs_confirmation": bool(missing or links),
            "llm": getattr(self.llm, "name", "unknown"),
        }

    def _links(self, location_ids: list[str], category: str | None) -> list[dict]:
        """Issues a report at these places could join: every unresolved one, and resolved ones of the same
        type (joining those reopens them). Same type first, then open before resolved."""
        links = []
        issues = self.store.list_issues()
        for loc_id in location_ids:
            for issue in issues:
                if issue.location_id != loc_id:
                    continue
                same_kind = issue.category == category
                if issue.status != "resolved" or same_kind:
                    links.append({
                        "issue_id": issue.issue_id,
                        "title": issue.title,
                        "status": issue.status,
                        "location_name": self.locations.name_of(issue.location_id),
                        "category": issue.category,
                        "report_count": issue.report_count,
                        "same_category": same_kind,
                        "would_reopen": issue.status == "resolved",
                    })
        links.sort(key=lambda link: (not link["same_category"], link["status"] == "resolved"))
        return links

    def check_place(self, payload: dict) -> dict:
        """The worker chose a different place on the review form: that place's issues and the duplicate
        check for it, with the same rules as the draft and the report as the worker has edited it."""
        location_id = payload.get("location_id")
        if not isinstance(location_id, str) or not self.locations.get(location_id):
            raise ValidationError("unknown location_id")
        text = _clean_text(payload.get("text") or "")
        category = payload.get("category")
        extraction = {"category": category, "observation": str(payload.get("observation") or "")[:2000],
                      "remaining_concern": str(payload.get("remaining_concern") or "")[:2000]}
        links = self._links([location_id], category)
        return {"location_id": location_id, "link_candidates": links,
                "duplicate": self._duplicate_check(text, extraction, links, location_id)}

    def _duplicate_check(self, text: str, extraction: dict, links: list[dict], place_id: str) -> dict | None:
        """Same problem as an open issue here, or a different one? Scores every open issue of the same type
        at the place, asks the AI on close calls, and applies the thresholds in duplicates.py."""
        same = [l for l in links if not l["would_reopen"] and
                self.store.get_issue(l["issue_id"]).location_id == place_id]
        if not same:
            return None
        loc = self.locations.get(place_id)
        place_words = set(canon(" ".join([loc.name, *loc.aliases])).split()) if loc else set()
        report = " ".join(filter(None, [text, extraction.get("observation"), extraction.get("remaining_concern")]))
        scored = []
        for link in same:
            ups = sorted(self.store.list_updates(link["issue_id"]), key=lambda u: u.created_at)[-3:]
            history = " ".join([link["title"]] + [f"{u.observation} {u.remaining_concern}" for u in ups])
            d = dup.score_details(report, history, place_words, same_type=link["same_category"])
            scored.append({"issue_id": link["issue_id"], "title": link["title"], "similarity": d["similarity"],
                           "reason": d["reason"], "clears": d["clears"], "_history": [u.observation for u in ups]})
        scored.sort(key=lambda c: -c["similarity"])
        method = "similarity"
        top = scored[0]["similarity"]
        second = scored[1]["similarity"] if len(scored) > 1 else 0.0
        close_call = (len(scored) > 1 and top - second < 0.2) or dup.POSSIBLE <= top < dup.LIKELY
        compare = getattr(self.llm, "compare_duplicates", None)
        if close_call and compare:
            judged = compare(report, [{"issue_id": c["issue_id"], "title": c["title"], "recent_reports": c["_history"]}
                                      for c in scored])
            if judged:
                by_id = {c["issue_id"]: c for c in scored}
                for j in judged:
                    c = by_id.get(j.get("issue_id"))
                    p = j.get("same_probability")
                    if c and isinstance(p, (int, float)) and 0 <= p <= 1:
                        c["similarity"], c["reason"] = round(float(p), 2), (j.get("reason") or c["reason"])[:200]
                scored.sort(key=lambda c: -c["similarity"])
                method = "ai"
        best = scored[0]
        return {"decision": dup.decide(best["similarity"]), "issue_id": best["issue_id"], "title": best["title"],
                "similarity": best["similarity"], "reason": best["reason"], "method": method,
                # The report says this issue's condition is over ("fog has cleared"): an update, maybe a resolution.
                "clears": best["clears"],
                "thresholds": {"likely": dup.LIKELY, "possible": dup.POSSIBLE},
                "candidates": [{k: c[k] for k in ("issue_id", "title", "similarity")} for c in scored]}

    def confirm_update(self, payload: dict) -> dict:
        request_id = payload.get("request_id")
        if not request_id:
            raise ValidationError("request_id is required")
        done = self.store.recall_request(request_id)
        if done:
            return {**done, "duplicate": True}

        location_id = payload.get("location_id")
        if not location_id or not self.locations.get(location_id):
            raise ValidationError("a known location_id is required")
        category = payload.get("category", "other")
        if category not in CATEGORIES:
            raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}")
        status = payload.get("status", "open")
        if status not in STATUSES:
            raise ValidationError(f"status must be one of {', '.join(STATUSES)}")
        observation = _clean_text(payload.get("observation"), "observation")
        author = _clean_text(payload.get("author") or "anonymous", "author")[:80]

        issue_id = payload.get("issue_id")
        new_issue = None
        if not issue_id:
            new_issue = Issue(location_id=location_id, category=category,
                              title=_short_title(payload.get("title"), observation))

        update = Update(
            issue_id=issue_id or new_issue.issue_id, kind="report", observation=observation, author=author,
            action_taken=(payload.get("action_taken") or "")[:300],
            action_time=(payload.get("action_time") or "")[:40],
            remaining_concern=(payload.get("remaining_concern") or "")[:300],
            status_after=status, source_text=(payload.get("source_text") or "")[:MAX_TEXT],
        )

        def load() -> Issue:
            if new_issue:
                return new_issue
            issue = self.store.get_issue(issue_id)
            if not issue:
                raise NotFound(f"issue {issue_id} not found")
            if issue.location_id != location_id:
                raise ValidationError("this update's location does not match the linked issue")
            return issue

        def apply(issue: Issue) -> None:
            update.created_at = _stamp_after(issue.updated_at)
            issue.status = status
            issue.report_count += 1
            issue.updated_at = update.created_at
            if update.action_taken:
                issue.last_action = update.action_taken
            issue.last_concern = update.remaining_concern

        issue = self._write_with_retry(load, apply)
        self.store.add_update(update)
        self._data_changed()
        result = {"issue": issue.to_dict(), "update": update.to_dict()}
        learned = self._learn_place(payload.get("place_phrase"), location_id, author)
        if learned:
            result["learned"] = learned
        self.store.remember_request(request_id, result)
        return result

    def _learn_place(self, phrase, location_id: str, author: str) -> dict | None:
        """Remember the worker's name for a place, only if the agent didn't already know it.
        Never blocks a save: a memory failure is logged and ignored."""
        phrase = clean_phrase(phrase)
        if not phrase:
            return None
        known = self.locations.resolve(phrase)
        if known.status == "matched":
            return None  # already an official name or alias
        if any(r["phrase"] == phrase and r["location_id"] == location_id for r in self.memory.recall(phrase)):
            return None  # already remembered for this place
        if not self.memory.learn(phrase, location_id, author):
            return None
        return {"phrase": phrase, "location_id": location_id, "location_name": self.locations.name_of(location_id),
                "memory": self.memory.name}

    def _write_with_retry(self, load, apply, attempts: int = 5) -> Issue:
        """Read, change and save an issue; if another worker saved it in between, start again from
        their version so both changes are kept. Each update is a separate history entry, so a retry
        never loses anyone's report."""
        for _ in range(attempts):
            issue = load()
            apply(issue)
            try:
                self.store.put_issue(issue)
                return issue
            except StaleWrite:
                continue
        raise Conflict("this issue is being updated by someone else right now; try again")

    def set_status(self, issue_id: str, payload: dict) -> dict:
        request_id = payload.get("request_id")
        if request_id:
            done = self.store.recall_request(request_id)
            if done:
                return {**done, "duplicate": True}
        status = payload.get("status")
        if status not in STATUSES:
            raise ValidationError(f"status must be one of {', '.join(STATUSES)}")
        note = (payload.get("note") or "").strip()[:MAX_TEXT] or f"Marked {status}"
        update = Update(issue_id=issue_id, kind="status", observation=note,
                        author=(payload.get("author") or "anonymous")[:80], status_after=status)

        def load() -> Issue:
            issue = self.store.get_issue(issue_id)
            if not issue:
                raise NotFound(f"issue {issue_id} not found")
            if issue.status == status:  # also catches a teammate who did it a moment earlier
                raise Conflict(f"issue is already {status}")
            return issue

        def apply(issue: Issue) -> None:
            update.created_at = _stamp_after(issue.updated_at)
            issue.status = status
            issue.updated_at = update.created_at

        issue = self._write_with_retry(load, apply)
        self.store.add_update(update)
        self._data_changed()
        result = {"issue": issue.to_dict(), "update": update.to_dict()}
        if request_id:
            self.store.remember_request(request_id, result)
        return result

    def get_issue(self, issue_id: str) -> dict:
        issue = self.store.get_issue(issue_id)
        if not issue:
            raise NotFound(f"issue {issue_id} not found")
        return {
            "issue": {**issue.to_dict(), "location_name": self.locations.name_of(issue.location_id)},
            "timeline": [u.to_dict() for u in self.store.list_updates(issue_id)],
        }

    def list_issues(self, status: str | None = None) -> list[dict]:
        if status and status not in STATUSES:
            raise ValidationError(f"status must be one of {', '.join(STATUSES)}")
        return [
            {**i.to_dict(), "location_name": self.locations.name_of(i.location_id), "priority": i.priority}
            for i in self.store.list_issues(status)
        ]

    # ---------- handover ----------
    def handover(self, since: str | None = None, hours: float = 12, with_summary: bool = True) -> dict:
        """The start-of-shift handover. with_summary=False skips the AI summary so the page can show the
        issue cards at once, then ask again for the summary."""
        now = datetime.now(timezone.utc)
        try:
            start = _parse_time(since) if since else now - timedelta(hours=hours)
        except (TypeError, ValueError) as e:
            raise ValidationError("since must be an ISO date-time") from e
        # Read each thing once: the issue list once; each open issue's timeline once (it serves the
        # cards, history, checks and recent changes); for resolved issues only the updates inside the
        # window, and nothing at all if the issue hasn't changed since the window began.
        all_issues = self.store.list_issues()
        open_issues = [i for i in all_issues if i.status != "resolved"]
        open_issues.sort(key=lambda i: i.updated_at, reverse=True)
        open_issues.sort(key=lambda i: -i.priority)  # stable: newest first within a priority
        timelines: dict[str, list[Update]] = {}

        unresolved, recent, history, checks, known_ids = [], [], [], [], set()
        for issue in open_issues:
            ups = timelines[issue.issue_id] = self.store.list_updates(issue.issue_id)
            known_ids.update(u.update_id for u in ups)
            latest = ups[-1] if ups else None
            unresolved.append({
                "issue_id": issue.issue_id, "title": issue.title, "status": issue.status,
                "category": issue.category, "location_name": self.locations.name_of(issue.location_id),
                "report_count": issue.report_count, "last_action": issue.last_action,
                "last_concern": issue.last_concern, "updated_at": issue.updated_at,
                "latest_update_id": latest.update_id if latest else None,
            })
            earlier = [u for u in ups if _parse_time(u.created_at) < start]
            history.extend({**u.to_dict(), "location_name": self.locations.name_of(issue.location_id)}
                           for u in earlier[-3:])
            checks.extend(self._suggested_checks(issue, ups))

        for issue in all_issues:
            if issue.issue_id in timelines:
                ups = timelines[issue.issue_id]
            elif _parse_time(issue.updated_at) >= start:
                ups = self.store.list_updates(issue.issue_id, since=_utc_iso(start))
            else:
                continue  # resolved and unchanged since the window began: nothing recent to read
            for u in ups:
                if _parse_time(u.created_at) >= start:
                    known_ids.add(u.update_id)
                    recent.append({**u.to_dict(), "location_name": self.locations.name_of(issue.location_id),
                                   "issue_title": issue.title})
        recent.sort(key=lambda u: u["created_at"], reverse=True)

        sections = {"unresolved": unresolved, "recent_changes": recent,
                    "relevant_history": history, "suggested_checks": checks}
        if not with_summary:
            return {**sections, "summary": None, "summary_cites": [], "engine": None, "summary_pending": True,
                    "window_start": start.isoformat(timespec="seconds"), "generated_at": now_iso()}
        if not unresolved:
            written = {"summary": ALL_CLEAR_HANDOVER, "cites": []}  # nothing open: no AI call needed
        else:
            written = self._cached_summary(sections, hours if not since else since)
        cites = [c for c in written.get("cites", []) if c in known_ids]
        summary = written.get("summary", "") if (cites or not unresolved) else ""
        if unresolved and not summary:
            summary = RuleBasedSummary.of(unresolved)
        return {**sections, "summary": summary, "summary_cites": cites,
                "engine": written.get("engine", "rules") if summary == written.get("summary") else "rules",
                "window_start": start.isoformat(timespec="seconds"), "generated_at": now_iso()}

    @staticmethod
    def _summary_key(sections: dict, window) -> str:
        """The data version a summary is based on: every open issue's id, status and last change, the
        recent and earlier reports it can see, and the time window. Any new report or status change
        gives a new key, so a stale summary is never shown."""
        import hashlib

        basis = {
            "window": str(window),
            "open": [(i["issue_id"], i["status"], i["updated_at"], i["report_count"]) for i in sections["unresolved"]],
            "recent": [u["update_id"] for u in sections["recent_changes"]],
            "history": [u["update_id"] for u in sections["relevant_history"]],
        }
        return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()

    def _cached_summary(self, sections: dict, window) -> dict:
        key = self._summary_key(sections, window)
        hit = self._summaries.get(key)
        if hit and time.monotonic() - hit[0] < SUMMARY_TTL_S:
            metrics.count("summary_cache_hits")
            return dict(hit[1])
        written = self.llm.write_handover(sections)
        if written.get("engine") not in (None, "rules"):  # keep AI summaries only: a fallback is retried next time
            if len(self._summaries) >= 50:
                self._summaries.clear()
            self._summaries[key] = (time.monotonic(), dict(written))
        return written

    def _data_changed(self) -> None:
        self._summaries.clear()

    @staticmethod
    def _suggested_checks(issue: Issue, ups: list[Update]) -> list[dict]:
        out = []
        treated_then_back = any(u.action_taken for u in ups[:-1]) and ups and ups[-1].status_after == "open"
        if issue.category == "slippery_surface":
            msg = ("Treated before but reported slippery again: recheck early and consider sand or a sign."
                   if treated_then_back else "Recheck the surface at the start of the shift.")
            out.append({"issue_id": issue.issue_id, "check": msg})
        if issue.category == "supplies" or any(LOW_SUPPLY_RE.search((u.remaining_concern or "") + " " + u.observation)
                                                for u in ups[-2:]):
            out.append({"issue_id": issue.issue_id, "check": "Supplies were reported low: confirm stock or reorder."})
        if issue.category in ("heating", "plumbing"):
            out.append({"issue_id": issue.issue_id, "check": "Confirm whether the technician has visited."})
        if issue.category == "low_visibility":
            msg = ("Check lights and cones before the first deliveries." if issue.location_id == "loading-area"
                   else "Check visibility at the start of the shift; keep cones and lights where people and vehicles move.")
            out.append({"issue_id": issue.issue_id, "check": msg})
        return out

    # ---------- questions ----------
    def ask(self, question) -> dict:
        question = _clean_text(question, "question")
        if CREATIVE_RE.search(question):  # "write me a poem about snow" is not a question about the site
            return {"answer": NOT_FOUND_ANSWER, "sources": [], "grounded": False}
        records = self._retrieve(question)
        off = self._off_record(question, records)
        if off is not None:
            return off
        overview = self._overview(question)
        if overview is not None and overview.get("window"):
            # A dated question: only reports inside that window, so the answer can't mix days.
            start, end = overview["window"]
            records = [r for r in records if start <= _parse_time(r["created_at"]) < end]
        if overview is not None:
            # Whole-campus question: the AI gets the complete filtered list, and each listed issue's
            # latest report so it can cite it.
            have = {r["update_id"] for r in records}
            for item in overview["issues"]:
                if item["latest_update_id"] not in have:
                    records.append(item.pop("_record"))
                else:
                    item.pop("_record")
            if overview["counts"]["total"] == 0:
                return self._no_match(question, overview)
        if overview is None:
            records = self._focus(question, records)
        if not records:
            return self._nothing_reported(question)
        try:
            out = self.llm.answer(question, records, overview) if overview is not None else self.llm.answer(question, records)
        except TypeError:  # an answerer that doesn't take an overview
            out = self.llm.answer(question, records)
        by_id = {r["update_id"]: r for r in records}
        cites = [c for c in out.get("cites", []) if c in by_id]
        answer = re.sub(r"\s*\(?\bupd_[0-9a-f]+\b\)?", "", (out.get("answer") or "")).strip()
        if not answer or not cites:
            return {"answer": NOT_FOUND_ANSWER, "sources": [], "grounded": False}
        return {"answer": answer, "sources": [by_id[c] for c in cites], "grounded": True,
                "engine": out.get("engine", "rules")}

    def _off_record(self, question: str, records: list[dict]) -> dict | None:
        """The question names a place or thing that no known place and no saved report mentions ("is the
        library open?", "who fixed the pool heater?"). Then nothing on record is about it, so the answer
        says exactly that instead of answering with other places' reports. If the word is a landmark in a
        known place's other names ("entrance by the library"), that place's issues are given as nearby.
        None when the question is about something on record."""
        from .llm import CATEGORY_WORDS
        from .memory import NOT_A_PLACE, PLACE_WORD

        if self.locations.resolve(question).status != "unknown":
            return None
        toks = canon(question).split()
        name_words = set(canon(" ".join(loc.name for loc in self.locations.locations)).split())
        said = set(canon(" ".join(f"{r.get('observation', '')} {r.get('action_taken', '')} {r.get('remaining_concern', '')} "
                                  f"{r.get('issue_title', '')}" for r in records)).split())
        topic = [pat for _, pat in [*CATEGORY_WORDS, *TOPIC_WORDS]]
        for i, t in enumerate(toks):
            if (not PLACE_WORD.fullmatch(t) or t in _GENERIC_PLACE or t in name_words or t in said
                    or any(re.fullmatch(p, t, re.I) for p in topic)):
                continue
            # The thing's name: this word with the words around it ("swimming pool heater").
            lo, hi = i, i + 1
            def part(w):  # "icy" in "is the road icy?" is the condition, not part of the name
                return w not in _NOT_SUBJECT and len(w) > 2 and not NOT_A_PLACE.search(w)
            while lo > 0 and i - lo < 2 and part(toks[lo - 1]):
                lo -= 1
            while hi < len(toks) and hi - i < 2 and part(toks[hi]):
                hi += 1
            thing = " ".join(toks[lo:hi])
            text = f"There's no saved report about the {thing}, so I can't say anything about it."
            # A landmark in a known place's other names ("entrance by the library"): point to that place by
            # name only. Its issues are about something else, so they are not given as an answer.
            near = [loc for loc in self.locations.locations if any(t in canon(a).split() for a in loc.aliases)]
            if len(near) == 1:
                alias = next(a for a in near[0].aliases if t in canon(a).split())
                text += f" ({near[0].name} is also called the {alias}: ask about {near[0].name} for its reports.)"
            else:
                text += " If there's a problem there, report it so the next crew knows."
            return {"answer": text, "sources": [], "grounded": False}
        return None

    def _focus(self, question: str, records: list[dict]) -> list[dict]:
        """Keep only reports about what the question names: its place, and its type of problem (by issue type
        or by what the report says, so "salt is low" inside an ice report still answers "low on salt?")."""
        from .llm import CATEGORY_WORDS

        q = question.lower()
        place = self.locations.resolve(question).location_id
        if place:
            name = self.locations.name_of(place)
            records = [r for r in records if r.get("location_name") == name]
        pats = [(c, pat) for c, pat in [*CATEGORY_WORDS, *TOPIC_WORDS] if re.search(pat, q, re.I)]
        if pats and records:
            cats = {c for c, _ in pats}
            focused = [r for r in records if r.get("issue_category") in cats or any(
                re.search(pat, f"{r.get('observation', '')} {r.get('remaining_concern', '')}", re.I)  # the problem, not the fix
                for _, pat in pats)]
            records = focused
        return records

    def _nothing_reported(self, question: str) -> dict:
        """No saved report matches. For a question about the campus (a place, a type of problem, or "is
        anything wrong?") that is good news, said plainly: nothing has been reported, so nothing needs
        attention on record. Unrelated questions ("who won the match?") still get "I don't know"."""
        from .llm import CATEGORY_WORDS

        q = question.lower()
        where = self.locations.resolve(question)
        places = [c["name"] for c in where.candidates]
        cats = [c for c, pat in [*CATEGORY_WORDS, *TOPIC_WORDS] if re.search(pat, q, re.I)]
        if not (places or cats or GENERAL_RE.search(q) or STATUS_RE.search(q)):
            return {"answer": NOT_FOUND_ANSWER, "sources": [], "grounded": False}
        what = TOPIC_LABEL.get(cats[0], "issues") if cats else "issues"
        where_txt = f" at {' or '.join(dict.fromkeys(places))}" if places else ""
        return {"answer": f"Good news: no {what} have been reported{where_txt}, so nothing needs attention there on "
                          f"record. If you've noticed something, report it so the next crew knows.",
                "sources": [], "grounded": False, "all_clear": True, "engine": "rules"}

    def _no_match(self, question: str, overview: dict) -> dict:
        """Nothing matches the filters: say so plainly (as good news when the question was about open issues
        or a time period), and give the place's current issues if one was named."""
        q = question.lower()
        statuses = {st for st, pat in STATUS_FILTERS if re.search(pat, q)}
        at = f" at {overview['place_name']}" if overview.get("place_name") else ""
        if statuses == {"open"}:  # "anything open?": nothing is good news
            when = f" {overview['since_text']}" if overview.get("since_text") else " right now"
            text = f"Good news: there are no open issues{at}{when}, so nothing needs attention there on record."
        elif not statuses:  # "what was reported on 1 Dec?"
            text = f"Good news: no issues were reported{at} {overview.get('since_text') or ''}".rstrip() + \
                   ", so nothing needs attention from that time on record."
        else:
            text = f"No issues match that ({overview['filters_text']})."
        sources = []
        place = self.locations.resolve(question).location_id
        if place:
            here = [i for i in self.store.list_issues() if i.location_id == place]
            for issue in here:
                ups = sorted(self.store.list_updates(issue.issue_id), key=lambda u: u.created_at)
                if ups:
                    sources.append({**ups[-1].to_dict(), "location_name": self.locations.name_of(place),
                                    "issue_status": issue.status, "issue_title": issue.title})
            if here:
                text += " Right now there: " + "; ".join(f"{i.title} is {i.status}" for i in here) + "."
        return {"answer": text, "sources": sources, "grounded": True, "engine": "rules"}

    def _overview(self, question: str) -> dict | None:
        """For questions about the whole campus ("which issues are resolved?", "list all open issues with
        a total", "what was reported in the last 12 hours?"): the complete list of matching issues, with
        exact counts, so the answer is never based on a sample. None for other questions."""
        q = question.lower()
        statuses = {s for s, pat in STATUS_FILTERS if re.search(pat, q)}
        since, until, since_text = _time_window(q, datetime.now(timezone.utc))
        # Only for asks about issues as a set: a status, a list or count, or a time window about the
        # site's work. "Who won yesterday?" or "did anyone fix the pool?" are not.
        timed = bool(since) and bool(WORK_RE.search(q) or GENERAL_RE.search(q))
        if not (statuses or ALL_RE.search(q) or timed):
            return None
        where = self.locations.resolve(question)
        place = where.location_id  # "resolved issues at North Entrance": only that place
        if "open" in statuses:
            statuses |= {"monitoring"}  # "open" to a crew means not resolved yet
        issues = []
        for issue in self.store.list_issues():
            if statuses and issue.status not in statuses:
                continue
            if place and issue.location_id != place:
                continue
            updates = sorted(self.store.list_updates(issue.issue_id), key=lambda u: u.created_at)
            if not updates:
                continue
            in_window = [u for u in updates if not since or since <= _parse_time(u.created_at) < (until or _FAR_FUTURE)]
            if not in_window:
                continue
            latest = in_window[-1]  # cite the latest report inside the asked-for window
            name = self.locations.name_of(issue.location_id)
            issues.append({
                "title": issue.title, "place": name, "status": issue.status, "category": issue.category,
                "times_reported": issue.report_count, "first_reported": updates[0].created_at,
                "last_update": latest.created_at, "last_action": issue.last_action, "last_concern": issue.last_concern,
                "latest_update_id": latest.update_id,
                "reports_in_window": [{"when": u.created_at, "observation": u.observation, "action_taken": u.action_taken,
                                       "status_after": u.status_after, "by": u.author} for u in in_window] if since else [],
                "_record": {**latest.to_dict(), "location_name": name, "issue_status": issue.status, "issue_title": issue.title},
            })
        issues.sort(key=lambda i: (i["place"], i["last_update"]))
        by_status: dict[str, int] = {}
        by_place: dict[str, int] = {}
        for i in issues:
            by_status[i["status"]] = by_status.get(i["status"], 0) + 1
            by_place[i["place"]] = by_place.get(i["place"], 0) + 1
        filters = []
        if statuses:
            filters.append("status: " + " or ".join(sorted(statuses)))
        if since_text:
            filters.append(since_text)
        if place:
            filters.append("place: " + self.locations.name_of(place))
        return {"issues": issues, "counts": {"total": len(issues), "by_status": by_status, "by_place": by_place},
                "filters_text": ", ".join(filters) or "all issues, any status",
                "since_text": since_text, "place_name": self.locations.name_of(place) if place else "",
                "window": (since, until or _FAR_FUTURE) if since else None}

    def _retrieve(self, question: str, k: int = 12) -> list[dict]:
        """Find the saved reports that can answer a question.

        Specific questions match on place, issue type and words. General questions ("what's still
        open?", "anything urgent?", "kya koi problem hai?") get every unresolved issue's latest reports,
        and time questions ("what happened last night?") get the most recent reports. Off-topic
        questions match nothing, so the agent says it doesn't know."""
        from .llm import CATEGORY_WORDS
        from .locations import canon

        q = question.lower()
        words = {w for w in canon(q).split() if w not in STOPWORDS and len(w) > 2}
        where = self.locations.resolve(question)
        place_ids = {c["location_id"] for c in where.candidates}
        cats = {c for c, pat in CATEGORY_WORDS if re.search(pat, q, re.I)}
        cats |= {c for c, pat in TOPIC_WORDS if re.search(pat, q, re.I)}
        wants_open = bool(re.search(r"\b(open|still|unresolved|pending|attention|outstanding|left)\b", q))
        general = bool(GENERAL_RE.search(q))
        # A time word alone ("who won yesterday?") is not a campus question.
        recent = bool(RECENT_RE.search(q)) and bool(general or cats or place_ids or WORK_RE.search(q))
        now = datetime.now(timezone.utc)

        scored = []
        for issue in self.store.list_issues():
            if wants_open and issue.status == "resolved":
                continue
            loc = self.locations.get(issue.location_id)
            loc_words = set(canon(" ".join([loc.name, *loc.aliases])).split()) if loc else set()
            updates = sorted(self.store.list_updates(issue.issue_id), key=lambda u: u.created_at, reverse=True)
            for rank, u in enumerate(updates):
                text_words = set(canon(f"{u.observation} {u.action_taken} {u.remaining_concern} "
                                       f"{issue.title} {issue.category} {u.author}").split())
                score = len(words & text_words) + 2 * len(words & loc_words)
                if issue.location_id in place_ids:
                    score += 5
                if issue.category in cats:
                    score += 4
                if general and issue.status != "resolved" and rank < 2:
                    score += 3  # the latest reports of every unresolved issue
                if recent:
                    age_h = (now - _parse_time(u.created_at)).total_seconds() / 3600
                    if age_h <= 24:
                        score += 3 if age_h <= 14 else 1
                if score > 0:
                    scored.append((score, u.created_at, issue.issue_id, {
                        **u.to_dict(), "location_name": self.locations.name_of(issue.location_id),
                        "issue_status": issue.status, "issue_title": issue.title, "issue_category": issue.category,
                    }))
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        out, per_issue = [], {}
        for _, _, issue_id, rec in scored:  # at most 3 reports per issue, so one issue can't crowd out the rest
            if per_issue.get(issue_id, 0) < 3:
                per_issue[issue_id] = per_issue.get(issue_id, 0) + 1
                out.append(rec)
            if len(out) == k:
                break
        return out

class RuleBasedSummary:
    @staticmethod
    def of(unresolved: list[dict]) -> str:
        top = unresolved[0]
        return f"{len(unresolved)} open issue(s). Start with {top['title']} at {top['location_name']}."
