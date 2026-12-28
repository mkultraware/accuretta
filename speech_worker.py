# SPDX-License-Identifier: AGPL-3.0-only
"""Turns speech into text, in a process of its own.

accuretta/runtime/speech.py starts this when somebody presses the microphone and
ends it when they stop, so the model's memory goes back to Windows every time.
It runs on the processor only: the graphics card stays with the chat model.

    python -u speech_worker.py <program folder> <model file> <threads>

In:  4 bytes (how many bytes follow, little-endian), then the sound: 16,000
     samples a second, one channel, 16-bit. The end of the input ends it.
Out: one JSON line when the model is ready, then one for every piece of sound.
Only the standard library, so the installer's own Python runs it as it is.
"""
from __future__ import annotations

import array
import ctypes as C
import json
import os
import struct
import sys
import time

RATE = 16000
# The model takes 81.9 seconds at once; the page sends pieces of at most 15.
MAX_BYTES = 80 * RATE * 2
CPU_ONLY = 1
# Half a second of silence behind every piece: without it the model often makes up
# an ending for a sentence that was cut off (21 made-up words in 18 tries, 10 with it).
TAIL = RATE // 2


class _Load(C.Structure):
    _fields_ = [("size", C.c_uint64), ("backend", C.c_int), ("device", C.c_void_p),
                ("no_mmap", C.c_bool), ("meta_only", C.c_bool)]


class _Session(C.Structure):
    _fields_ = [("size", C.c_uint64), ("threads", C.c_int), ("kv_type", C.c_int), ("n_ctx", C.c_int32)]


_LOG = C.CFUNCTYPE(None, C.c_int, C.c_char_p, C.c_void_p)
_quiet = _LOG(lambda *_: None)      # kept here: the library calls it for as long as it runs


def open_model(folder: str, model: str, threads: int):
    """Load the program and the model. Returns a function that turns one piece of sound into text."""
    folder = os.path.abspath(folder)
    os.add_dll_directory(folder)
    lib = C.CDLL(os.path.join(folder, "transcribe.dll"))
    lib.transcribe_log_set(_quiet, None)
    lib.transcribe_abi_struct_size.restype = C.c_size_t
    for which, struct_type in ((0, _Load), (1, _Session)):
        if lib.transcribe_abi_struct_size(which) != C.sizeof(struct_type):
            raise RuntimeError("unsupported version of transcribe.dll")
    if lib.transcribe_init_backends(folder.encode("utf-8")):
        raise RuntimeError("unsupported processor")
    load, session = _Load(), _Session()
    lib.transcribe_model_load_params_init(C.byref(load))
    lib.transcribe_session_params_init(C.byref(session))
    load.backend, session.threads = CPU_ONLY, threads
    handle = C.c_void_p()
    code = lib.transcribe_open(os.path.abspath(model).encode("utf-8"), C.byref(load), C.byref(session), C.byref(handle))
    if code:
        raise RuntimeError(f"couldn't load the speech model (status {code})")
    lib.transcribe_run.argtypes = [C.c_void_p, C.c_void_p, C.c_int, C.c_void_p]
    lib.transcribe_full_text.argtypes = [C.c_void_p]
    lib.transcribe_full_text.restype = C.c_char_p

    def hear(pcm: bytes) -> str:
        whole = array.array("h")
        whole.frombytes(pcm[:len(pcm) // 2 * 2])
        if not whole:
            return ""
        sound = (C.c_float * (len(whole) + TAIL))(*(v / 32768 for v in whole))
        status = lib.transcribe_run(handle, sound, len(sound), None)
        if status:
            raise RuntimeError(f"speech recognition error (status {status})")
        return (lib.transcribe_full_text(handle) or b"").decode("utf-8", "replace").strip()

    return hear


def _exactly(source, count: int) -> bytes:
    out = b""
    while len(out) < count:
        more = source.read(count - len(out))
        if not more:
            return b""
        out += more
    return out


def serve(hear, source, say) -> None:
    """Answer pieces of sound until the input ends."""
    while True:
        head = _exactly(source, 4)
        if not head:
            return
        count = struct.unpack("<I", head)[0]
        if count > MAX_BYTES:
            return say({"error": "audio is too long"})
        pcm = _exactly(source, count)
        if count and not pcm:
            return
        started = time.perf_counter()
        try:
            say({"text": hear(pcm), "seconds": round(time.perf_counter() - started, 3)})
        except Exception as exc:
            say({"error": str(exc)})


def main(args: list[str]) -> int:
    # What the library prints itself must not land between the answers.
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)

    def say(value: dict) -> None:
        answers.write(json.dumps(value) + "\n")
        answers.flush()

    try:
        hear = open_model(args[0], args[1], int(args[2]))
    except Exception as exc:
        say({"error": str(exc)})
        return 1
    say({"ready": True})
    serve(hear, sys.stdin.buffer, say)
    # Straight out: Windows frees the memory at once, without the library tidying up first.
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
