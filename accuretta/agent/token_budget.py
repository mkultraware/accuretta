# SPDX-License-Identifier: AGPL-3.0-only
"""Rough token counts without a tokenizer, trimming messages to a budget, and
how often the task-state note is refreshed.

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import hashlib
import json
import re

from accuretta.core.paths import DATA
from accuretta.core.persistence import _DELETED_CHAT_IDS
from accuretta.core.persistence import load_json
from accuretta.core.persistence import save_json

from accuretta.core.tokens import (  # noqa: F401  re-export: moved 2026-11-23
    CHARS_PER_TOKEN,
    _approx_tokens,
    _count_msg_tokens,
)


def truncate_messages(msgs: list[dict], max_tokens: int, reserve: int = 256,
                      token_scale: float = 1.0) -> list[dict]:
    """Conveyor belt: drop the oldest middle messages while anchoring the system
    prompt and the first user message (the original ask). The most recent
    messages are always kept.

    Layout: [system] + [first_user] + ...dropped... + [recent...]
    `reserve` leaves room for the next reply + reasoning. `token_scale` converts
    the per-message char estimate into llama-server tokens (see
    _conversation_token_scale); 1.0 keeps the plain heuristic."""
    if not msgs:
        return msgs
    budget = max_tokens - reserve
    # Scaled count: the trimmer and llama-server's slot must agree on size.
    _cm = lambda m: _count_msg_tokens(m) * token_scale

    # Anchor 1: system prompt at index 0 (if present).
    system = [msgs[0]] if msgs and msgs[0].get("role") == "system" else []
    rest = msgs[len(system):]

    # Anchor 2: only the first user message itself, and only when it really is
    # the first message in `rest`. Absorbing the following assistant/tool messages
    # turned a one-shot autonomous run (no second user message) into one
    # indivisible anchor that the 60% fallback below then discarded wholesale.
    # After a rolling-summary fold the replay starts mid tool run, and anchoring
    # on a later user message would drop everything between the boundary and it;
    # the original ask survives a fold through compaction_memory instead.
    # Tool-call/result pairing is protected separately at the tail boundary.
    anchor: list[dict] = []
    anchor_end = 0
    if rest and rest[0].get("role") == "user":
        anchor = [rest[0]]
        anchor_end = 1

    middle_and_tail = rest[anchor_end:]

    # If the anchors alone bust the budget (a long first message in a tiny ctx),
    # drop the anchor and keep tail-only behavior.
    anchor_cost = sum(_cm(m) for m in system) + sum(_cm(m) for m in anchor)
    if anchor_cost > budget * 0.6:
        anchor = []
        anchor_cost = sum(_cm(m) for m in system)

    # Walk recent messages from the end backwards, keeping until budget hits.
    keep: list[dict] = []
    total = anchor_cost
    for m in reversed(middle_and_tail):
        t = _cm(m)
        if total + t > budget and keep:
            break
        keep.insert(0, m)
        total += t

    if not keep and not anchor:
        # Emergency: keep only the very last message.
        keep = middle_and_tail[-1:] or rest[-1:]

    # Pair-protect the boundary: a `tool` message at the front of `keep` is
    # an orphan if its parent assistant (with the matching tool_call_id) was
    # dropped. llama-server rejects orphan tool messages, so drop them here.
    while keep and keep[0].get("role") == "tool":
        keep.pop(0)
    if len(system) + len(anchor) + len(keep) < len(msgs):
        try:
            print(f"TRIMDBG n={len(msgs)} keep={len(system) + len(anchor) + len(keep)} "
                  f"budget={budget} anchor_cost={anchor_cost} "
                  f"costs=[{','.join(str(int(_cm(m))) for m in msgs[:12])}]", flush=True)
        except Exception:
            print(f"TRIMDBG n={len(msgs)} keep={len(system) + len(anchor) + len(keep)} "
                  f"budget={budget} anchor_cost={anchor_cost} (cost dump failed)", flush=True)

    # If the anchor is the same object as the first kept message (very short
    # convo), don't duplicate it.
    if anchor and keep and anchor[0] is keep[0]:
        return system + keep
    return system + anchor + keep


# Sections of the task-state note that change on almost every round. A change
# there alone does not trigger a new note; it rides along with the periodic
# refresh. Every _STATE_NOTE_REFRESH_EVERY rounds the note is added again even
# if unchanged, so it stays near the end where attention lands. Adding costs a
# little context but never breaks the cache; only rewriting earlier text does.
_STATE_NOTE_SLOW_PREFIXES = ("=== RECENT TOOL LEDGER", "=== STRUCTURED CONTINUITY", "=== GOAL CLOCK")


# Note sections sent once while a kept note still carries them (see _apply).
_STATE_NOTE_ONCE_PREFIXES = ("=== ACTIVE SKILL", "=== MORE TOOLS")


_STATE_NOTE_REFRESH_EVERY = 4


# An unchanged note's refresh is a short reminder (see _StateNotes.apply);
# the whole note goes out again at least this often.
_STATE_NOTE_FULL_EVERY = 16


# In between, a note carries only what the kept notes above it don't say yet.
# Every plan step and every message used to send the whole note: 1,400 tokens,
# most of them already in the prompt word for word (2026-12-28).
_STATE_NOTE_NEWS_LINE = "Only what is new; everything else in the notes above still applies."
_STATE_NOTE_LEDGER = "RECENT TOOL LEDGER"


# Old notes stay where they were sent. Past _STATE_NOTE_KEEP_TOKENS of them they
# are dropped the next time earlier text changes anyway (a fold, a reasoning
# cleanup, the trimmer): the model reads the rest again then, so it costs nothing.
# Dropping them on their own makes it read the whole chat again. At 4% of the
# context that hit Nano in the middle of a 70-step task: 150,000 tokens, four
# minutes, for 8,000 tokens of notes (2026-12-22). At 15% it still hit Muse
# Glimmer in a chat of many messages: 209,000 tokens at 400K (2026-12-27). A full
# context is the fold's job, and a fold takes the notes with it, so
# _STATE_NOTE_HARD_SHARE of the context is only for the day something is broken.
_STATE_NOTE_KEEP_TOKENS = 6000
_STATE_NOTE_HARD_SHARE = 0.5


def _state_note_hard_limit(ctx: int = 0) -> int:
    """How many tokens of old task-state notes force a drop, re-read or not."""
    return max(_STATE_NOTE_KEEP_TOKENS, int((ctx or 0) * _STATE_NOTE_HARD_SHARE))


def _note_section_key(section: str) -> str:
    """Names a section whatever it says today: its heading without the remark."""
    m = re.match(r"=== ([A-Z][A-Z ]*[A-Z])", section)
    return m[1] if m else section[:24]


def _note_digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def _note_parts(sections: list[str]) -> dict:
    """What a note tells, by section: a digest of its text, and for the ledger
    one per line, so the next note can go on where this one ended. Sections sent
    once are left out: whether they are still there is read from the notes."""
    parts: dict = {}
    for s in sections:
        if s.startswith(_STATE_NOTE_ONCE_PREFIXES):
            continue
        key = _note_section_key(s)
        parts[key] = ([_note_digest(line) for line in s.split("\n")[1:]]
                      if key == _STATE_NOTE_LEDGER else _note_digest(s))
    return parts


def _first_change(before: list[dict], now: list[dict]) -> int | None:
    """The first message of `before` that `now` no longer repeats, or None when
    `now` only adds to it."""
    for i, m in enumerate(before):
        if i >= len(now) or (now[i] is not m and now[i] != m):
            return i
    return None


def _note_reply_counts(stats: dict, obj: dict) -> None:
    """Take the token counts from one streamed chunk into `stats`.

    prompt_eval_count is what was read fresh and prompt_cache_n what the server
    still had; together they are the prompt. llama.cpp's "timings" say exactly
    that and win. OpenAI's "usage" gives the whole prompt instead, with the
    cached part of it apart. Maya sends both in one chunk: its whole prompt was
    taken for the fresh part and the cached part added again, so Nano's context
    looked twice as full and a 117K-token chat was folded as 228K (2026-12-21)."""
    usage = obj.get("usage")
    if isinstance(usage, dict) and usage:
        stats.setdefault("eval_count", usage.get("completion_tokens"))
        whole = usage.get("prompt_tokens")
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if isinstance(whole, int) and isinstance(cached, int) and 0 <= cached <= whole:
            if "prompt_eval_count" not in stats:
                stats["prompt_eval_count"], stats["prompt_cache_n"] = whole - cached, cached
        else:
            stats.setdefault("prompt_eval_count", whole)
    t = obj.get("timings")
    if isinstance(t, dict):
        counts = {"eval_count": t.get("predicted_n"), "prompt_eval_count": t.get("prompt_n"),
                  "prompt_cache_n": t.get("cache_n"),
                  # Speculative acceptance feeds the tuner's per-model
                  # draft-length choice (absent when spec is off).
                  "draft_n": t.get("draft_n"), "draft_n_accepted": t.get("draft_n_accepted")}
        for name, ms in (("eval_duration", "predicted_ms"), ("prompt_eval_duration", "prompt_ms")):
            counts[name] = int((t.get(ms) or 0) * 1e6)
        for name, value in counts.items():
            if value is not None or name not in stats:
                stats[name] = value


_LIVE_SPEED_EVERY_MS = 400


def _live_speed(obj: dict, shown: dict) -> dict:
    """{"tps": x} for the event a streamed chunk becomes, about twice a second, else {}.

    From the engine's own running count ("timings" on every chunk, asked for with
    timings_per_token), so it ends on the same number as the finished reply. The
    window used to guess from letters / 4 since the first visible word: 241 shown
    for a real 86 (2026-12-22). An engine that sends no running count (Maya)
    gets no live number rather than a guess."""
    t = obj.get("timings")
    if not isinstance(t, dict):
        return {}
    n, ms = t.get("predicted_n"), t.get("predicted_ms")
    if not isinstance(n, (int, float)) or not isinstance(ms, (int, float)) or n <= 0:
        return {}
    if ms - shown.get("ms", 0) < _LIVE_SPEED_EVERY_MS:
        return {}
    shown.update(ms=ms, tps=round(1000 * n / ms, 1))
    return {"tps": shown["tps"]}


# Notes carried from one turn to the next, per chat (in memory and in the
# chat's own file under data/state_notes, never saved with the chat, so
# compaction and the stored history never see them). Used
# only when earlier reasoning is sent back too (see _StateNotes carry=True):
# then the note was the only earlier text a new message changed. Dropping it
# made hybrid models (Qwen4) re-read from their last checkpoint, often near the
# start: 22,204 of 23,392 tokens, ~40 s before the reply (2026-12-04). Where
# old reasoning is stripped at a new message the re-read happens anyway, so
# notes there stay turn-local as before.
_CARRIED_STATE_NOTES: dict[str, list[dict]] = {}
_CARRIED_STATE_NOTES_MAX_CHATS = 64


# The carried notes are also kept on disk, one small file per chat, still apart
# from the stored chat. In memory only, an app restart lost them: the next
# message's prompt then differed from the third message on, so a chat whose
# model memory was loaded back from disk (kv_disk) was read again almost whole
# anyway. A file is written only when the notes change, the newest
# _CARRIED_STATE_NOTES_MAX_CHATS are kept, and a chat's file goes with the chat
# (chat_purge).
_STATE_NOTES_DIR = DATA / "state_notes"
_SAVED_NOTE_FIELDS = {"body": str, "kind": str, "role": str, "full": bool, "digest": str, "nth": int}


def _state_notes_file(chat_id: str):
    return _STATE_NOTES_DIR / (re.sub(r"[^A-Za-z0-9_-]", "_", chat_id)[:80] + ".json")


def _load_saved_state_notes(chat_id: str) -> list[dict]:
    """The notes a chat had when the app last ran ([] for none, or a file that
    is damaged or belongs to another chat)."""
    try:
        row = load_json(_state_notes_file(chat_id), None)
    except Exception:
        return []
    if not isinstance(row, dict) or row.get("chat_id") != chat_id:
        return []
    out = []
    for rec in row.get("notes") or []:
        if (isinstance(rec, dict) and rec.get("kind") in ("inside", "after")
                and all(isinstance(rec.get(k), t) for k, t in _SAVED_NOTE_FIELDS.items())):
            note = {k: rec[k] for k in _SAVED_NOTE_FIELDS}
            # Absent in a file from before 2026-12-28: the next note is a whole one.
            if isinstance(rec.get("parts"), dict):
                note["parts"] = rec["parts"]
            out.append(note)
    return out


def _write_saved_state_notes(chat_id: str, records: list[dict]) -> None:
    path = _state_notes_file(chat_id)
    try:
        if not records or chat_id in _DELETED_CHAT_IDS:
            path.unlink(missing_ok=True)
            return
        new_file = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        save_json(path, {"chat_id": chat_id, "notes": records})
        if new_file:
            files = sorted(path.parent.glob("*.json"), key=lambda p: p.stat().st_mtime)
            for old in files[:-_CARRIED_STATE_NOTES_MAX_CHATS]:
                old.unlink(missing_ok=True)
    except OSError:
        pass


def _forget_state_notes(chat_id: str) -> None:
    """A deleted chat's notes, in memory and on disk."""
    _CARRIED_STATE_NOTES.pop(chat_id, None)
    try:
        _state_notes_file(chat_id).unlink(missing_ok=True)
    except OSError:
        pass


def _note_anchor_digest(m: dict) -> str:
    """Identifies a message across turns, where the chat is reloaded and the
    message objects are new: role, tool call id and content."""
    content = m.get("content")
    if not isinstance(content, str):
        content = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    raw = f"{m.get('role')}\x00{m.get('tool_call_id') or ''}\x00{content}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()


class _StateNotes:
    """Record of where each task-state note was attached: turn-local, or kept
    for the chat's next turn with carry=True.

    The note used to be rebuilt every round and attached to the newest tool
    result only, so the previous result lost its copy every round. That rewrote
    earlier prompt text each round, and hybrid models (Qwen3.5/3.6/3.8, whose
    recurrent state cannot rewind) then re-read from their last context
    checkpoint, often 8K+ tokens back. Now a note stays on the message it was
    attached to, and a new one is added only when its text changes, so within a
    task the prompt only grows. Placement follows _attach_session_state: inside
    a tool result, or as its own message when the last one is not a tool result.
    Records hold the anchor message itself, so an identity match cannot hit a
    different message that reused a freed object's id."""

    def __init__(self, chat_id: str = "", carry: bool = False) -> None:
        self.placed: list[dict] = []
        self.fast: str | None = None
        self.sent_round = 0
        self.full_round = 0
        # carry: the previous turn's notes go back where they were sent (matched
        # by _note_anchor_digest on the first apply). The first round still adds
        # a fresh note, as before; only the vanishing of the old ones changes.
        self.chat_id = str(chat_id or "")
        self.carry = bool(carry and self.chat_id)
        self.pending: list[dict] = []
        if self.carry:
            # After a restart the notes come from the chat's file.
            self.pending = list(_CARRIED_STATE_NOTES[self.chat_id]
                                if self.chat_id in _CARRIED_STATE_NOTES
                                else _load_saved_state_notes(self.chat_id))
        # The messages of the last request, to see when earlier text changes.
        self.last_wire: list[dict] = []
        # What the chat's file holds, so _save writes only a change.
        self._on_disk: list[dict] = list(self.pending)

    def kept_tokens(self) -> int:
        """Prompt the kept notes add on top of the trimmed messages."""
        return sum(_approx_tokens(p["body"]) + 8 for p in self.placed + self.pending)

    def _told(self, placed: list[dict]) -> dict | None:
        """What `placed` still tells the model, as _note_parts gives it: the
        newest whole note and what came after it. None without a whole note."""
        chain: list[dict] = []
        for p in reversed(placed):
            if not isinstance(p.get("parts"), dict):
                return None
            chain.append(p["parts"])
            if p.get("full"):
                break
        else:
            return None
        told: dict = {}
        for parts in reversed(chain):
            for key, value in parts.items():
                told[key] = told.get(key, []) + value if isinstance(value, list) else value
        return told

    def _news(self, sections: list[str], placed: list[dict]) -> tuple[list[str], bool, bool] | None:
        """What `sections` say that `placed` doesn't: the texts to send, whether
        one of them can't wait for the next refresh, and whether a section is gone,
        which only a whole note can tell. None when a whole note is due anyway."""
        told = self._told(placed)
        if told is None:
            return None
        texts, urgent, now = [], False, _note_parts(sections)
        for s in sections:
            key = _note_section_key(s)
            if s.startswith(_STATE_NOTE_ONCE_PREFIXES):
                if any(s in p["body"] for p in placed):
                    continue
            elif key == _STATE_NOTE_LEDGER:
                # The ledger's oldest lines drop off as new ones come: go on after
                # the longest run of lines that ends the notes above and starts it.
                had, lines = told.get(key) or [], now[key]
                same = next((n for n in range(min(len(had), len(lines)), 0, -1)
                             if had[-n:] == lines[:n]), 0)
                if same == len(lines):
                    continue
                rows = s.split("\n")
                s = "\n".join(rows[:1] + rows[1 + same:])
            elif told.get(key) == now[key]:
                continue
            texts.append(s)
            urgent = urgent or not s.startswith(_STATE_NOTE_SLOW_PREFIXES)
        gone = [k for k in told if k not in now]
        slow = {_note_section_key(p) for p in _STATE_NOTE_SLOW_PREFIXES}
        return texts, urgent or any(k not in slow for k in gone), bool(gone)

    def _restore(self, wire: list[dict], round_no: int = 0) -> None:
        """Re-anchor the carried notes on this turn's message objects."""
        seen: dict[str, int] = {}
        for m in wire:
            if not isinstance(m, dict):
                continue
            d = _note_anchor_digest(m)
            nth = seen.get(d, 0)
            seen[d] = nth + 1
            rec = next((p for p in self.pending if p["digest"] == d and p["nth"] == nth), None)
            if rec is not None:
                self.placed.append({k: v for k, v in rec.items() if k not in ("digest", "nth")}
                                   | {"anchor": m})
        self.pending = []
        # The refreshes go on counting where the last turn stopped.
        self.sent_round = round_no - self._rounds_after(wire, self.placed[-1:])
        self.full_round = round_no - self._rounds_after(
            wire, [p for p in self.placed if p.get("full")][-1:])

    @staticmethod
    def _rounds_after(wire: list[dict], note: list[dict]) -> int:
        """How many replies came after the message `note` (one or none) is on."""
        count = 0
        for m in reversed(wire if note else []):
            if m is note[0]["anchor"]:
                break
            count += isinstance(m, dict) and m.get("role") == "assistant"
        return count

    def _save(self, wire: list[dict]) -> None:
        """Keep this turn's notes for the chat's next turn."""
        records = []
        if self.placed:
            seen: dict[str, int] = {}
            for m in wire:
                if not isinstance(m, dict):
                    continue
                d = _note_anchor_digest(m)
                nth = seen.get(d, 0)
                seen[d] = nth + 1
                rec = next((p for p in self.placed if p["anchor"] is m), None)
                if rec is not None:
                    records.append({k: v for k, v in rec.items() if k != "anchor"}
                                   | {"digest": d, "nth": nth})
        _CARRIED_STATE_NOTES.pop(self.chat_id, None)
        if records:
            _CARRIED_STATE_NOTES[self.chat_id] = records
            while len(_CARRIED_STATE_NOTES) > _CARRIED_STATE_NOTES_MAX_CHATS:
                _CARRIED_STATE_NOTES.pop(next(iter(_CARRIED_STATE_NOTES)))
        if records != self._on_disk:
            _write_saved_state_notes(self.chat_id, records)
            self._on_disk = list(records)

    def apply(self, wire: list[dict], header: str, sections: list[str], role: str,
              round_no: int, allow_new: bool = True,
              brief: list[str] | None = None, ctx: int = 0) -> list[dict]:
        """`ctx`, the context size, sets how many notes may pile up (see
        _state_note_hard_limit). `brief`, when given, is what an unchanged note's periodic refresh
        carries while a full note is still in the prompt: a short reminder
        instead of the whole note. With it, a changed note carries only what the
        kept notes don't say yet (_news). The whole note goes out when none
        survives (trimmed, folded, or the pile-up reset), when a section is gone,
        and every _STATE_NOTE_FULL_EVERY rounds. Without `brief` (an authorized
        engagement, whose scope must stay in view) every note is a whole one.

        Full refreshes made the notes outgrow _STATE_NOTE_KEEP_TOKENS every
        ~14 rounds on a long task (two ~3,600-token notes), and each reset
        made a hybrid model re-read most of the prompt: ~19 of 118 minutes of
        one run went to those re-reads."""
        if self.pending:
            self._restore(wire, round_no)
        out = self._apply(wire, header, sections, role, round_no, allow_new, brief, ctx)
        if self.carry:
            self._save(wire)
        return out

    def _apply(self, wire: list[dict], header: str, sections: list[str], role: str,
               round_no: int, allow_new: bool, brief: list[str] | None,
               ctx: int = 0) -> list[dict]:
        ids = {id(m) for m in wire}
        # Notes whose message was trimmed or folded away are gone with it.
        self.placed = [p for p in self.placed if id(p["anchor"]) in ids
                       and any(m is p["anchor"] for m in wire)]
        fast = "\n\n".join(s for s in sections if not s.startswith(_STATE_NOTE_SLOW_PREFIXES))
        changed_at = _first_change(self.last_wire, wire)
        self.last_wire = list(wire)
        kept = self.kept_tokens()
        if kept > _state_note_hard_limit(ctx):
            self.placed = []
        elif changed_at is not None and kept > _STATE_NOTE_KEEP_TOKENS:
            # Read again from there on anyway: the notes past it go for free.
            still = {id(m) for m in wire[:changed_at]}
            self.placed = [p for p in self.placed if id(p["anchor"]) in still]
        if allow_new and sections and wire:
            news = self._news(sections, self.placed) if brief else None
            if not brief:
                changed = not self.placed or fast != self.fast
            elif news is None:
                changed = True      # no whole note is left: a fold took it
            else:
                # The first round after a message also brings the slow sections
                # up to date, as the whole note it used to get did.
                changed = news[1] or (self.fast is None and bool(news[0] or news[2]))
            stale = changed or round_no - self.sent_round >= _STATE_NOTE_REFRESH_EVERY
            if stale:
                anchor = wire[-1]
                kind = ("inside" if anchor.get("role") == "tool"
                        and isinstance(anchor.get("content"), str) else "after")
                # Same anchor as the newest note (no new message since): replace it.
                self.placed = [p for p in self.placed if p["anchor"] is not anchor]
                news = self._news(sections, self.placed) if brief else None
                full = (news is None or (changed and news[2])
                        or round_no - self.full_round >= _STATE_NOTE_FULL_EVERY)
                # A section that never changes (the attached skill) goes out once:
                # it stays in the prompt with the note that carried it. Repeated in
                # every full note it filled the kept notes past
                # _STATE_NOTE_KEEP_TOKENS within a few plan updates, and each reset
                # made the model read the whole chat again (2026-12-11: a 1.7k-token
                # skill, 30,530 tokens re-read mid-task). Sent again after a reset.
                parts = [s for s in sections
                         if not (s.startswith(_STATE_NOTE_ONCE_PREFIXES)
                                 and any(s in p["body"] for p in self.placed))]
                if not full:
                    parts = [_STATE_NOTE_NEWS_LINE] + news[0] if changed and news[0] else brief
                body = header + "\n" + "\n\n".join(parts)
                self.placed.append({"anchor": anchor, "body": body, "kind": kind,
                                    "role": role, "full": full,
                                    "parts": (_note_parts(sections) if full else
                                              _note_parts(news[0]) if changed else {})})
                self.sent_round = round_no
                if full:
                    self.full_round = round_no
            self.fast = fast
        if not self.placed:
            return wire
        out: list[dict] = []
        for m in wire:
            rec = next((p for p in self.placed if p["anchor"] is m), None)
            if rec is None:
                out.append(m)
            elif rec["kind"] == "inside":
                out.append(dict(m, content=f"{m['content']}\n\n{rec['body']}"))
            else:
                out.append(m)
                out.append({"role": rec["role"], "content": rec["body"]})
        return out
