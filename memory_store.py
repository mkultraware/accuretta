# SPDX-License-Identifier: AGPL-3.0-only
"""Local preferences and facts, with no automatic eviction.

A model that saves a note about something already noted is shown that note instead,
and updates it (similar). The model decides; nothing is merged behind its back."""

from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid


PREFERENCE_BUDGET = 6000
TEXT_LIMIT = 2000


_SIMILAR = 0.5            # share of the shorter note's weight that the other one has too
_COMMON = frozenset("""a an and are as at be been but by can did do does for from had has have how i if in into is it
its me my no not of on or our so than that the their them then there these they this to was we were what when where
which who will with would you your user users about also anything did get got here just like made make need one out
put some something thing too up very want""".split())


_ENDING = re.compile(r"(?<=[^\W\d]{3})(?:ings?|ed|es|(?<!s)s|e)$")


def memory_kind(entry):
    return entry.get("kind", "fact")


def words(text):
    """The words of a text that say something, lower case, without their usual endings."""
    return [_ENDING.sub("", w) if len(w) > 4 else w for w in re.findall(r"[^\W_]+", str(text or "").casefold()) if w not in _COMMON]


def rank(query, texts):
    """[(score, index)] of the word lists that match the query, best first (BM25)."""
    asked = set(words(query))
    if not asked or not texts:
        return []
    has = Counter(w for text in texts for w in asked & set(text))
    average = sum(map(len, texts)) / len(texts) or 1
    found = []
    for index, text in enumerate(texts):
        counts = Counter(w for w in text if w in asked)
        if counts:
            found.append((sum(
                math.log(1 + (len(texts) - has[w] + 0.5) / (has[w] + 0.5))
                * n * 2.2 / (n + 1.2 * (0.25 + 0.75 * len(text) / average)) for w, n in counts.items()), index))
    return sorted(found, key=lambda pair: (-pair[0], pair[1]))


class MemoryStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def read(self):
        with self.lock:
            if not self.path.exists():
                return []
            entries = []
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        raise ValueError("A saved memory is damaged. No memories were changed.")
                    entries.append(entry)
            return entries

    def save(self, entries):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
            try:
                with temporary.open("w", encoding="utf-8") as stream:
                    for entry in entries:
                        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def profile(self, entries=None):
        entries = self.read() if entries is None else entries
        selected = [entry for entry in entries if memory_kind(entry) == "preference"]
        used = sum(len(str(entry.get("text", ""))) for entry in selected)
        return {"preferences": selected, "characters": used, "budget": PREFERENCE_BUDGET,
                "legacy_count": sum("kind" not in entry for entry in entries),
                "warning": ("Your preference profile is full. Shorten a preference or move facts to searchable memory. "
                            "Existing preferences remain active." if used >= PREFERENCE_BUDGET else "")}

    def put(self, args, *, edit=False, source=""):
        """Save or edit one note. With edit, args["replaces"] names notes this one takes in:
        they go in the same step, and their texts come back in the result. `source` is
        "web" for a note copied from a page."""
        with self.lock:
            entries = self.read()
            previous = next((entry for entry in entries if entry.get("id") == args.get("id")), None) if edit else None
            if edit and previous is None:
                return {"error": "Memory not found. Search saved memories for its ID."}
            text = args.get("text", previous.get("text", "") if previous else "")
            kind = args.get("kind", memory_kind(previous) if previous else "fact")
            if kind not in ("preference", "fact"):
                return {"error": "Choose preference or fact."}
            if not isinstance(text, str) or not text.strip():
                return {"error": "Memory text is required."}
            text = text.strip()
            if len(text) > TEXT_LIMIT:
                return {"error": f"Keep each memory within {TEXT_LIMIT} characters. Nothing was shortened or saved."}
            tags = args.get("tags", previous.get("tags", []) if previous else [])
            tags = [tags] if isinstance(tags, str) else tags
            if not isinstance(tags, list):
                return {"error": "Tags must be a list."}
            tags = [str(tag).strip().lower()[:24] for tag in tags if str(tag).strip()][:5]
            if not edit:
                duplicate = next((entry for entry in entries if entry.get("text") == text
                                  and memory_kind(entry) == kind), None)
                if duplicate:
                    return {"saved": False, "reason": "duplicate", "id": duplicate["id"], "kind": kind}
            entry = {**(previous or {}), "id": previous["id"] if previous else uuid.uuid4().hex[:12],
                     "text": text, "kind": kind, "tags": tags, "updated": int(time.time())}
            entry.setdefault("created", int(time.time()))
            entry.pop("source", None)
            if source:
                entry["source"] = source
            gone = args.get("replaces") if edit else None
            gone = {str(i) for i in (gone if isinstance(gone, list) else [gone] if gone else [])} - {entry["id"]}
            merged = [item for item in entries if item.get("id") in gone]
            candidate = ([entry if item is previous else item for item in entries if item not in merged]
                         if edit else entries + [entry])
            old_size = self.profile(entries)["characters"]
            new_size = self.profile(candidate)["characters"]
            if new_size > PREFERENCE_BUDGET and new_size > old_size:
                return {"error": "Preference profile is full. Shorten an existing preference or move a fact "
                                 "to searchable memory. No existing preference was removed.",
                        "profile_full": True, "characters": old_size, "budget": PREFERENCE_BUDGET}
            self.save(candidate)
            result = {"saved": True, "id": entry["id"], "kind": kind, "total": len(candidate)}
            before = [str(item.get("text", "")) for item in ([previous] if edit else []) + merged]
            if any(old != text for old in before):
                result["replaced"] = before
                # Numbers, paths and addresses only the old notes had: a small model that
                # shortens a note loses these first.
                parts = {part.strip(".,;:()[]\"'") for part in re.findall(r"\S+", " ".join(before))
                         if re.search(r"\d|[\\@]|/.*/", part)}
                lost = sorted(part for part in parts if part and part not in text)
                if lost:
                    result["no_longer_in_the_note"] = lost[:20]
                    result["check"] = "Edit the note again if any of these should have stayed."
            return result

    def similar(self, text, limit=3):
        """Saved notes about the same thing as `text`, closest first."""
        entries = self.read()
        sets = [set(words(entry.get("text"))) for entry in entries]
        new = set(words(text))
        has = Counter(w for s in sets for w in s)

        def weight(group):
            return sum(math.log(1 + (len(sets) + 1) / (1 + has[w])) for w in group)

        found = []
        for entry, old in zip(entries, sets):
            smaller = min(weight(new), weight(old))
            share = weight(new & old) / smaller if smaller and len(new & old) >= 2 else 0
            if share >= _SIMILAR:
                found.append((share, entry))
        return [entry for _, entry in sorted(found, key=lambda pair: -pair[0])[:limit]]

    def forget(self, memory_id):
        with self.lock:
            entries = self.read()
            remaining = [entry for entry in entries if entry.get("id") != memory_id]
            self.save(remaining)
            return {"removed": len(entries) - len(remaining), "total": len(remaining)}

    def search(self, query="", kind="all", limit=5, offset=0):
        if kind not in ("all", "preference", "fact"):
            return {"error": "Choose all, preference, or fact."}
        query = str(query).strip().casefold()
        entries = [entry for entry in self.read() if kind == "all" or memory_kind(entry) == kind]
        texts = [str(entry.get("text", "")) + " " + " ".join(map(str, entry.get("tags", []))) for entry in entries]
        scores = {index: score for score, index in rank(query, [words(text) for text in texts])}
        for index, text in enumerate(texts):
            if query and query in text.casefold():
                scores[index] = scores.get(index, 0) + 3
        matches = [(scores.get(index, 0), entry) for index, entry in enumerate(entries)
                   if not query or index in scores]
        matches.sort(key=lambda pair: (pair[0], pair[1].get("updated", pair[1].get("created", 0))), reverse=True)
        limit, offset = max(1, min(10, int(limit))), max(0, int(offset))
        return {"memories": [{**entry, "kind": memory_kind(entry)} for _, entry in matches[offset:offset + limit]],
                "total": len(matches), "offset": offset,
                "next_offset": offset + limit if offset + limit < len(matches) else None,
                "search_method": "Local word and phrase matching; try different words if nothing matches."}
