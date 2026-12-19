"""What the app does: draft a report, confirm it, hand over, answer questions.

Human in control: draft_report() never saves. Only confirm_update() and
set_status(), called with explicit worker input, change any record.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from .locations import LocationDirectory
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
# Questions about the whole site rather than one place or problem.
GENERAL_RE = re.compile(
    r"\b(open|still|status|summar\w*|overview|urgent\w*|priorit\w*|first|danger\w*|safe\w*|unsafe|risk\w*|"
    r"hazard\w*|anything|everything|all|problems?|issues?|pending|outstanding|attention|worry|concern\w*|"
    r"going on|campus|site|handover|koi|kya|sab|kuch|dikkat|pareshani)\b", re.I)
# Questions about a recent time window.
RECENT_RE = re.compile(r"\b(last night|tonight|today|this morning|morning|night|evening|yesterday|recent\w*|latest|"
                       r"new|shift|crew|happened|abhi|aaj|kal raat|raat)\b", re.I)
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
        links = []
        for cand in location["candidates"]:
            for issue in self.store.list_issues():
                if issue.location_id != cand["location_id"]:
                    continue
                same_kind = issue.category == extraction.get("category")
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
        return {
            "source_text": text,
            "extraction": extraction,
            "location": location,
            "remembered_places": remembered,
            "suggested_location_id": (remembered[0]["location_id"] if len({r["location_id"] for r in remembered}) == 1
                                      else resolution.suggested_id),
            "place_phrase": place_phrase,
            "link_candidates": links,
            "missing_fields": missing,
            # The worker must look at it before saving if anything is uncertain.
            "needs_confirmation": bool(missing or links),
            "llm": getattr(self.llm, "name", "unknown"),
        }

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
                              title=(payload.get("title") or observation[:80]).rstrip(" .") or observation[:80])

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
    def handover(self, since: str | None = None, hours: float = 12) -> dict:
        now = datetime.now(timezone.utc)
        try:
            start = _parse_time(since) if since else now - timedelta(hours=hours)
        except (TypeError, ValueError) as e:
            raise ValidationError("since must be an ISO date-time") from e
        open_issues = [i for i in self.store.list_issues() if i.status != "resolved"]
        open_issues.sort(key=lambda i: i.updated_at, reverse=True)
        open_issues.sort(key=lambda i: -i.priority)  # stable: newest first within a priority

        unresolved, recent, history, checks, known_ids = [], [], [], [], set()
        for issue in open_issues:
            ups = self.store.list_updates(issue.issue_id)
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

        for issue in self.store.list_issues():
            for u in self.store.list_updates(issue.issue_id):
                if _parse_time(u.created_at) >= start:
                    known_ids.add(u.update_id)
                    recent.append({**u.to_dict(), "location_name": self.locations.name_of(issue.location_id),
                                   "issue_title": issue.title})
        recent.sort(key=lambda u: u["created_at"], reverse=True)

        sections = {"unresolved": unresolved, "recent_changes": recent,
                    "relevant_history": history, "suggested_checks": checks}
        written = self.llm.write_handover(sections)
        cites = [c for c in written.get("cites", []) if c in known_ids]
        summary = written.get("summary", "") if (cites or not unresolved) else ""
        if unresolved and not summary:
            summary = RuleBasedSummary.of(unresolved)
        return {**sections, "summary": summary, "summary_cites": cites,
                "engine": written.get("engine", "rules") if summary == written.get("summary") else "rules",
                "window_start": start.isoformat(timespec="seconds"), "generated_at": now_iso()}

    @staticmethod
    def _suggested_checks(issue: Issue, ups: list[Update]) -> list[dict]:
        out = []
        treated_then_back = any(u.action_taken for u in ups[:-1]) and ups and ups[-1].status_after == "open"
        if issue.category == "slippery_surface":
            msg = ("Treated before but reported slippery again: recheck early and consider sand or a sign."
                   if treated_then_back else "Recheck the surface at the start of the shift.")
            out.append({"issue_id": issue.issue_id, "check": msg})
        if any(re.search(r"\b(low|running out|out of)\b", (u.remaining_concern or "") + " " + u.observation, re.I)
               for u in ups[-2:]):
            out.append({"issue_id": issue.issue_id, "check": "Supplies were reported low: confirm stock or reorder."})
        if issue.category in ("heating", "plumbing"):
            out.append({"issue_id": issue.issue_id, "check": "Confirm whether the technician has visited."})
        if issue.category == "low_visibility":
            out.append({"issue_id": issue.issue_id, "check": "Check lights and cones before the first deliveries."})
        return out

    # ---------- questions ----------
    def ask(self, question) -> dict:
        question = _clean_text(question, "question")
        records = self._retrieve(question)
        if not records:
            return {"answer": NOT_FOUND_ANSWER, "sources": [], "grounded": False}
        out = self.llm.answer(question, records)
        by_id = {r["update_id"]: r for r in records}
        cites = [c for c in out.get("cites", []) if c in by_id]
        answer = re.sub(r"\s*\(?\bupd_[0-9a-f]+\b\)?", "", (out.get("answer") or "")).strip()
        if not answer or not cites:
            return {"answer": NOT_FOUND_ANSWER, "sources": [], "grounded": False}
        return {"answer": answer, "sources": [by_id[c] for c in cites], "grounded": True,
                "engine": out.get("engine", "rules")}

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
                                       f"{issue.title} {issue.category}").split())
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
                        "issue_status": issue.status, "issue_title": issue.title,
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
