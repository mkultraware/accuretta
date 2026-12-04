# SPDX-License-Identifier: AGPL-3.0-only
"""Models stored as several GGUF files (llama.cpp's "-00001-of-00003.gguf" splits)
and the tensors in them: which files make up one model, what they weigh together,
and how big its per-layer embedding table is.

llama.cpp loads the first file and finds the rest by name, so the first file
is the model and the others are only parts of it. Qwen4 ships every quant as
two files, the second holding only its 11.5 GB n-gram table
(per_layer_token_embd), which llama.cpp keeps off the GPU.
"""
from __future__ import annotations

import os
import re
import struct
from pathlib import Path


_SPLIT_RE = re.compile(r"^(?P<stem>.+)-(?P<i>\d{5})-of-(?P<n>\d{5})\.gguf$", re.IGNORECASE)


def gguf_split_index(name: str) -> tuple[int, int]:
    """(part number, part count) from a file name; (1, 1) for a single file."""
    m = _SPLIT_RE.match(os.path.basename(str(name or "")))
    if not m:
        return 1, 1
    i, n = int(m.group("i")), int(m.group("n"))
    if n < 1 or not 1 <= i <= n:
        return 1, 1
    return i, n


def is_secondary_split(name: str) -> bool:
    """A part after the first of a split model: not loadable on its own."""
    return gguf_split_index(name)[0] > 1


def gguf_split_parts(path: str) -> dict:
    """The files of the model whose first file is `path`:
    {"parts": [every part's path, in order], "present": [the ones on disk],
    "missing": [the ones not on disk], "count": n}. A single file is a set of one."""
    p = Path(str(path or ""))
    m = _SPLIT_RE.match(p.name)
    if not m:
        return {"parts": [str(p)], "present": [str(p)] if p.is_file() else [],
                "missing": [] if p.is_file() else [str(p)], "count": 1}
    n = int(m.group("n"))
    width = len(m.group("n"))
    parts = [str(p.with_name(f"{m.group('stem')}-{k:0{width}d}-of-{m.group('n')}.gguf"))
             for k in range(1, n + 1)]
    present = [x for x in parts if os.path.isfile(x)]
    return {"parts": parts, "present": present,
            "missing": [x for x in parts if x not in present], "count": n}


def gguf_split_size(path: str) -> int:
    """Bytes on disk of every present part of the model starting at `path`."""
    total = 0
    for part in gguf_split_parts(path)["present"]:
        try:
            total += os.path.getsize(part)
        except OSError:
            pass
    return total


# ---- tensor sizes -------------------------------------------------------------
_TENSOR_CACHE: dict[tuple, dict] = {}

_SCALAR_SIZE = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


def read_gguf_tensor_sizes(path: str, max_header: int = 256 * 1024 * 1024) -> dict[str, int]:
    """{tensor name: bytes} for one GGUF file, from its header alone. Sizes come
    from the data offsets (the next tensor's offset, or the end of the file),
    so a quant type this code has never seen is measured just as well. {} when
    the header can't be read. Cached per file version."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _TENSOR_CACHE:
        return dict(_TENSOR_CACHE[key])
    sizes: dict[str, int] = {}
    try:
        with open(path, "rb") as f:
            buf = bytearray()
            want = 8 * 1024 * 1024

            def need(end: int) -> None:
                nonlocal want
                while len(buf) < end:
                    if len(buf) >= max_header:
                        raise ValueError("header too large")
                    chunk = f.read(max(want, end - len(buf)))
                    if not chunk:
                        raise ValueError("truncated header")
                    buf.extend(chunk)
                    want = min(want * 2, 64 * 1024 * 1024)

            pos = 0

            def take(n: int) -> int:
                nonlocal pos
                need(pos + n)
                start = pos
                pos += n
                return start

            def u32() -> int:
                return struct.unpack_from("<I", buf, take(4))[0]

            def u64() -> int:
                return struct.unpack_from("<Q", buf, take(8))[0]

            def string() -> str:
                n = u64()
                s = take(n)
                return bytes(buf[s:s + n]).decode("utf-8", errors="replace")

            def skip_value(vtype: int) -> object:
                if vtype in _SCALAR_SIZE:
                    s = take(_SCALAR_SIZE[vtype])
                    if vtype in (4, 5):
                        return struct.unpack_from("<I" if vtype == 4 else "<i", buf, s)[0]
                    return None
                if vtype == 8:
                    string()
                    return None
                if vtype == 9:
                    etype, count = u32(), u64()
                    if etype in _SCALAR_SIZE:
                        take(_SCALAR_SIZE[etype] * count)
                    elif etype == 8:
                        for _ in range(count):
                            take(u64())
                    else:
                        raise ValueError("nested array")
                    return None
                raise ValueError("unknown value type")

            need(24)
            if bytes(buf[:4]) != b"GGUF":
                return {}
            pos = 4
            if u32() < 2:
                return {}
            n_tensors, n_kv = u64(), u64()
            alignment = 32
            for _ in range(n_kv):
                k = string()
                v = skip_value(u32())
                if k == "general.alignment" and isinstance(v, int) and v > 0:
                    alignment = v
            infos = []
            for _ in range(n_tensors):
                name = string()
                n_dims = u32()
                take(8 * n_dims)
                u32()                       # ggml type: not needed, sizes come from offsets
                infos.append((u64(), name))
            data_start = (pos + alignment - 1) // alignment * alignment
            infos.sort()
            for i, (off, name) in enumerate(infos):
                end = infos[i + 1][0] if i + 1 < len(infos) else st.st_size - data_start
                sizes[name] = max(int(end - off), 0)
    except Exception:
        sizes = {}
    _TENSOR_CACHE[key] = dict(sizes)
    return sizes


# Per-layer token embedding tables (llama.cpp's per_layer_token_embd: Gemma 3n /
# Gemma 4's per-layer inputs, Qwen4's n-gram "engram"). llama.cpp keeps them in
# system memory as input-layer tensors, never on the GPU, and reads the big ones
# (over 4 GiB) from disk on demand when it can map the file.
_PLE_PREFIX = "per_layer_token_embd."


def model_storage_layout(path: str, keys: dict | None = None) -> dict:
    """How a model's bytes split between GPU-eligible weights and its per-layer
    embedding table, across every part of a split model:
    {"file_bytes", "ple_bytes", "ple_file", "parts", "missing"}. The tensor
    table is read only for files that can hold such a table: a later part of a
    split model, or a file whose metadata declares per-layer inputs."""
    split = gguf_split_parts(path)
    keys = keys or {}
    declares_ple = any(k.endswith((".embedding_length_per_layer_input", ".ple.layers")) for k in keys)
    out = {"file_bytes": 0, "ple_bytes": 0, "ple_file": "",
           "parts": split["parts"], "missing": split["missing"]}
    for part in split["present"]:
        try:
            out["file_bytes"] += os.path.getsize(part)
        except OSError:
            continue
        if part == split["parts"][0] and not declares_ple:
            continue
        ple = sum(b for n, b in read_gguf_tensor_sizes(part).items() if n.startswith(_PLE_PREFIX))
        if ple:
            out["ple_bytes"] += ple
            out["ple_file"] = out["ple_file"] or part
    return out


def ple_rows_per_token(profile: dict) -> int:
    """Rows of a hashed n-gram table (Qwen4's "engram": ple.head_vocab_sizes)
    each token reads: one per hash head, per layer that takes the input. These
    are the tables llama.cpp can leave on disk and read row by row (its lazy
    read); 0 for any other model, including Gemma's per-layer tables, which
    llama.cpp always keeps in RAM."""
    keys = profile.get("keys") or {}
    arch = profile.get("architecture") or ""

    def _len(v) -> int:
        if isinstance(v, list):
            return len(v)
        if isinstance(v, dict):
            return int(v.get("__array_len__") or 0)
        return 0

    heads = _len(keys.get(f"{arch}.ple.head_vocab_sizes"))
    if not heads:
        return 0
    return heads * max(_len(keys.get(f"{arch}.ple.layers")), 1)
