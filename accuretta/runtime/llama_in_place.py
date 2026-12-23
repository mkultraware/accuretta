# SPDX-License-Identifier: AGPL-3.0-only
"""Putting an updated llama.cpp build into the folder the user already uses.

Seen 2026-12-22: "Update llama.cpp" left the user's folder as it was and pointed
the app at a new one of its own, so the next change to the user's folder did
nothing and nobody could tell where the update had gone. An update now goes into
the folder the saved path points at. The files of the build that was there move,
as they are, to a folder beside it ("llama.cpp" -> "llama.cpp-b13489"), and
everything that isn't llama.cpp's (scripts, notes, models) stays where it is.

Files are renamed, never overwritten: Windows lets a running program's files be
renamed, so a server that still runs from the folder isn't disturbed, and going
back is the same renames the other way.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from accuretta.runtime.llama_download import IN_PLACE_MARKER


# What belongs to a llama.cpp build. All of it has to leave with the old build: a
# library of the old one beside the new programs gets loaded by them.
_BUILD_FILE = re.compile(
    r"(?:lib)?(?:ggml|llama|mtmd)[\w.-]*\.dll(?:\..+)?"
    r"|llama(?:-[\w-]+)?\.exe|(?:ggml-)?rpc-server\.exe"
    r"|(?:cublas|cublaslt|cudart)64_\d+\.dll|libomp[\w.]*\.dll", re.IGNORECASE)


def _is_build_file(name: str) -> bool:
    return name == IN_PLACE_MARKER or bool(_BUILD_FILE.fullmatch(name))


def update_folder(server: str) -> Path | None:
    """The folder an update of this llama-server goes into, or None when the
    folder isn't clearly a llama.cpp build (a package manager's shortcut in a
    folder full of other programs)."""
    try:
        folder = Path(server).resolve().parent
        names = {p.name.lower() for p in folder.iterdir()}
    except OSError:
        return None
    return folder if any(re.fullmatch(r"(ggml[\w.-]*|llama)\.dll", n) for n in names) else None


def check_writable(folder: Path) -> None:
    probe = folder / f".accuretta-{uuid.uuid4().hex}"
    try:
        probe.mkdir()
        probe.rmdir()
    except OSError as exc:
        raise RuntimeError(f"Accuretta isn't allowed to change files in {folder}") from exc


def _rename(src: Path, dst: Path) -> None:
    """os.replace, waiting out a virus scanner that has just opened a new file."""
    end = time.monotonic() + 10
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.25)


def _marker(folder: Path) -> dict:
    try:
        data = json.loads((folder / IN_PLACE_MARKER).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class InPlaceUpdate:
    """One update of `folder`: prepare() copies the new build next to the old one,
    commit() swaps them, then finish() or undo()."""

    def __init__(self, old_server: str, folder: Path, old_build: int):
        self.folder = folder
        self.old_name = Path(old_server).resolve().name
        self.old_build = old_build
        self.stage = folder / f".accuretta-update-{uuid.uuid4().hex}"
        self.backup: Path | None = None
        self._out: list[str] = []      # old files, now in the backup
        self._in: list[str] = []       # new files, now in the folder
        self._swapped = False          # every build file in the folder is the new build's

    def prepare(self, new_server: str, tag: str, build: int, kind: str) -> None:
        """Bring the tested build into the folder's own drive, so the swap itself is
        only renames."""
        self.server = self.folder / Path(new_server).name
        shutil.move(str(Path(new_server).parent), str(self.stage))
        files = {p.name: [p.stat().st_size, int(p.stat().st_mtime)]
                 for p in self.stage.iterdir() if p.is_file()}
        self._info = {"tag": tag, "build": build, "kind": kind.lower(), "files": files}

    def _make_backup(self) -> Path:
        name = f"{self.folder.name or 'llama.cpp'}-" + (f"b{self.old_build}" if self.old_build else "previous")
        # Beside the folder; inside it when that isn't allowed (or it's a drive).
        places = [self.folder.parent, self.folder] if self.folder.name else [self.folder]
        for place in places:
            for n in range(1, 100):
                path = place / (name if n == 1 else f"{name}-{n}")
                try:
                    path.mkdir()
                    return path
                except FileExistsError:
                    continue
                except OSError:
                    break
        raise RuntimeError(f"couldn't make a folder to keep the current build in, next to {self.folder}")

    def commit(self) -> Path:
        """Old build out, new build in. Returns the path of the new llama-server."""
        self.backup = self._make_backup()
        self._info["previous"] = str(self.backup)
        (self.stage / IN_PLACE_MARKER).write_text(json.dumps(self._info), encoding="utf-8")
        new = sorted(p.name for p in self.stage.iterdir())
        taken = {n.lower() for n in new} | {self.old_name.lower()}
        for p in sorted(self.folder.iterdir()):
            if p in (self.stage, self.backup) or not (
                    p.name.lower() in taken or (p.is_file() and _is_build_file(p.name))):
                continue
            _rename(p, self.backup / p.name)
            self._out.append(p.name)
        for name in new:
            _rename(self.stage / name, self.folder / name)
            self._in.append(name)
        self._swapped = True
        return self.server

    def undo(self) -> None:
        """The old build back in its place, and the new one gone."""
        if self._swapped:
            # Also what starting it left there (llama_fix's "didn't start" note).
            self._in += [p.name for p in self.folder.iterdir()
                         if p.is_file() and _is_build_file(p.name) and p.name not in self._in]
            self._swapped = False
        while self._in:
            if (self.folder / self._in[-1]).exists():
                _rename(self.folder / self._in[-1], self.stage / self._in[-1])
            self._in.pop()
        while self._out:
            _rename(self.backup / self._out[-1], self.folder / self._out[-1])
            self._out.pop()
        if self.backup is not None:
            try:
                self.backup.rmdir()
            except OSError:
                pass
        self.discard()

    def discard(self) -> None:
        shutil.rmtree(self.stage, ignore_errors=True)

    def finish(self) -> None:
        """Keep the build just replaced; remove the one before it if the app had
        downloaded it. A build the user brought is never removed."""
        self.discard()
        older = str(_marker(self.backup).get("previous") or "")
        if older and Path(older) != self.backup:
            _remove_downloaded(Path(older))


def _remove_downloaded(folder: Path) -> None:
    """Delete a build an earlier update put there, only if it still is exactly
    that build (someone may have changed files in it since)."""
    files = _marker(folder).get("files")
    if not isinstance(files, dict) or not files:
        return
    from accuretta.runtime import llama_fix
    try:
        for name, (size, mtime) in files.items():
            if name.startswith(llama_fix.DLL):      # our own save fix swaps these
                continue
            st = (folder / name).stat()
            if st.st_size != size or int(st.st_mtime) != mtime:
                return
        st = (folder / llama_fix.DLL).stat()
        swap = llama_fix._read_json(folder / llama_fix.STAGED_INFO)
        if ([st.st_size, int(st.st_mtime)] != files.get(llama_fix.DLL)
                and llama_fix._sha256(folder / llama_fix.DLL) != swap.get("fixed_sha256")):
            return
        ours = set(files) | {IN_PLACE_MARKER, llama_fix.OFFICIAL, llama_fix.STAGED,
                             llama_fix.STAGED_INFO, llama_fix.FAILED}
        for name in ours:
            (folder / name).unlink(missing_ok=True)
        folder.rmdir()                               # only when nothing else is in it
    except (OSError, TypeError, ValueError):
        return
