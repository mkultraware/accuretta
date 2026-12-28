# SPDX-License-Identifier: AGPL-3.0-only
"""Lets the engine read the start of a chat before its first message is sent.

Engines keep what they read last and go on from it when the next request starts
with the same text. So the system prompt and the tools (about 7,000 tokens, 2 to
12 seconds on an RTX 4090) can be read while nobody waits for them. What is
read when is decided in agent/head_start; this is the part that talks to the
engine, and that makes way: stop() is called by everything that needs the model.

llama-server reads in short steps, each the beginning of the same text and a
little longer, so a message that arrives in between waits for half a second of
work at most, on slow PCs too. Maya's server takes chat requests only, so there
it is one request, which ends when its connection closes.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import urllib.parse
import urllib.request

FIRST_STEP = 256             # tokens; the steps after it follow the speed measured
STEP_S = 0.5
MAX_STEP = 4096
GIVE_UP_S = 180.0            # a PC this slow has read enough to feel it
_TIMEOUT_S = 120.0

_lock = threading.Lock()
_reading: "Reading | None" = None
_slot = ""                   # the name (head_key) of the start the engine's memory begins with
_slot_pid = 0
_slot_request: dict = {}     # ... and what it is made of, to see how much of another it shares
_used_pid = 0                # the engine process a chat has used


class Reading:
    """One start being read. `off` is set when the model is needed."""

    def __init__(self, key: str, pid: int):
        self.key, self.pid = key, pid
        self.off = threading.Event()
        self._conn: http.client.HTTPConnection | None = None

    def cancel(self) -> None:
        self.off.set()
        conn = self._conn
        if conn is not None and conn.sock is not None:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _known(key: str, pid: int) -> bool:
    return ((_slot, _slot_pid) == (key, pid)
            or (_reading is not None and not _reading.off.is_set()
                and (_reading.key, _reading.pid) == (key, pid)))


def known(key: str, pid: int) -> bool:
    """Whether the engine has this text, or is reading it now."""
    with _lock:
        return _known(key, pid)


def begin(key: str, pid: int) -> Reading | None:
    """Start on this text. None when that isn't needed."""
    global _reading
    with _lock:
        if _known(key, pid):
            return None
        old, _reading = _reading, Reading(key, pid)
        new = _reading
    if old is not None:
        old.cancel()
    return new


def done(reading: Reading, complete: bool, request: dict | None = None) -> None:
    global _reading, _slot, _slot_pid, _slot_request
    with _lock:
        if _reading is not reading:
            return                       # something else has the model by now
        _reading = None
        if complete:
            _slot, _slot_pid, _slot_request = reading.key, reading.pid, request or {}


def stop() -> None:
    """The model is needed. Whatever was read so far is kept and used if it fits."""
    global _reading, _slot
    with _lock:
        old, _reading, _slot = _reading, None, ""
    if old is not None:
        old.cancel()


def slot_taken(key: str, pid: int, request: dict | None = None) -> None:
    """A chat that starts with `key` goes to the engine now."""
    global _slot, _slot_pid, _slot_request, _used_pid
    stop()
    with _lock:
        _slot, _slot_pid, _slot_request, _used_pid = key, pid, request or {}, pid


def in_memory(pid: int) -> dict:
    """The start (request_head.head_of) this engine's memory begins with."""
    return _slot_request if _slot and _slot_pid == pid else {}


def used(pid: int) -> bool:
    """Whether this engine process holds a chat."""
    return _used_pid == pid


# ---- llama-server --------------------------------------------------------------

def _post(base: str, path: str, body: dict) -> dict:
    # Not llama_post: this is no work for the user's token counter, and no side
    # call that pushes itself aside.
    req = urllib.request.Request(base + path, json.dumps(body).encode("utf-8"),
                                 {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as r:
        return json.loads(r.read())


def start_tokens(base: str, request: dict) -> list[int]:
    """The tokens every first message of this request comes after: what two
    prompts with different messages have in common."""
    found: list[int] | None = None
    for words in ("Aa", "7 b"):
        body = {**request, "messages": [*request["messages"], {"role": "user", "content": words}]}
        prompt = str(_post(base, "/apply-template", body).get("prompt") or "")
        tokens = _post(base, "/tokenize", {"content": prompt, "add_special": True,
                                           "parse_special": True}).get("tokens") or []
        if found is None:
            found = tokens
            continue
        found = found[:shared(found, tokens)]
    return [int(t) for t in found or []]


def shared(a: list[int], b: list[int]) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def read_steps(reading: Reading, base: str, tokens: list[int], have: int = 0) -> bool:
    """True when all of it was read, False when the model was needed before.
    `have` tokens of it are in the engine's memory: a first step that ends
    before them would throw the rest of them away."""
    begun, at, size = time.monotonic(), have, FIRST_STEP
    while at < len(tokens):
        if reading.off.is_set() or time.monotonic() - begun > GIVE_UP_S:
            return False
        at = min(len(tokens), at + size)
        t = time.monotonic()
        _post(base, "/completion", {"prompt": tokens[:at], "n_predict": 0, "cache_prompt": True})
        size = int(max(64, min(MAX_STEP, size * STEP_S / max(time.monotonic() - t, 0.01))))
    return not reading.off.is_set()


# ---- Maya ----------------------------------------------------------------------

def read_as_chat(reading: Reading, base: str, request: dict) -> bool:
    """The same for a server that takes chats only: one word is asked for, and the
    engine keeps the place where the system prompt ends."""
    at = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(at.hostname or "127.0.0.1", at.port or 80, timeout=GIVE_UP_S)
    body = {**request, "messages": [*request["messages"], {"role": "user", "content": "hi"}],
            "stream": True, "max_tokens": 1}
    try:
        conn.connect()
        reading._conn = conn
        if reading.off.is_set():
            return False
        conn.request("POST", "/v1/chat/completions", json.dumps(body).encode("utf-8"),
                     {"Content-Type": "application/json"})
        answer = conn.getresponse()
        answer.read()
        return answer.status == 200 and not reading.off.is_set()
    finally:
        reading._conn = None
        conn.close()
