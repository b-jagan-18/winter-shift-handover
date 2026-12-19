"""Match the words a worker uses ("north doors", "entrance by the library") to a known place.

The rule: an exact alias match is trusted; anything fuzzy is only a *candidate*
that the worker must confirm. The agent never silently merges places.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field


@dataclass
class Location:
    location_id: str
    name: str
    aliases: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"location_id": self.location_id, "name": self.name, "aliases": self.aliases}


@dataclass
class Resolution:
    status: str  # matched | ambiguous | unknown
    candidates: list[dict]  # [{location_id, name, score, matched}]
    # One clearly best fuzzy candidate: preselected in the form, but the worker still confirms it.
    suggested_id: str | None = None

    @property
    def location_id(self) -> str | None:
        return self.candidates[0]["location_id"] if self.status == "matched" else None

    def to_dict(self) -> dict:
        return {"status": self.status, "candidates": self.candidates, "location_id": self.location_id,
                "suggested_location_id": self.suggested_id}


def normalize(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_WORD_MAP = {"northern": "north", "southern": "south", "eastern": "east", "western": "west"}
_FILLER = {"the", "a", "an", "of", "near", "by", "at", "in", "on", "to", "for"}
# Little words that are never part of a place's name, so a fuzzy match can't rest on them.
_NOT_NAME = _FILLER | {"is", "are", "was", "were", "be", "it", "its", "and", "or", "has", "have", "had", "not",
                       "no", "pe", "par", "me", "mein", "ka", "ki", "ke", "hai", "we", "i", "this", "that"}


def _stem(word: str) -> str:
    word = _WORD_MAP.get(word, word)
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]  # "areas" -> "area", "geysers" -> "geyser", "doors" -> "door"
    return word


def canon(text: str) -> str:
    """normalize() plus plurals and compass words, so "the Northern entrances" ~ "north entrance"."""
    return " ".join(_stem(w) for w in normalize(text).split())


class LocationDirectory:
    def __init__(self, locations: list[Location]):
        self.locations = locations
        self._by_id = {loc.location_id: loc for loc in locations}

    def get(self, location_id: str) -> Location | None:
        return self._by_id.get(location_id)

    def name_of(self, location_id: str) -> str:
        loc = self.get(location_id)
        return loc.name if loc else location_id

    def resolve(self, text: str, fuzzy_cutoff: float = 0.8) -> Resolution:
        norm = f" {canon(text)} "
        words = norm.split()
        exact: dict[str, dict] = {}
        for loc in self.locations:
            for phrase in [loc.name, *loc.aliases]:
                p = canon(phrase)
                if p and (f" {p} " in norm or self._words_close(p, words)):
                    best = exact.get(loc.location_id)
                    if not best or len(p) > len(best["matched"]):
                        exact[loc.location_id] = {
                            "location_id": loc.location_id,
                            "name": loc.name,
                            "score": 1.0,
                            "matched": phrase,
                        }
        if exact:
            # Drop a place whose matched phrase is inside a longer phrase matched
            # for another place ("entrance" vs "north entrance").
            items = list(exact.values())
            items = [
                a for a in items
                if not any(
                    b is not a and normalize(a["matched"]) in normalize(b["matched"])
                    and len(b["matched"]) > len(a["matched"])
                    for b in items
                )
            ]
            if len(items) == 1:
                return Resolution("matched", items)
            return Resolution("ambiguous", sorted(items, key=lambda c: c["name"]))

        # Fuzzy: compare every word window of the text with each alias.
        scored: dict[str, dict] = {}
        for loc in self.locations:
            for phrase in [loc.name, *loc.aliases]:
                p = canon(phrase)
                n = len(p.split())
                for i in range(max(1, len(words) - n + 1)):
                    if not self._fuzzy_ok(words[i:i + n], p.split()):
                        continue
                    window = " ".join(words[i:i + n])
                    score = difflib.SequenceMatcher(None, window, p).ratio()
                    if score >= fuzzy_cutoff:
                        prev = scored.get(loc.location_id)
                        if not prev or score > prev["score"]:
                            scored[loc.location_id] = {
                                "location_id": loc.location_id,
                                "name": loc.name,
                                "score": round(score, 2),
                                "matched": window,
                            }
        if scored:
            # Fuzzy is never trusted on its own: always ask the worker. One clearly best
            # candidate is preselected as a suggestion.
            ranked = sorted(scored.values(), key=lambda c: -c["score"])
            top = ranked[0]
            clear = top["score"] >= 0.88 and (len(ranked) == 1 or top["score"] - ranked[1]["score"] >= 0.1)
            return Resolution("ambiguous", ranked, top["location_id"] if clear else None)
        return Resolution("unknown", [])

    @staticmethod
    def _fuzzy_ok(window: list[str], phrase: list[str]) -> bool:
        """A typo can be fuzzy-matched, a different word can't: "loding area" ~ "loading area", but
        "hostel is" is not "hostel b" (a little word like "is" or "the" never stands in for a name word,
        and a one- or two-letter word such as "b" must match exactly)."""
        if len(window) != len(phrase):
            return True  # one-word text against a longer name: the ratio alone decides
        for w, p in zip(window, phrase):
            if w == p:
                continue
            if w in _NOT_NAME or len(w) <= 2 or len(p) <= 2:
                return False
        return True

    @staticmethod
    def _words_close(phrase: str, words: list[str]) -> bool:
        """All the place's key words (2+) appear close together, in any order:
        "geysers near hostel b" ~ "hostel b geysers"."""
        need = [w for w in phrase.split() if w not in _FILLER]
        if len(need) < 2:
            return False
        span = len(need) + 3
        for i in range(len(words)):
            window = words[i:i + span]
            if need[0] in window and all(w in window for w in need):
                return True
        return False
