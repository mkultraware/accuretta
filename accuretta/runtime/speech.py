# SPDX-License-Identifier: AGPL-3.0-only
"""Speech to text: the microphone in the message box.

Moonshine (streaming medium, 245 million parameters, English) run by
transcribe.cpp, both MIT. The page records from the moment the button is
pressed; meanwhile the model loads in a process of its own (speech_worker.py),
which takes about a sixth of a second. When the last microphone stops, that
process ends and Windows has all its memory back. It uses the processor only,
so the chat model keeps the whole graphics card.

What somebody says stays in memory: nothing here writes sound or its text to disk
or to a log.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from accuretta.core.paths import DATA
from accuretta.core.paths import ROOT
from accuretta.core.paths import USER_DIR
from accuretta.core.settings import _offline_active
from accuretta.runtime.maya_find import _own_python
from accuretta.security.child_env import _child_env


SPEECH_DIR = USER_DIR / "bin" / "speech"
_PROGRAM, _MODEL = "program", "moonshine-streaming-medium-Q8_0.gguf"

# Fixed versions with their checksums, so everybody runs what was tested.
_PARTS = (
    {"what": "program",
     "url": "https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/"
            "transcribe-native-0.6.0-windows-x86_64-cpu-vulkan.tar.gz",
     "size": 18_044_508, "sha256": "d30604227513b5b6545544940806379b5d4e2349efd47265d4db6611cdab453f"},
    {"what": "model",
     "url": "https://huggingface.co/handy-computer/moonshine-streaming-medium-gguf/resolve/"
            "56302cde2ae162d1357a833d91775bcd06e91e1b/moonshine-streaming-medium-Q8_0.gguf",
     "size": 295_793_568, "sha256": "f7c9564249b508f6012927ec4f9e536087da53a7047f858ca9975bea5f75299e"},
)
DOWNLOAD_BYTES = sum(p["size"] for p in _PARTS)

# A page that went away without saying so (a phone that locked, a closed tab)
# must not keep the model in memory.
IDLE_S = 20.0
_ANSWER_S = 60.0


# ---- the program and the model

def installed() -> bool:
    return ((SPEECH_DIR / _PROGRAM / "transcribe.dll").is_file()
            and (SPEECH_DIR / _MODEL).is_file()
            and (SPEECH_DIR / _MODEL).stat().st_size == _PARTS[1]["size"])


_job_lock = threading.Lock()
_job: dict = {"status": "idle"}     # idle, downloading, done, failed


def speech_state() -> dict:
    with _job_lock:
        job = dict(_job)
    return {"supported": os.name == "nt", "installed": installed(), "offline": bool(_offline_active),
            "download_mb": round(DOWNLOAD_BYTES / 1e6), "job": job}


def _set_job(**fields) -> None:
    with _job_lock:
        _job.update(fields)


def _fetch(part: dict, dest: Path, before: int) -> None:
    request = urllib.request.Request(part["url"], headers={"User-Agent": "Accuretta"})
    digest, done, told = hashlib.sha256(), 0, 0.0
    with urllib.request.urlopen(request, timeout=30) as reply, dest.open("wb") as out:
        while chunk := reply.read(256 * 1024):
            out.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if done > part["size"]:
                break
            if time.monotonic() - told > .25:
                told = time.monotonic()
                _set_job(done_mb=round((before + done) / 1e6))
    if done != part["size"]:
        raise RuntimeError("The download is incomplete.")
    if digest.hexdigest() != part["sha256"]:
        raise RuntimeError("The downloaded file failed verification.")


def _unpack(archive: Path, dest: Path) -> None:
    """The program's DLLs and its licences, by name, so nothing lands anywhere else.
    The 43 MB graphics card part stays out: speech runs on the processor."""
    with tarfile.open(archive, "r:gz") as pack:
        for item in pack:
            parts = item.name.replace("\\", "/").split("/")[1:]
            if not item.isfile() or not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
                continue
            library = len(parts) == 1 and parts[0].endswith(".dll") and parts[0] != "ggml-vulkan.dll"
            if not library and parts[0] != "licenses":
                continue
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with pack.extractfile(item) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
    if not (dest / "transcribe.dll").is_file():
        raise RuntimeError("The downloaded file is invalid.")


def _install() -> None:
    work = SPEECH_DIR.with_name(f"speech-{uuid.uuid4().hex[:8]}.part")
    try:
        work.mkdir(parents=True)
        need = DOWNLOAD_BYTES + 100_000_000
        if shutil.disk_usage(work).free < need:
            raise RuntimeError(f"Not enough disk space. Required: {round(need / 1e6)} MB.")
        before = 0
        for part, name in zip(_PARTS, ("program.tar.gz", _MODEL)):
            _fetch(part, work / name, before)
            before += part["size"]
        _unpack(work / "program.tar.gz", work / _PROGRAM)
        (work / "program.tar.gz").unlink()
        shutil.rmtree(SPEECH_DIR, ignore_errors=True)
        work.replace(SPEECH_DIR)
        _set_job(status="done", done_mb=round(DOWNLOAD_BYTES / 1e6))
    except Exception as exc:
        text = str(exc) if isinstance(exc, RuntimeError) else "Couldn't download dictation. Check your internet connection."
        _set_job(status="failed", error=text)
        print(f"  speech: install failed ({type(exc).__name__}: {exc})", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def start_speech_install() -> tuple[int, dict]:
    if os.name != "nt":
        return 409, {"error": "Dictation is only available on Windows."}
    if installed():
        return 200, speech_state()
    if _offline_active:
        return 409, {"error": "Downloads are disabled in offline mode."}
    with _job_lock:
        if _job.get("status") != "downloading":
            _job.clear()
            _job.update(status="downloading", done_mb=0)
            threading.Thread(target=_install, name="speech-install", daemon=True).start()
    return 202, speech_state()


# ---- how a microphone started

STARTS_FILE = DATA / "speech_starts.json"


def note_start(steps, phone: bool) -> None:
    """Keep how the last 20 microphones started, for faults on a phone that can't be
    looked into: times and names of steps ("812 new sound"), never sound or words."""
    steps = [s for s in steps if isinstance(s, str) and re.fullmatch(r"[\w ,-]{1,60}", s)][:30] if isinstance(steps, list) else []
    if not steps:
        return
    try:
        seen = json.loads(STARTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = []
    seen = (seen if isinstance(seen, list) else [])[-19:]
    seen.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "phone": bool(phone), "steps": steps})
    try:
        STARTS_FILE.write_text(json.dumps(seen, indent=1), encoding="utf-8")
    except OSError:
        pass


# ---- the running model

class SpeechWorker:
    """One helper process, shared by every page that has its microphone on."""

    def __init__(self, command: list[str] | None = None):
        self._command = command             # tests swap in a small stand-in
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()       # one piece of sound at a time
        self._pages: dict[str, float] = {}  # page -> when it was last heard from
        self._pages_lock = threading.Lock()
        self._watching = False

    def alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def _start(self) -> None:
        if self.alive():
            return
        threads = max(2, min(4, (os.cpu_count() or 4) // 2))
        # In a packaged .exe, sys.executable is Accuretta itself, not Python.
        python = (shutil.which("python") or shutil.which("py")) if getattr(sys, "frozen", False) else _own_python()
        if not python:
            raise RuntimeError("Dictation requires Python on PATH.")
        command = self._command or [python, "-u", str(ROOT / "speech_worker.py"),
                                    str(SPEECH_DIR / _PROGRAM), str(SPEECH_DIR / _MODEL), str(threads)]
        self._proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=_child_env(), cwd=str(ROOT),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    def _note(self, page: str) -> None:
        with self._pages_lock:
            self._pages[page] = time.monotonic()
            if self._watching:
                return
            self._watching = True
        threading.Thread(target=self._watch, name="speech-watch", daemon=True).start()

    def _watch(self) -> None:
        while True:
            time.sleep(min(1.0, IDLE_S / 4))
            with self._pages_lock:
                now = time.monotonic()
                self._pages = {p: t for p, t in self._pages.items() if now - t < IDLE_S}
                if self._pages:
                    continue
                self._watching = False
            self.stop()
            return

    def open(self, page: str) -> None:
        """The microphone was pressed: load the model while they start talking."""
        self._note(page)
        with self._lock:
            self._start()

    def close(self, page: str) -> None:
        """The microphone stopped. The last one out ends the process."""
        with self._pages_lock:
            self._pages.pop(page, None)
            if self._pages:
                return
        self.stop()

    def hear(self, page: str, pcm: bytes) -> str:
        self._note(page)
        with self._lock:
            for again in (True, False):
                self._start()
                proc = self._proc
                # A model that hangs is ended, which ends the wait for its answer.
                timer = threading.Timer(_ANSWER_S, proc.kill)
                timer.start()
                try:
                    proc.stdin.write(struct.pack("<I", len(pcm)) + pcm)
                    proc.stdin.flush()
                    while True:
                        line = proc.stdout.readline()
                        if not line:
                            raise OSError("the speech model ended")
                        answer = json.loads(line)
                        if "ready" not in answer:
                            break
                except (OSError, ValueError):
                    answer = self._last_words(proc)
                    if not answer and again:
                        self._end(proc)
                        continue
                finally:
                    timer.cancel()
                if "text" in answer:
                    return str(answer["text"])
                self._end(proc)
                raise RuntimeError(f"Dictation failed: {answer['error']}." if answer.get("error")
                                   else "Dictation stopped unexpectedly. Try again.")
        return ""

    @staticmethod
    def _last_words(proc) -> dict:
        """Why a helper that ended by itself did so, when it said."""
        try:
            proc.wait(timeout=2)
            for line in proc.stdout:
                said = json.loads(line)
                if said.get("error"):
                    return said
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return {}

    def stop(self) -> None:
        with self._lock:                    # after the piece it is working on
            # Somebody pressed the button again while this waited: it stays.
            with self._pages_lock:
                if self._pages:
                    return
            self._end(self._proc)

    def _end(self, proc) -> None:
        self._proc = None
        if proc is None:
            return
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except Exception:
                pass

    def quit(self) -> None:
        with self._pages_lock:
            self._pages.clear()
        self._end(self._proc)


_speech = SpeechWorker()
atexit.register(_speech.quit)
