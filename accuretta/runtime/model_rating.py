# SPDX-License-Identifier: AGPL-3.0-only
"""How capable a model is, for the ranking on the Usage page.

Tool success and speed come from this computer's own use; how clever a model is can't
be measured that way. So the models people run here have a rating of Accuretta's own,
0 to 100 in steps of 5, set by hand from their makers' published results and our own
tests. It is a judgement, not a benchmark score. A fine-tune gets the rating of the
model it was made from (its file names it). Any other model gets a careful estimate
from its size, marked as an estimate.
"""
from __future__ import annotations

import math
import os
import re

from accuretta.runtime.gguf import read_gguf_metadata


# Reviewed 2026-12-27. 100 is about the best open model of any size. First match wins;
# names are compared in lower case with every separator as one space.
_RATINGS = (
    (r"nemochonk nano|mistral 5( 0)? nano", 85),
    (r"muse glimmer 1 5", 85),
    (r"agnes 3 1 flash", 75),
    (r"qwen4 35b", 70),
    (r"qwen3 8 27b", 65),
    (r"inkling 2 mini", 65),
    (r"cascade 3", 65),
    (r"ornith 1 5 9b", 40),
    (r"nanbeige4 3 3b", 30),
)

# One- and two-bit files lose much more than three bits and up.
_LOW_BIT_RE = re.compile(r"(?<![a-z0-9])i?q[12] ")
_LOW_BIT_LOSS = 10
_SIZE_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)[Bb](?![A-Za-z0-9])")

_META_CACHE: dict = {}


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()


def _names_in_file(path: str) -> list[str]:
    """What the model file calls itself, then the models it was made from."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return []
    key = (path, st.st_size, st.st_mtime)
    if key not in _META_CACHE:
        if len(_META_CACHE) > 128:
            _META_CACHE.clear()
        keys = read_gguf_metadata(path, max_bytes=1024 * 1024, retry_bytes=0).get("keys") or {}
        bases = sorted(k for k in keys if re.fullmatch(r"general\.base_model\.\d+\.name", k))
        _META_CACHE[key] = [str(keys[k]) for k in ("general.basename", "general.name", *bases) if keys.get(k)]
    return _META_CACHE[key]


def _billions(names: list[str]) -> float:
    """Total size from the first name that says it ("35B-A3B" is 35), or 0."""
    for name in names:
        sizes = [float(m) for m in _SIZE_RE.findall(name)]
        if sizes:
            return max(sizes)
    return 0.0


def model_rating(name: str, path: str = "") -> dict:
    """{"score": 0-100, "estimated": bool} for one model file."""
    names = [str(name or ""), *(_names_in_file(path) if path else [])]
    plain = [_plain(n) for n in names]
    score = next((value for n in plain for pattern, value in _RATINGS if re.search(pattern, n)), None)
    estimated = score is None
    if score is None:
        size = _billions(names)
        # 3B is 25, 9B 40, 27B 50, 120B and up 70: below a rated model of that size.
        score = 5 * round((25 + 8 * math.log2(size / 3)) / 5) if size else 40
        score = min(70, max(15, score))
    if _LOW_BIT_RE.search(plain[0] + " "):
        score = max(10, score - _LOW_BIT_LOSS)
    return {"score": score, "estimated": estimated}
