# SPDX-License-Identifier: AGPL-3.0-only
"""The first-run setup's work: llama.cpp and the model download side by side, then the
tune and the load. It runs here, not in the page, so closing or reloading the window
doesn't lose it; the page only shows setup_progress().
"""
from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path

from accuretta.core.settings import _offline_active
from accuretta.core.settings import get_settings
from accuretta.core.paths import USER_DIR
from accuretta.core.safe_fs import safe_exists
from accuretta.runtime import llama_download
from accuretta.runtime import model_catalog
from accuretta.runtime.auto_tune import _tune_budget_gb
from accuretta.runtime.auto_tune import auto_tune
from accuretta.runtime.llama_process import _llama
from accuretta.runtime.llama_update import _latest
from accuretta.runtime.model_config import _save_model_config
from accuretta.runtime.model_display import model_display_info
from accuretta.runtime.model_inspect import inspect_model
from accuretta.runtime.model_sampling import _auto_tune_for_load
from accuretta.runtime.sandbox_setup import start_sandbox_setup
from accuretta.runtime.settings_update import update_settings
from accuretta.runtime.setup_scan import ENGINE_ROOM
from accuretta.runtime.setup_scan import setup_engine
from accuretta.runtime.setup_scan import setup_hardware
from accuretta.runtime.setup_state import mark_setup
from accuretta.server.model_load import load_model


RUN_LOCK = threading.Lock()

# status: idle, running, stopping, stopped, failed, ready. stage (while running):
# download, tune, load. part (when failed): engine, model, load.
RUN: dict = {"status": "idle"}

STOP = threading.Event()


class _Stopped(Exception):
    pass


class _Failed(Exception):
    def __init__(self, part: str, error: str, reason: str = ""):
        super().__init__(error)
        self.part, self.error, self.reason = part, error, reason


def _set(**fields) -> None:
    with RUN_LOCK:
        RUN.update(fields)


def _model_job() -> dict:
    with model_catalog.DOWNLOAD_LOCK:
        return dict(model_catalog.DOWNLOAD_STATE)


def _engine_job() -> dict:
    with llama_download.DOWNLOAD_LOCK:
        return dict(llama_download.DOWNLOAD_STATE)


def setup_progress() -> dict:
    """Where the setup is: its status and stage, what was picked, and how far each
    download has come. Cheap, for a poll."""
    with RUN_LOCK:
        run = dict(RUN)
    if run["status"] == "idle":
        return run
    if run.get("engine_needed"):
        job = _engine_job()
        run["engine"] = {"status": job.get("status"), "written": job.get("bytes_written") or 0,
                         "total": job.get("bytes_total") or 0}
    entry_id = run.get("entry_id")
    if entry_id:
        job = _model_job()
        if job.get("entry_id") == entry_id:
            # A resumed download first checks what is already here, counting up
            # from the start: never show less than that.
            run["model"] = {"status": job.get("status"),
                            "written": max(int(job.get("bytes_written") or 0),
                                           int(run.get("had") or 0) if job.get("status") != "done" else 0),
                            "total": job.get("bytes_total") or 0}
    return run


def _room_problem(need: int, engine_kind: str) -> str:
    """Why the downloads don't fit on the disk, or ""."""
    target = model_catalog._models_dir()
    free, own_free = model_catalog._free_bytes(target), model_catalog._free_bytes(USER_DIR)
    room = ENGINE_ROOM.get(engine_kind, 0) if engine_kind else 0
    if Path(target).drive.lower() == USER_DIR.drive.lower():
        need, room = need + room if need else 0, 0 if need else room
    if need and free is not None and free - need < model_catalog.DISK_MARGIN_BYTES:
        return (f"Not enough room on the drive: {need / 1e9:.1f} GB more is needed and "
                f"{free / 1e9:.1f} GB is free.")
    if room and own_free is not None and own_free < room:
        return f"Not enough room for llama.cpp: {room / 1e9:.1f} GB is needed and {own_free / 1e9:.1f} GB is free."
    return ""


def start_setup(body: dict) -> tuple[int, dict]:
    """Begin (or carry on after a failure or a stop). body: {model: a catalogue id or
    the path of a model on this PC, folder: the models folder to remember,
    sandbox: true to set that up too}. Returns (HTTP status, body)."""
    pick = str(body.get("model") or "").strip()
    entry = model_catalog.find_entry(pick)
    if not entry and not (pick.lower().endswith(".gguf") and safe_exists(pick)):
        return 400, {"ok": False, "error": "That model isn't here any more. Pick another one."}
    folder = str(body.get("folder") or "").strip()
    if folder and not str(get_settings().get("models_dir") or "").strip() and Path(folder).is_dir():
        # The folder the found models are in: the model menu lists what's in it.
        update_settings({"models_dir": folder})
    hw = setup_hardware()
    engine = setup_engine(hw["kind"])
    to_download = bool(entry) and not model_catalog._installed(entry)
    if not engine["found"]:
        if _offline_active:
            return 409, {"ok": False, "error": "Offline mode is on, so llama.cpp can't be downloaded."}
        if os.name != "nt":
            return 409, {"ok": False, "error": "Install llama.cpp first, then open the setup again."}
    if to_download and _offline_active:
        return 409, {"ok": False, "error": "Offline mode is on, so the model can't be downloaded."}
    had = model_catalog._have_bytes(entry) if entry else 0
    size = model_catalog.entry_size(entry) if entry else model_catalog_size(pick)
    problem = _room_problem(size - had if to_download else 0, "" if engine["found"] else hw["kind"])
    if problem:
        return 409, {"ok": False, "error": problem}
    name = entry["name"] if entry else model_display_info(Path(pick).name).get("display_name") or Path(pick).stem
    path = str(model_catalog._dest(entry, entry["files"][0])) if entry else pick
    plan = {"entry": entry if to_download else None, "path": path, "kind": hw["kind"],
            "engine": engine, "sandbox": bool(body.get("sandbox"))}
    with RUN_LOCK:
        if RUN["status"] in {"running", "stopping"}:
            return 409, {"ok": False, "error": "The setup is already running."}
        STOP.clear()
        RUN.clear()
        RUN.update({"status": "running", "stage": "download", "model_id": pick, "name": name, "size": size,
                    "entry_id": entry["id"] if to_download else "", "had": had if to_download else 0,
                    "engine_needed": not engine["found"], "engine_bytes": engine.get("bytes") or 0,
                    "engine_folder": engine.get("folder") or "", "engine_build": engine.get("build") or 0,
                    "engine_ours": bool(engine.get("ours")),
                    "kind": hw["kind"], "card": hw["card"], "sandbox": plan["sandbox"],
                    "started_at": int(time.time())})
    mark_setup("started")
    threading.Thread(target=_run, args=(plan,), daemon=True, name="setup").start()
    return 200, {"ok": True}


def model_catalog_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _run(plan: dict) -> None:
    try:
        if plan["sandbox"]:
            start_sandbox_setup()          # its own thread; the setup doesn't wait for it
        _download(plan)
        _set(stage="tune")
        if not (_llama.is_running() and _same(_llama.loaded_model(), plan["path"])):
            _tune(plan["path"])
            if STOP.is_set():
                raise _Stopped()
            _set(stage="load")
            code, result = load_model(plan["path"])
            if STOP.is_set():
                raise _Stopped()
            if code != 200 or not result.get("ok") or not result.get("ready"):
                raise _Failed("load", str(result.get("error") or "The model did not become ready."))
        mark_setup("done")
        _set(status="ready", stage="")
    except _Stopped:
        _set(status="stopped", stage="")
    except _Failed as exc:
        _set(status="failed", stage="", part=exc.part, error=exc.error[:400], reason=exc.reason)
    except Exception as exc:
        traceback.print_exc()
        _set(status="failed", stage="", part="load", error=str(exc)[:400], reason="")


def _same(a: str, b: str) -> bool:
    return bool(a) and bool(b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _download(plan: dict) -> None:
    """Both downloads at once, until both are done, one fails or it's stopped. When
    one fails the other carries on by itself, and a new try picks it up."""
    engine, entry = plan["engine"], plan["entry"]
    if engine["found"]:
        if not _same(str(get_settings().get("llama_bin") or ""), engine["path"]):
            update_settings({"llama_bin": engine["path"]})
    else:
        latest = _latest(plan["kind"])
        release = (latest["tag"], latest["assets"]) if latest.get("tag") and latest.get("assets") else None
        _wind_down(lambda: llama_download.download_running() and llama_download.CANCEL.is_set())
        llama_download.start_llama_download(plan["kind"], release)   # or carry on with the one running
    if entry:
        _start_model(entry)
    while True:
        if STOP.is_set():
            raise _Stopped()
        e = _engine_job() if not engine["found"] else {"status": "done"}
        m = _model_job() if entry else {"status": "done"}
        if e["status"] == "failed":
            raise _Failed("engine", str(e.get("error_msg") or ""), str(e.get("reason") or ""))
        if m["status"] == "failed":
            raise _Failed("model", str(m.get("error") or ""), str(m.get("reason") or ""))
        if "cancelled" in (e["status"], m["status"]):
            raise _Stopped()               # stopped somewhere else (Settings > Get a model)
        if e["status"] == m["status"] == "done":
            return
        time.sleep(0.25)


def _wind_down(busy) -> None:
    """Wait for a download that was just told to stop; one stuck on a dead
    connection takes until its timeout."""
    deadline = time.monotonic() + 70
    while busy() and time.monotonic() < deadline:
        if STOP.is_set():
            raise _Stopped()
        time.sleep(0.2)


def _start_model(entry: dict) -> None:
    def running() -> bool:
        return _model_job().get("status") in model_catalog._RUNNING

    _wind_down(lambda: running() and (model_catalog.CANCEL.is_set()
                                      or _model_job().get("entry_id") != entry["id"]))
    if running() or model_catalog._installed(entry):
        return                             # started from Settings, or finished since: carry on with it
    code, result = model_catalog.start_catalog_download(entry["id"])
    if code != 200 and not model_catalog._installed(entry):
        raise _Failed("model", str(result.get("error") or ""))


def _tune(path: str) -> None:
    """Settle the model's settings now, so the page can tell tuning from loading; the
    load then finds them saved. A PC whose graphics memory can't be read (no
    nvidia-smi) gets the tuner's own safe defaults, as the setup always did."""
    if _auto_tune_for_load(path) or not get_settings().get("auto_tune_on_load", True):
        return
    try:
        suggested = auto_tune(path, _tune_budget_gb(), profile=inspect_model(path))
        if suggested.get("num_ctx"):
            _save_model_config(path, suggested)
    except Exception:
        traceback.print_exc()


def stop_setup() -> dict:
    """Stop whatever runs. The model's partial download stays for the next try. Also
    clears a failure (Pick another model)."""
    with RUN_LOCK:
        running = RUN["status"] == "running"
        if running:
            RUN["status"] = "stopping"
        elif RUN["status"] != "stopping":
            RUN.clear()
            RUN["status"] = "idle"
        loading = running and RUN.get("stage") in {"tune", "load"}
    STOP.set()
    llama_download.cancel_llama_download()
    if _model_job().get("status") in model_catalog._RUNNING:
        model_catalog.cancel_catalog_download()
    if loading:
        threading.Thread(target=_stop_load, daemon=True, name="setup-stop").start()
    return {"ok": True}


def _stop_load() -> None:
    """End a load that is under way: load_model returns once its server is gone. The
    server may not have started yet, so keep at it until the setup says stopped."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        with RUN_LOCK:
            if RUN.get("status") != "stopping":
                return
        _llama.stop_permanent()
        time.sleep(0.4)
