# SPDX-License-Identifier: AGPL-3.0-only
"""Spot Accuretta's private data folder in a command or in code (settings, tokens, chats).

Moved out of bridge.py unchanged; bridge.py re-exports every name here.
"""
from __future__ import annotations

import os
import re
from accuretta.core.paths import DATA
from accuretta.core.paths import USER_DIR
from accuretta.security.scratch_data_dir import without_test_data_dir
from pathlib import Path


_DATA_READABLE_SUBDIRS = ("reports", "recon_evidence")


def _installer_home() -> Path | None:
    """Where the Windows installer keeps a user's Accuretta files."""
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "Accuretta" if os.name == "nt" and base else None


def _other_accuretta_homes() -> list[Path]:
    """Another Accuretta's user folder on this PC. A git checkout and an installed
    copy can both be here, and each must guard the other's settings, chats and
    passwords as well as its own (an agent in one read the other's mailbox password)."""
    home = _installer_home()
    if home is None or os.path.normcase(str(home)) == os.path.normcase(str(USER_DIR)):
        return []
    return [home]


def _private_data_dirs() -> list[Path]:
    """This copy's data folder first, then the other copy's."""
    return [DATA, *(home / "data" for home in _other_accuretta_homes())]


def _soft_data_text_hit(text: str) -> bool:
    """A data folder's path, or the data folder's environment variable, appears
    in the text: in a quoted argument, inline code, an escaped Python string.
    Pointing a test copy at its own empty folder doesn't count."""
    private = _private_data_dirs()
    if "accuretta_data_dir" in without_test_data_dir(text or "", private).lower():
        return True
    return any(_data_dir_text_hit(text, str(data)) for data in private)


def _data_dir_text_hit(text: str, data: str) -> bool:
    if os.name == "nt":
        hay = re.sub(r"\\+", r"\\", (text or "").replace("/", "\\")).lower()
        needle, sep = data.lower(), "\\"
    else:
        hay = re.sub(r"/+", "/", text or "")
        needle, sep = data, "/"
    start = 0
    while (i := hay.find(needle, start)) >= 0:
        start = i + 1
        rest = hay[i + len(needle):]
        if rest and (rest[0].isalnum() or rest[0] in "_-"):
            continue                        # data2, data_old: another folder
        tail = re.match(r"[^\s\"'`;|&<>,()]*", rest).group(0)
        readable = any(
            re.match(re.escape(sep + sub) + r"(?![\w-])", tail, re.IGNORECASE)
            for sub in _DATA_READABLE_SUBDIRS)
        if readable and ".." not in tail:
            continue
        return True
    return False
