# SPDX-License-Identifier: AGPL-3.0-only
"""Chats kept on disk: llama-server's slot saved to a file, so a long chat
isn't read again from the start after a restart or a model reload.

Measured 2026-12-10 (Qwen4-35B-A3B IQ3_S, RTX 4090, NVMe): a 139,730-token
chat saved to a 2.4 GB file in 3.7 s and loaded back in 3.3 s after a real
restart, where reading it again took 33 s. The reply after loading matched the
uninterrupted one word for word, and MTP drafting was unaffected.

How it runs, with no settings:
- llama-server gets --slot-save-path data/kv_cache when its build has the
  flag and it serves one chat at a time (--parallel 1). Maya and the vision
  helper take no part.
- A chat's turn calls claim() before each request. The first time this server
  process sees the chat, a file saved for the same model, launch, build and
  system prompt + tools is loaded into the slot; llama-server then reads only
  what is new.
- When a turn ends and nothing else uses the model for IDLE_SAVE_S, the chat
  is saved if it is long (MIN_TOKENS) and has changed enough since its last
  save. Before Accuretta stops the server (model switch, Stop, exit) the chat
  in the slot is saved too.
- A side call (summary, image description, sub-agent) takes the slot. The chat
  is then left to llama-server's own RAM cache and not saved from the slot.
- Files stay within a disk budget, least recently used out first, and are
  deleted with their chat.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

from accuretta.core.paths import DATA
from accuretta.runtime import read_ahead
from accuretta.runtime.system_ram import _system_ram_info


KV_DIR = DATA / "kv_cache"
MIN_TOKENS = 16_384          # shorter chats are read again in a few seconds
RESAVE_TOKENS = 32_768       # ...and a saved chat is written again after this much change
IDLE_SAVE_S = 45.0           # quiet time after a turn before its chat is saved
BUDGET_MAX = 48 * 2**30      # never more than this on disk
BUDGET_SHARE = 0.2           # ...or this share of the disk space free for it
DISK_RESERVE = 10 * 2**30    # never leave the disk with less than this free
RAM_CACHE_MIB = 8192         # llama-server's own cache of chats it sets aside, unless told otherwise
_HOLDS_CHAT = 0.9            # a slot with less than this share of the chat holds something else
_SLOT_TIMEOUT_S = 300.0
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_APP_CHAT_ID = re.compile(r"[0-9a-f]{12}")

# Launch flags that don't change what a saved slot holds: where and how the
# server runs, batch sizes, threads, layer placement, drafting. Everything
# else on the command line (cache types, flash attention, rope settings, model
# overrides...) is part of the fingerprint, so a file is only loaded into a
# server that would have computed the same thing.
_FREE_FLAGS_WITH_VALUE = {
    "--port", "--host", "-c", "--ctx-size", "--slot-save-path", "--fit-target",
    "-b", "--batch-size", "-ub", "--ubatch-size", "-t", "--threads", "-tb",
    "--threads-batch", "--parallel", "-np", "--cache-ram", "-cram", "--ctx-checkpoints",
    "-ngl", "--n-gpu-layers", "--gpu-layers", "--n-cpu-moe", "-ncmoe", "-ot",
    "--override-tensor", "--load-mode", "--lazy-mode", "--mmproj-offload",
    "--checkpoint-min-step", "--checkpoint-every-n-tokens", "--moe-cache-mib",
}
_FREE_FLAGS_ALONE = {"--metrics", "--no-warmup", "--no-mmproj-offload", "--mlock", "--no-mmap"}


class _State:
    def __init__(self):
        self.lock = threading.RLock()       # one slot action at a time
        self.on = False
        self.pid = 0
        self.base = ""
        self.fp: dict = {}
        self.ctx = 0
        self.ram_cache = 0                   # bytes llama-server may keep of chats it sets aside
        self.props_read = False
        self.served: set[str] = set()       # chats this server process has seen
        self.owner = ""                      # the chat whose turn last used the slot
        self.owner_sig = ""
        self.owner_tokens = 0
        self.dirty = False                   # the slot holds more than the owner's file
        self.gen = 0                         # bumped by every use; stale idle saves skip
        self.log: Callable[[str], None] | None = None


_S = _State()


def _say(line: str) -> None:
    print(f"[kv-disk] {line}", file=sys.stderr)
    if _S.log:
        try:
            _S.log(f"[accuretta] {line}")
        except Exception:
            pass


# ---- launch ----------------------------------------------------------------

def launch_flags(caps: dict, n_parallel: int) -> list[str]:
    """The flag that lets llama-server save slots, when it can be used."""
    if not caps.get("slot_save") or n_parallel != 1:
        return []
    try:
        KV_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return []
    return ["--slot-save-path", str(KV_DIR)]


def fingerprint(cmd: list, model_path: str) -> dict:
    """What a saved slot must match: the model file and the launch flags that
    change what the cache holds."""
    kept, skip = [], False
    for tok in [str(t) for t in cmd[1:]]:
        if skip:
            skip = False
            continue
        flag = tok.split("=", 1)[0]
        if flag in _FREE_FLAGS_WITH_VALUE or flag.startswith("--spec-") or flag.startswith("--draft"):
            skip = "=" not in tok
            continue
        if flag in _FREE_FLAGS_ALONE or flag == "-m" or flag == "--model":
            skip = flag in ("-m", "--model")
            continue
        kept.append(tok)
    try:
        st = os.stat(model_path)
        model = [os.path.normcase(os.path.abspath(model_path)), st.st_size, st.st_mtime_ns]
    except OSError:
        model = [model_path, 0, 0]
    return {"model": model, "flags": hashlib.sha256(json.dumps(kept).encode()).hexdigest()[:16]}


def ram_cache_bytes(caps: dict, cmd: list) -> int:
    """How much of the chats it sets aside this llama-server keeps in RAM."""
    if not caps.get("cache_ram"):
        return 0
    mib = RAM_CACHE_MIB
    words = [w for tok in cmd for w in str(tok).split("=", 1)]
    for flag, value in zip(words, words[1:]):
        if flag in ("--cache-ram", "-cram"):
            try:
                mib = int(value)
            except ValueError:
                return 0
    return mib * 2**20 if mib >= 0 else 1 << 62      # -1: no limit


def server_launched(pid: int, base_url: str, fp: dict, ctx: int,
                    log: Callable[[str], None] | None = None, ram_cache: int = 0) -> None:
    """A llama-server that can save slots was just started."""
    with _S.lock:
        _S.on, _S.pid, _S.base, _S.fp, _S.ctx = True, int(pid), base_url.rstrip("/"), dict(fp), int(ctx)
        _S.ram_cache = int(ram_cache)
        _S.props_read = False
        _S.served = set()
        _S.owner, _S.owner_sig, _S.owner_tokens, _S.dirty = "", "", 0, False
        _S.gen += 1
        _S.log = log


def server_stopping(pid: int) -> None:
    """Accuretta is about to stop the server: save the chat in the slot."""
    with _S.lock:
        if not _S.on or _S.pid != int(pid):
            return
        try:
            if _S.dirty:
                _save_owner(force=True)
        finally:
            _S.on = False
            _S.gen += 1


def save_before_close() -> None:
    """Shutting down: a chat that ended less than IDLE_SAVE_S ago is saved first."""
    with _S.lock:
        if _S.on and _S.dirty:
            _save_owner(force=True)


def _read_props() -> None:
    """The build and the real context size, once per server (it answers by the
    time a turn reaches it)."""
    if _S.props_read:
        return
    _S.props_read = True
    try:
        with urllib.request.urlopen(f"{_S.base}/props", timeout=5) as r:
            props = json.loads(r.read())
        _S.fp["build"] = str(props.get("build_info") or "")
        n_ctx = int(((props.get("default_generation_settings") or {}).get("n_ctx")) or 0)
        if n_ctx > 0:
            _S.ctx = n_ctx
    except Exception:
        _S.fp["build"] = "?"


# ---- files -------------------------------------------------------------------

def _bin(chat_id: str) -> Path:
    return KV_DIR / f"{chat_id}.bin"


def _new_bin(chat_id: str) -> Path:
    return KV_DIR / f"{chat_id}.new.bin"


def _meta_path(chat_id: str) -> Path:
    return KV_DIR / f"{chat_id}.json"


def _read_meta(chat_id: str) -> dict:
    try:
        meta = json.loads(_meta_path(chat_id).read_text(encoding="utf-8"))
        if isinstance(meta, dict) and _bin(chat_id).stat().st_size == int(meta.get("bytes") or -1):
            return meta
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _write_meta(chat_id: str, meta: dict) -> None:
    tmp = _meta_path(chat_id).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta), encoding="utf-8")
    os.replace(tmp, _meta_path(chat_id))


def _usable(meta: dict, sig: str) -> bool:
    return (bool(meta) and meta.get("fp") == _S.fp and meta.get("sig") == sig
            and MIN_TOKENS * _HOLDS_CHAT <= int(meta.get("n_tokens") or 0) <= (_S.ctx or 1 << 62))


def _delete(chat_id: str) -> None:
    for p in (_bin(chat_id), _new_bin(chat_id), _meta_path(chat_id),
              _meta_path(chat_id).with_suffix(".json.tmp")):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def forget(chat_id: str) -> None:
    """Delete a chat's saved slot (the chat was deleted)."""
    cid = str(chat_id or "")
    if not _SAFE_ID.fullmatch(cid):
        return
    with _S.lock:
        if _S.owner == cid:
            _S.owner, _S.dirty = "", False
        _S.served.discard(cid)
        _delete(cid)


def sweep(live_ids: set) -> int:
    """At startup: delete files of chats that are gone and saves cut short."""
    n = 0
    try:
        paths = list(KV_DIR.iterdir())
    except OSError:
        return 0
    for p in paths:
        if p.name.endswith(".new.bin"):      # a save cut short; the file it was for is untouched
            p.unlink(missing_ok=True)
    stems = {p.name.split(".", 1)[0] for p in paths if p.suffix in (".bin", ".json", ".tmp")}
    for cid in stems:
        gone = bool(_APP_CHAT_ID.fullmatch(cid)) and cid not in live_ids
        if gone or (_SAFE_ID.fullmatch(cid) and not _read_meta(cid)):
            _delete(cid)
            n += 1
    return n


def _enforce_budget(keep: str) -> None:
    files = []
    for p in KV_DIR.glob("*.bin"):
        try:
            meta = _read_meta(p.stem)
            files.append((float(meta.get("used_at") or p.stat().st_mtime), p.stem, p.stat().st_size))
        except OSError:
            continue
    total = sum(size for _, _, size in files)
    try:
        free = shutil.disk_usage(KV_DIR).free
    except OSError:
        return
    budget = min(BUDGET_MAX, (free + total) * BUDGET_SHARE)
    for _, cid, size in sorted(files):
        if total <= budget:
            break
        if cid != keep:
            _delete(cid)
            total -= size


# ---- slot actions -------------------------------------------------------------

def _slot_action(action: str, filename: str) -> dict:
    req = urllib.request.Request(f"{_S.base}/slots/0?action={action}",
                                 json.dumps({"filename": filename}).encode(),
                                 {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=_SLOT_TIMEOUT_S) as r:
        return json.loads(r.read())


def _bytes_per_token() -> float:
    for p in KV_DIR.glob("*.json"):
        meta = _read_meta(p.stem)
        if meta.get("fp") == _S.fp and meta.get("n_tokens"):
            return int(meta["bytes"]) / int(meta["n_tokens"])
    return 24_000.0


def _save_owner(force: bool) -> bool:
    """Save the chat in the slot (caller holds the lock)."""
    cid, tokens = _S.owner, _S.owner_tokens
    if not cid or tokens < MIN_TOKENS:
        return False
    _read_props()
    meta = _read_meta(cid)
    last = int(meta.get("n_tokens") or 0) if _usable(meta, _S.owner_sig) else 0
    if last and abs(tokens - last) < (1 if force else max(RESAVE_TOKENS, last // 4)):
        return False
    try:
        free = shutil.disk_usage(KV_DIR).free
    except OSError:
        return False
    if free - tokens * _bytes_per_token() < DISK_RESERVE:
        return False
    t = time.perf_counter()
    # Into a file of its own first, so a bad save never replaces a good one.
    fresh = _new_bin(cid)
    try:
        out = _slot_action("save", fresh.name)
        n_saved, n_bytes = int(out.get("n_saved") or 0), int(out.get("n_written") or 0)
        if n_saved <= 0 or n_bytes <= 0 or fresh.stat().st_size != n_bytes:
            raise ValueError(f"unexpected save result {out}")
        if n_saved < tokens * _HOLDS_CHAT:
            # The slot holds something else by now: a program that asked the
            # server directly, past other_use(). On 2026-12-24 that saved 158
            # tokens over a 61,000-token chat, and after the restart the whole
            # chat was read again.
            fresh.unlink(missing_ok=True)
            _S.dirty = False
            _say(f"did not save this chat's memory: the model holds something else ({n_saved:,} tokens)")
            return False
        os.replace(fresh, _bin(cid))
    except Exception as e:
        try:
            fresh.unlink(missing_ok=True)
        except OSError:
            pass
        _say(f"could not save this chat's memory to disk: {e}")
        return False
    now = time.time()
    _write_meta(cid, {"chat_id": cid, "n_tokens": n_saved, "bytes": n_bytes, "sig": _S.owner_sig,
                      "fp": _S.fp, "saved_at": now, "used_at": now})
    _S.dirty = False
    _say(f"saved chat memory to disk: {n_saved:,} tokens, {n_bytes / 2**30:.1f} GB "
         f"in {time.perf_counter() - t:.1f} s")
    _enforce_budget(keep=cid)
    return True


def prompt_signature(messages: list, tools) -> str:
    """The start of what the model reads: the system prompt (which carries the
    folded history) and the tools. A saved slot helps only while these match."""
    first = messages[0] if messages else None
    return hashlib.sha256(json.dumps([first, tools], sort_keys=True, default=str)
                          .encode("utf-8", "replace")).hexdigest()[:24]


def claim(chat_id: str, sig: str) -> dict | None:
    """Before a turn's request: the slot is this chat's now; load the chat
    from disk if this server hasn't seen it yet. Returns what was loaded."""
    cid = str(chat_id or "")
    read_ahead.stop()
    with _S.lock:
        if not _S.on or not _SAFE_ID.fullmatch(cid):
            return None
        _S.gen += 1
        loaded = None
        if cid not in _S.served:
            _S.served.add(cid)
            _read_props()
            meta = _read_meta(cid)
            if _usable(meta, sig):
                if _S.owner and _S.owner != cid and _S.dirty:
                    _save_owner(force=False)   # the slot is about to be overwritten
                t = time.perf_counter()
                try:
                    out = _slot_action("restore", _bin(cid).name)
                    n = int(out.get("n_restored") or 0)
                    if n <= 0:
                        raise ValueError(f"unexpected restore result {out}")
                    loaded = {"tokens": n, "seconds": round(time.perf_counter() - t, 1)}
                    _write_meta(cid, {**meta, "used_at": time.time()})
                    _say(f"loaded chat memory from disk: {n:,} tokens in {loaded['seconds']} s")
                except Exception as e:
                    _delete(cid)
                    _say(f"could not load this chat's memory from disk, reading it instead: {e}")
        if _S.owner != cid:
            _S.owner, _S.owner_tokens, _S.dirty = cid, 0, False
        _S.owner_sig = sig
        return loaded


def turn_done(chat_id: str, tokens: int) -> None:
    """A turn ended: save its chat once the model has been idle a while."""
    with _S.lock:
        if not _S.on or _S.owner != str(chat_id or ""):
            return
        _S.owner_tokens, _S.dirty = int(tokens or 0), True
        _S.gen += 1
        gen = _S.gen
    timer = threading.Timer(IDLE_SAVE_S, _idle_save, args=(gen,))
    timer.daemon = True
    timer.start()


def _idle_save(gen: int) -> None:
    with _S.lock:
        if _S.on and _S.gen == gen and _S.dirty:
            _save_owner(force=False)


def can_set_aside() -> bool:
    """Whether something else may take the slot without a message asking for it:
    going back to the chat in it must stay as quick as it is. Saves that chat
    first when that was still to come, and leaves the slot to the caller."""
    with _S.lock:
        if not _S.on or not _S.ram_cache:
            return False
        if _S.owner:
            if _S.owner_tokens <= 0:
                return False                 # its last turn didn't end, so its size isn't known
            if _S.dirty:
                _save_owner(force=False)
            meta = _read_meta(_S.owner)
            per_token = (int(meta["bytes"]) / int(meta["n_tokens"])
                         if _usable(meta, _S.owner_sig) else _bytes_per_token())
            size = _S.owner_tokens * per_token
            ram = _system_ram_info()
            if size > _S.ram_cache * 0.8 or (ram and size > ram[1] * 1e9 * 0.8):
                return False
        _S.owner, _S.dirty = "", False
        _S.gen += 1
        return True


def other_use(base_url: str | None = None) -> None:
    """Something other than a chat turn (a summary, an image description, a
    sub-agent) is about to use the model's slot."""
    read_ahead.stop()
    with _S.lock:
        if not _S.on or (base_url and base_url.rstrip("/") != _S.base):
            return
        _S.owner, _S.dirty = "", False
        _S.gen += 1
