#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Build Accuretta's patched llama.dll for the newest llama.cpp release.

Run by .github/workflows/llama-fix.yml on GitHub's Windows machines.

Applies each Accuretta patch in PATCHES that upstream llama.cpp has not merged
yet:
  - pinned-state-save: copies saved chat slots through a pinned host buffer
    (ggml-org/llama.cpp#34590) to avoid driver faults on Windows.
  - qwen4exp-shared-layers: detects byte-identical repeated layers at load time
    and shares one physical weight copy per group while keeping per-layer state.

Each patch drops off individually once its upstream PR lands in a llama.cpp
release tag. Every Windows zip of a llama.cpp release takes llama.dll from the
windows-cpu build, so one file fits CUDA, Vulkan and CPU packages alike. The
app swaps it in (accuretta/runtime/llama_fix.py).

    plan                            writes action=skip|build|mark_fixed, tag, build, patches, newly_fixed
    official <tag>                  downloads official CPU, CUDA 12, and optional Vulkan zips
    apply <src dir> [patches csv]   applies the selected patch files to llama.cpp source
    llvm <src dir>                  writes the LLVM version llama.cpp's release job installs
    verify <tag>                    checks our llama.dll against every official binary that loads it
    publish <tag> [patches] [fixed] uploads the zip and updated status.json
    mark-fixed <tag>                records that llama.cpp has every patch from this build on

Needs GH_TOKEN (the job's own token) and GITHUB_REPOSITORY. Standard library only,
plus the gh CLI for uploads and dumpbin (from vcvarsall) for verify.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

UPSTREAM = "ggml-org/llama.cpp"
UPSTREAM_PR = 34590
RELEASE_TAG = "llama-fix"
KEEP_BUILDS = 12
HERE = Path(__file__).resolve().parent
PATCH = HERE / "pinned-state-save.patch"
PATCHES = (
    {
        "id": "pinned-state-save",
        "file": "pinned-state-save.patch",
        "upstream_pr": 34590,
        "summary": "pinned chat-state save (ggml-org/llama.cpp#34590)",
    },
    {
        "id": "qwen4exp-shared-layers",
        "file": "qwen4exp-shared-layers.patch",
        "upstream_pr": 0,
        "summary": "automatic shared-layer deduplication for qwen4exp models",
    },
)
PATCHES_BY_ID = {p["id"]: p for p in PATCHES}
WORK = Path.cwd()
OFFICIAL_DIR = WORK / "official"
OUR_DLL = WORK / "build" / "bin" / "Release" / "llama.dll"


def _repo() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        sys.exit("GITHUB_REPOSITORY is not set")
    return repo


def _api(path: str, *, ok404: bool = False):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "accuretta-llama-fix",
               "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request("https://api.github.com/" + path.lstrip("/"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if ok404 and exc.code == 404:
            return None
        raise


def _download(url: str, dest: Path, digest: str = "") -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": "accuretta-llama-fix"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as r, dest.open("wb") as out:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            h.update(chunk)
    if digest.startswith("sha256:") and h.hexdigest() != digest[7:]:
        sys.exit(f"{dest.name} doesn't match its published checksum")
    return dest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _patches_sha256(patch_list: list[dict]) -> str:
    """Combined SHA256 over the active patch IDs and patch file contents."""
    h = hashlib.sha256()
    for p in patch_list:
        h.update(f"{p['id']}:{_sha256(HERE / p['file'])}\n".encode("utf-8"))
    return h.hexdigest()


def _parse_patch_ids(csv: str) -> list[dict]:
    ids = [part.strip() for part in (csv or "").split(",") if part.strip()]
    if not ids:
        return list(PATCHES)
    missing = [pid for pid in ids if pid not in PATCHES_BY_ID]
    if missing:
        sys.exit(f"unknown patch id(s): {', '.join(missing)}")
    return [PATCHES_BY_ID[pid] for pid in ids]


def _parse_newly_fixed(csv: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in (csv or "").split(","):
        item = item.strip()
        if "=" not in item:
            continue
        pid, raw_build = item.split("=", 1)
        pid = pid.strip()
        if pid in PATCHES_BY_ID and raw_build.strip().isdigit():
            out[pid] = int(raw_build.strip())
    return out


def _output(**values) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    lines = [f"{k}={v}" for k, v in values.items()]
    print("\n".join(lines))
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def _release():
    return _api(f"repos/{_repo()}/releases/tags/{RELEASE_TAG}", ok404=True)


def _load_status() -> dict:
    status = {
        "version": 1,
        "upstream_pr": f"https://github.com/{UPSTREAM}/pull/{UPSTREAM_PR}",
        "fixed_upstream_from": 0,
        "fixed_upstream_from_by_patch": {},
        "builds": {},
    }
    rel = _release()
    for asset in (rel or {}).get("assets") or []:
        if asset.get("name") == "status.json":
            path = _download(asset["browser_download_url"], WORK / "status-old.json")
            status.update(json.loads(path.read_text(encoding="utf-8")))
    return status


def _official_assets(tag: str) -> dict:
    rel = _api(f"repos/{UPSTREAM}/releases/tags/{tag}")
    by_name = {a["name"]: a for a in rel.get("assets") or []}
    cpu = by_name.get(f"llama-{tag}-bin-win-cpu-x64.zip")
    cuda = sorted(n for n in by_name if re.fullmatch(rf"llama-{re.escape(tag)}-bin-win-cuda-12\.\d+-x64\.zip", n))
    vulkan = by_name.get(f"llama-{tag}-bin-win-vulkan-x64.zip")
    return {
        "cpu": cpu,
        "cuda": by_name[cuda[-1]] if cuda else None,
        "vulkan": vulkan,
    }


def _active_patches(tag: str, build: int, status: dict) -> tuple[list[dict], dict[str, int]]:
    """Return (patches still needed for `tag`, patches newly detected as merged in `tag`)."""
    fixed_by_patch = {
        str(k): int(v)
        for k, v in (status.get("fixed_upstream_from_by_patch") or {}).items()
        if isinstance(v, (int, float, str)) and str(v).isdigit() and int(v) > 0
    }
    # Legacy status.json files only tracked pinned-state-save via fixed_upstream_from.
    legacy_fixed = int(status.get("fixed_upstream_from") or 0)
    if legacy_fixed and not fixed_by_patch and len(PATCHES) == 1:
        fixed_by_patch[PATCHES[0]["id"]] = legacy_fixed
    elif legacy_fixed and "pinned-state-save" not in fixed_by_patch and not status.get("fixed_upstream_from_by_patch"):
        fixed_by_patch["pinned-state-save"] = legacy_fixed

    active: list[dict] = []
    newly_fixed: dict[str, int] = {}
    for p in PATCHES:
        pid = p["id"]
        known = fixed_by_patch.get(pid, 0)
        if known and build >= known:
            continue
        pr_num = int(p.get("upstream_pr") or 0)
        if pr_num > 0:
            pr = _api(f"repos/{UPSTREAM}/pulls/{pr_num}")
            if pr.get("merged") and pr.get("merge_commit_sha"):
                cmp = _api(f"repos/{UPSTREAM}/compare/{pr['merge_commit_sha']}...{tag}")
                if cmp.get("status") in ("ahead", "identical"):
                    newly_fixed[pid] = build
                    continue
        active.append(p)
    return active, newly_fixed


def plan() -> None:
    releases = _api(f"repos/{UPSTREAM}/releases?per_page=10")
    tag = ""
    for rel in releases:
        t = str(rel.get("tag_name") or "")
        if rel.get("draft") or not re.fullmatch(r"b\d+", t):
            continue
        names = {a.get("name") for a in rel.get("assets") or []}
        if f"llama-{t}-bin-win-cpu-x64.zip" in names and any(
                re.fullmatch(rf"llama-{re.escape(t)}-bin-win-cuda-12\.\d+-x64\.zip", n or "") for n in names):
            tag = t
            break
    if not tag:
        _output(action="skip", tag="", build="", patches="", newly_fixed="")
        return
    build = int(tag[1:])
    status = _load_status()
    active, newly_fixed = _active_patches(tag, build, status)
    newly_csv = ",".join(f"{k}={v}" for k, v in sorted(newly_fixed.items()))
    if not active:
        fixed_from = int(status.get("fixed_upstream_from") or 0)
        if fixed_from and build >= fixed_from and not newly_fixed:
            print(f"{tag}: llama.cpp has every patch itself since b{fixed_from}")
            _output(action="skip", tag=tag, build=build, patches="", newly_fixed="")
            return
        print(f"{tag}: contains every tracked patch")
        _output(action="mark_fixed", tag=tag, build=build, patches="", newly_fixed=newly_csv)
        return
    want_sha = _patches_sha256(active)
    existing = (status.get("builds") or {}).get(str(build)) or {}
    if existing and existing.get("patches_sha256") == want_sha:
        print(f"{tag}: already built with the current patches ({', '.join(p['id'] for p in active)})")
        _output(action="skip", tag=tag, build=build, patches="", newly_fixed="")
        return
    patch_csv = ",".join(p["id"] for p in active)
    print(f"{tag}: building llama.dll with {patch_csv}")
    _output(action="build", tag=tag, build=build, patches=patch_csv, newly_fixed=newly_csv)


def official(tag: str) -> None:
    assets = _official_assets(tag)
    if not assets["cpu"] or not assets["cuda"]:
        sys.exit(f"{tag} has no complete Windows release yet")
    shas = []
    cpu_zip = _download(assets["cpu"]["browser_download_url"], WORK / assets["cpu"]["name"],
                        str(assets["cpu"].get("digest") or ""))
    shutil.rmtree(OFFICIAL_DIR, ignore_errors=True)
    with zipfile.ZipFile(cpu_zip) as z:
        z.extractall(OFFICIAL_DIR)
    shas.append(_sha256(next(OFFICIAL_DIR.rglob("llama.dll"))))
    for kind in ("cuda", "vulkan"):
        asset = assets.get(kind)
        if not asset:
            continue
        pkg_zip = _download(asset["browser_download_url"], WORK / asset["name"],
                            str(asset.get("digest") or ""))
        with zipfile.ZipFile(pkg_zip) as z:
            member = next(n for n in z.namelist() if n.replace("\\", "/").split("/")[-1] == "llama.dll")
            shas.append(hashlib.sha256(z.read(member)).hexdigest())
    shas = sorted(set(shas))
    (WORK / "official.json").write_text(json.dumps({"tag": tag, "official_sha256": shas}), encoding="utf-8")
    print(f"{tag}: official llama.dll {', '.join(shas)}")


def apply_patches(src: str, patches_csv: str = "") -> None:
    active = _parse_patch_ids(patches_csv)
    for p in active:
        patch_path = HERE / p["file"]
        print(f"applying {p['id']} ({patch_path.name})")
        subprocess.run(["git", "-C", src, "apply", str(patch_path)], check=True)


def llvm(src: str) -> None:
    text = (Path(src) / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    m = re.search(r"choco install llvm --version=([0-9.]+)", text)
    _output(llvm=m.group(1) if m else "22.1.8")


def _dumpbin(*args: str) -> str:
    return subprocess.run(["dumpbin", "/nologo", *args], capture_output=True, text=True, check=True).stdout


def _exports(dll: Path) -> set[str]:
    return set(re.findall(r"^\s+\d+\s+[0-9A-F]+\s+[0-9A-F]{8}\s+(\S+)", _dumpbin("/exports", str(dll)), re.M))


def _imports_from_llama(binary: Path) -> list[str]:
    text = _dumpbin("/imports", str(binary))
    m = re.search(r"^\s+llama\.dll\s*$(.*?)(?=^\s+\S+\.dll\s*$|^\s+Summary)", text, re.M | re.S | re.I)
    return re.findall(r"^\s+[0-9A-F]+\s+(\S+)\s*$", m.group(1), re.M) if m else []


def verify(tag: str) -> None:
    if not OUR_DLL.is_file():
        sys.exit(f"no {OUR_DLL}")
    ours = _exports(OUR_DLL)
    missing = []
    for binary in sorted(OFFICIAL_DIR.rglob("*")):
        if binary.suffix.lower() in (".dll", ".exe") and binary.name.lower() != "llama.dll":
            missing += [f"{binary.name}: {n}" for n in _imports_from_llama(binary) if n not in ours]
    if missing:
        sys.exit("our llama.dll lacks names the official files need:\n" + "\n".join(missing[:50]))
    smoke = WORK / "smoke"
    shutil.rmtree(smoke, ignore_errors=True)
    shutil.copytree(OFFICIAL_DIR, smoke)
    dll = next(smoke.rglob("llama.dll"))
    shutil.copyfile(OUR_DLL, dll)
    server = next(smoke.rglob("llama-server.exe"))
    out = subprocess.run([str(server), "--version"], capture_output=True, text=True, timeout=120,
                         cwd=str(server.parent))
    text = out.stdout + out.stderr
    if out.returncode != 0 or f"build {tag[1:]}" not in text:
        sys.exit(f"llama-server --version failed with our llama.dll:\n{text[-2000:]}")
    print(f"{tag}: {len(ours)} exports, every import satisfied, llama-server starts")


def _gh(*args: str) -> None:
    subprocess.run(["gh", *args, "--repo", _repo()], check=True)


def _ensure_release() -> None:
    if _release():
        return
    _gh("release", "create", RELEASE_TAG, "--prerelease", "--title", "llama.cpp patches",
        "--notes", "llama.dll builds with Accuretta's upstream-pending patches (pinned chat saves "
                   "and qwen4exp shared-layer deduplication) for official Windows llama.cpp releases. "
                   "Built by .github/workflows/llama-fix.yml; the app applies them by itself. "
                   "Not an Accuretta release.")


def _upload_status(status: dict) -> None:
    path = WORK / "status.json"
    path.write_text(json.dumps(status, indent=1, sort_keys=True), encoding="utf-8")
    _gh("release", "upload", RELEASE_TAG, str(path), "--clobber")


def publish(tag: str, patches_csv: str = "", newly_fixed_csv: str = "") -> None:
    build = int(tag[1:])
    active = _parse_patch_ids(patches_csv)
    patch_ids = [p["id"] for p in active]
    patches_sha = _patches_sha256(active)
    official_info = json.loads((WORK / "official.json").read_text(encoding="utf-8"))
    fixed = _sha256(OUR_DLL)
    commit = subprocess.run(["git", "-C", "llama-src", "rev-parse", "HEAD"], capture_output=True,
                            text=True, check=True).stdout.strip()
    manifest = {
        "tag": tag,
        "build": build,
        "source_commit": commit,
        "patches": patch_ids,
        "patches_sha256": patches_sha,
        "patch_sha256": patches_sha,
        "fixed_sha256": fixed,
        "official_sha256": official_info["official_sha256"],
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    name = f"llama-fix-{tag}-win-x64.zip"
    zpath = WORK / name
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(OUR_DLL, "llama.dll")
        z.writestr("accuretta-llama-fix.json", json.dumps(manifest, indent=1))
        for p in active:
            patch_path = HERE / p["file"]
            z.write(patch_path, patch_path.name)
        z.write(WORK / "llama-src" / "LICENSE", "LICENSE-llama.cpp.txt")
    _ensure_release()
    _gh("release", "upload", RELEASE_TAG, str(zpath), "--clobber")
    status = _load_status()
    fixed_by_patch = dict(status.get("fixed_upstream_from_by_patch") or {})
    for pid, fixed_build in _parse_newly_fixed(newly_fixed_csv).items():
        prev = int(fixed_by_patch.get(pid) or 0)
        fixed_by_patch[pid] = min(prev, fixed_build) if prev else fixed_build
    status["fixed_upstream_from_by_patch"] = fixed_by_patch
    # Keep top-level fixed_upstream_from at 0 while any patch is still active
    # so older Accuretta clients continue receiving the patched llama.dll.
    status["fixed_upstream_from"] = 0
    builds = status.setdefault("builds", {})
    builds[str(build)] = {
        "tag": tag,
        "asset": name,
        "fixed_sha256": fixed,
        "official_sha256": official_info["official_sha256"],
        "patches": patch_ids,
        "patches_sha256": patches_sha,
        "built_at": manifest["built_at"],
    }
    for old in sorted(builds, key=int)[:-KEEP_BUILDS]:
        stale = builds.pop(old).get("asset")
        if stale:
            subprocess.run(["gh", "release", "delete-asset", RELEASE_TAG, stale, "--yes", "--repo", _repo()])
    _upload_status(status)
    print(f"published {name} ({', '.join(patch_ids)})")


def mark_fixed(tag: str) -> None:
    build = int(tag[1:])
    status = _load_status()
    fixed_by_patch = dict(status.get("fixed_upstream_from_by_patch") or {})
    for p in PATCHES:
        prev = int(fixed_by_patch.get(p["id"]) or 0)
        fixed_by_patch[p["id"]] = min(prev, build) if prev else build
    status["fixed_upstream_from_by_patch"] = fixed_by_patch
    current = int(status.get("fixed_upstream_from") or 0)
    status["fixed_upstream_from"] = min(current, build) if current else build
    _ensure_release()
    _upload_status(status)
    print(f"llama.cpp has every patch itself from b{status['fixed_upstream_from']} on")


def main() -> None:
    cmd, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    actions = {
        "plan": plan,
        "official": official,
        "apply": apply_patches,
        "llvm": llvm,
        "verify": verify,
        "publish": publish,
        "mark-fixed": mark_fixed,
    }
    if cmd not in actions:
        sys.exit(__doc__)
    actions[cmd](*args)


if __name__ == "__main__":
    main()
