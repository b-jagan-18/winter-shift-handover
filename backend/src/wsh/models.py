"""Core records. Issue records are the authoritative facts; the agent only drafts."""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

STATUSES = ("open", "monitoring", "resolved")

CATEGORIES = (
    "slippery_surface",  # ice, frost, wet ramps
    "low_visibility",    # fog on walkways, roads, loading areas
    "heating",           # heaters, geysers, hot water
    "plumbing",          # frozen or burst pipes
    "supplies",          # salt, sand, blankets, fuel running low
    "lighting",          # dark paths on long winter evenings
    "other",
)

# Higher = shown earlier in the handover.
CATEGORY_WEIGHT = {
    "slippery_surface": 5,
    "low_visibility": 4,
    "heating": 4,
    "plumbing": 3,
    "lighting": 3,
    "supplies": 2,
    "other": 1,
}

MAX_TEXT = 2000


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


@dataclass
class Update:
    """One confirmed entry in an issue's history. Never edited or deleted."""

    issue_id: str
    kind: str  # report | action | check | status
    observation: str
    author: str
    created_at: str = field(default_factory=now_iso)
    update_id: str = field(default_factory=lambda: new_id("upd"))
    action_taken: str = ""
    action_time: str = ""
    remaining_concern: str = ""
    status_after: str = "open"
    source_text: str = ""  # what the worker actually typed

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Update":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class Issue:
    location_id: str
    category: str
    title: str
    status: str = "open"
    issue_id: str = field(default_factory=lambda: new_id("iss"))
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    report_count: int = 0  # how many times the condition was reported
    last_action: str = ""
    last_concern: str = ""
    version: int = 0  # bumped on every write; 0 = never saved

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Issue":
        out = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        for key in ("report_count", "version"):
            if key in out:
                out[key] = int(out[key])
        return cls(**out)

    @property
    def priority(self) -> int:
        repeat_bonus = 2 if self.report_count >= 2 else 0
        untreated_bonus = 1 if self.status == "open" else 0  # open outranks "treated, monitoring"
        return CATEGORY_WEIGHT.get(self.category, 1) + repeat_bonus + untreated_bonus


class ValidationError(ValueError):
    """Bad input from the worker or client (HTTP 400)."""


class NotFound(LookupError):
    """HTTP 404."""


class Conflict(ValueError):
    """HTTP 409, for example resolving an issue that is already resolved."""


class StaleWrite(Conflict):
    """Someone else changed the issue between our read and our write. The service retries."""
