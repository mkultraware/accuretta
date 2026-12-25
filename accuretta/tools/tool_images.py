# SPDX-License-Identifier: AGPL-3.0-only
"""Pictures in tool results: the agent's own screenshots reach the model as
images, the way a picture the user attaches does, instead of as a text
description written by a separate look.

Measured 2026-12-04 on Qwen4-35B-A3B (llama.cpp b12973, projector on the CPU):
the separate look took ~30 s per screenshot (~14 s reading the image, ~15 s
writing ~700 tokens) and got details wrong. It called a render's curled fingers
straight, and the agent then spent edits "fixing" a curl that already worked.
Shown as a picture, the same render cost ~14 s and ~1,300 tokens, and the model
read the curl correctly.

When: the loaded model has its projector and its chat template keeps an image
inside a tool message (checked once per model with /apply-template), and the
context is big enough for a picture at all (tool_pictures_fit). Otherwise the
tools describe as before. Desktop captures used for clicking and images
fetched from the web keep their text: the first need screen coordinates, and
the second's text is what the web guard checks commands against.

A picture stays where it was sent. The chat stores the tool's text plus the
path of a PNG copy under data/tool_images, and every replay rebuilds the same
content from that file, so a new message never changes earlier prompt text
(which makes hybrid models re-read the chat, see _CARRIED_STATE_NOTES).

The newest screenshots matter most, so new ones are always pictures. When the
pictures in the chat pass TOOL_IMAGE_CTX_SHARE of the context, the oldest are
swapped for a short note in one go, down to half of that, so the re-read this
costs comes once in a long while rather than with every screenshot
(retire_old_tool_pictures). Pictures the user attached are never touched.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import io
import math
import re
import struct
import threading
import urllib.error
import zlib

from accuretta.core.optional_imports import Image
from accuretta.core.paths import DATA
from accuretta.runtime.llama_post import llama_post
from accuretta.runtime.llama_process import _llama


TOOL_IMAGE_DIR = DATA / "tool_images"
TOOL_IMAGE_MAX_EDGE = 1568        # the cap attached pictures get (wire_replay.IMAGE_WIRE_MAX_EDGE)
TOOL_IMAGE_CTX_SHARE = 0.25       # past this share of the context the oldest pictures are cleared...
TOOL_IMAGE_KEEP_SHARE = 0.125     # ...down to this share, so it happens once in a long while
NEXT_IMAGE_TOKENS = 1300          # one typical screenshot: a 1440x900 render is ~1,270
RETIRED_NOTE = ("\n[a screenshot was shown here and later cleared to make room; "
                "take a new one if you need to see it again]")

_NATIVE = contextvars.ContextVar("accuretta_native_tool_images", default=False)


def native_tool_images_on() -> bool:
    """True while a tool runs for a chat that shows its pictures to the model:
    the tool then hands back the image (`_model_image`) instead of describing it."""
    return bool(_NATIVE.get())


def allow_native_tool_images(ctx: contextvars.Context, on: bool) -> None:
    """Set the switch inside a copied context, before the tool runs in it."""
    ctx.run(_NATIVE.set, bool(on))


# ---- does this model's template keep a picture in a tool result? ----------

_PROBE_TEXT = "accuretta-tool-image-probe"
_MEDIA_MARKER_RE = re.compile(r"<__media\w*__>")
_probe_cache: dict[str, bool] = {}
_probe_lock = threading.Lock()


def _probe_png() -> str:
    """A 16x16 grey PNG as a data URL, made without PIL."""
    w = h = 16
    raw = b"".join(b"\x00" + b"\x80\x80\x80" * w for _ in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _probe_messages() -> list[dict]:
    return [
        {"role": "user", "content": "Take a screenshot."},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "probe1", "type": "function",
            "function": {"name": "web_render", "arguments": "{\"action\": \"screenshot\"}"}}]},
        {"role": "tool", "tool_call_id": "probe1", "content": [
            {"type": "text", "text": _PROBE_TEXT},
            {"type": "image_url", "image_url": {"url": _probe_png()}}]},
    ]


def tool_images_supported() -> bool:
    """Whether the running model sees a picture placed in a tool result: it has
    a projector, and its template, rendered by the server, keeps the image
    marker after the tool's text. Asked once per model and projector; a server
    that can't be reached is asked again next time."""
    try:
        if not _llama.is_vision_capable():
            return False
        key = f"{_llama.loaded_model()}|{_llama.loaded_mmproj()}"
    except Exception:
        return False
    with _probe_lock:
        if key in _probe_cache:
            return _probe_cache[key]
    try:
        out = llama_post("/apply-template", {"messages": _probe_messages()}, timeout=10)
        prompt = str((out or {}).get("prompt") or "")
        at = prompt.find(_PROBE_TEXT)
        ok = at >= 0 and bool(_MEDIA_MARKER_RE.search(prompt, at))
    except urllib.error.HTTPError as e:
        if e.code == 503:       # still loading: ask again next time
            return False
        ok = False              # the server answered: this build or template refuses it
    except Exception:
        return False
    with _probe_lock:
        _probe_cache[key] = ok
    return ok


# ---- how much of the context pictures take ---------------------------------

def image_tokens_estimate(width: int, height: int) -> int:
    """Tokens for one picture: one per 32x32 pixels, as Qwen-VL style
    projectors count (16 px patches merged 2x2). High for projectors with a
    fixed count (Gemma: 256), which only makes the budget careful."""
    return max(64, math.ceil(max(1, width) / 32) * math.ceil(max(1, height) / 32))


_url_tokens: dict[int, int] = {}


def _data_url_tokens(url: str) -> int:
    key = hash(url)
    if key in _url_tokens:
        return _url_tokens[key]
    tokens = 600                # tokens.py's flat guess, when the size can't be read
    try:
        b64 = url.split(",", 1)[1] if url.startswith("data:") else url
        head = base64.b64decode(b64[:44] + "=" * (-len(b64[:44]) % 4))
        if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
        else:
            with Image.open(io.BytesIO(base64.b64decode(b64))) as img:
                w, h = img.size
        tokens = image_tokens_estimate(w, h)
    except Exception:
        pass
    if len(_url_tokens) > 512:
        _url_tokens.clear()
    _url_tokens[key] = tokens
    return tokens


def _picture_tokens(m: dict) -> int:
    content = m.get("content") if isinstance(m, dict) else None
    if not isinstance(content, list):
        return 0
    return sum(_data_url_tokens(str((part.get("image_url") or {}).get("url") or ""))
               for part in content if isinstance(part, dict) and part.get("type") == "image_url")


def conversation_image_tokens(msgs: list[dict]) -> int:
    """Estimated tokens of every picture in the messages, the user's included."""
    return sum(_picture_tokens(m) for m in msgs or [])


def tool_pictures_fit(ctx_limit: int) -> bool:
    """Whether this context takes screenshots as pictures at all: one typical
    screenshot must fit in TOOL_IMAGE_CTX_SHARE of it (about 5k of context
    and up). Smaller contexts keep text descriptions."""
    return bool(ctx_limit) and ctx_limit * TOOL_IMAGE_CTX_SHARE >= NEXT_IMAGE_TOKENS


# Files of pictures cleared this turn, per chat: the chat's stored copies of
# earlier turns are swapped too when the turn is saved (retire_stored_tool_pictures).
_retired: dict[str, set[str]] = {}     # chat -> _retired_key of each cleared message
_RETIRED_MAX_CHATS = 64


def _retired_key(m: dict, files) -> str:
    # The call id as well as the file: the same page shot twice is one file, and
    # clearing the older message must not clear the newer one in the saved chat.
    return str(m.get("tool_call_id") or "") + "|" + "|".join(str(f) for f in files or [])


def retire_old_tool_pictures(chat_id: str, msgs: list[dict], ctx_limit: int) -> tuple[int, int]:
    """When the agent's pictures in `msgs` pass TOOL_IMAGE_CTX_SHARE of the
    context, swap the oldest for RETIRED_NOTE until they fill at most
    TOOL_IMAGE_KEEP_SHARE. The newest always stays. Changes the messages in
    place and returns (pictures cleared, tokens freed)."""
    if not ctx_limit or ctx_limit <= 0:
        return 0, 0
    pics = [(m, _picture_tokens(m)) for m in msgs or []
            if isinstance(m, dict) and m.get("role") == "tool" and m.get("_tool_image_files")
            and isinstance(m.get("content"), list)]
    total = sum(t for _, t in pics)
    if total <= ctx_limit * TOOL_IMAGE_CTX_SHARE:
        return 0, 0
    keep = ctx_limit * TOOL_IMAGE_KEEP_SHARE
    cleared = freed = 0
    gone = _retired.setdefault(chat_id or "", set())
    for m, tokens in pics[:-1]:
        if total - freed <= keep:
            break
        text = m.get("_tool_text")
        if text is None:
            text = "".join(str(p.get("text") or "") for p in m["content"]
                           if isinstance(p, dict) and p.get("type") == "text")
        gone.add(_retired_key(m, m.pop("_tool_image_files")))
        m.pop("_tool_text", None)
        m["content"] = str(text) + RETIRED_NOTE
        cleared += 1
        freed += tokens
    while len(_retired) > _RETIRED_MAX_CHATS:
        _retired.pop(next(iter(_retired)))
    return cleared, freed


def retire_stored_tool_pictures(chat_id: str, messages: list[dict]) -> int:
    """Swap the pictures cleared this turn in the chat's stored messages (from
    earlier turns), so the next turn replays them as the note too. Returns how
    many messages changed."""
    gone = _retired.get(chat_id or "")
    if not gone:
        return 0
    changed = 0
    for m in messages or []:
        if (isinstance(m, dict) and m.get("role") == "tool" and m.get("image_files")
                and _retired_key(m, m["image_files"]) in gone):
            m["content"] = str(m.get("content") or "") + RETIRED_NOTE
            m.pop("image_files", None)
            changed += 1
    return changed


def forget_retired(chat_id: str) -> None:
    """After the turn is saved: the stored chat now holds the notes."""
    _retired.pop(chat_id or "", None)


# ---- the copy the chat keeps -----------------------------------------------

_file_urls: dict[str, str] = {}     # file -> data URL, so replays don't re-read it

def stash_tool_image(path: str) -> dict:
    """Make the picture the model gets: RGB (transparency on white), at most
    TOOL_IMAGE_MAX_EDGE on the long side, PNG, saved under data/tool_images by
    content. Returns {"file", "url", "width", "height"}; raises if the image
    can't be read."""
    with Image.open(path) as src:
        src.load()
        if src.mode in ("RGBA", "LA") or (src.mode == "P" and "transparency" in src.info):
            rgba = src.convert("RGBA")
            img = Image.new("RGB", rgba.size, (255, 255, 255))
            img.paste(rgba, mask=rgba.split()[-1])
        else:
            img = src.convert("RGB")
    w, h = img.size
    if max(w, h) > TOOL_IMAGE_MAX_EDGE:
        scale = TOOL_IMAGE_MAX_EDGE / max(w, h)
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    TOOL_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    out = TOOL_IMAGE_DIR / f"{hashlib.sha256(raw).hexdigest()[:24]}.png"
    if not out.exists():
        out.write_bytes(raw)
    url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    _file_urls[str(out)] = url
    return {"file": str(out), "url": url, "width": img.size[0], "height": img.size[1]}


def _file_data_url(path: str) -> str | None:
    url = _file_urls.get(path)
    if url is None:
        try:
            with open(path, "rb") as f:
                url = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
        except OSError:
            return None
        if len(_file_urls) > 128:
            _file_urls.clear()
        _file_urls[path] = url
    return url


# ---- the tool message, live and stored -------------------------------------

def tool_message_with_images(msg: dict, files: list[str], urls: list[str]) -> dict:
    """The wire tool message with its pictures after the tool's text. The
    private keys carry what the chat stores (text + files)."""
    text = str(msg.get("content") or "")
    out = dict(msg)
    out["content"] = [{"type": "text", "text": text}] + [
        {"type": "image_url", "image_url": {"url": u}} for u in urls]
    out["_tool_text"] = text
    out["_tool_image_files"] = list(files)
    return out


def stored_tool_fields(im: dict) -> dict:
    """What the chat stores for a tool message that carries pictures:
    its text and the picture files. {} for any other message."""
    if not im.get("_tool_image_files"):
        return {}
    return {"content": str(im.get("_tool_text") or ""),
            "image_files": [str(f) for f in im["_tool_image_files"]]}


_GONE_NOTE = "\n[the image that was shown here is no longer on disk]"
_BLIND_NOTE = "\n[an image was shown here; the model now loaded can't see images]"


def replay_tool_message(m: dict, show_images: bool) -> dict:
    """A stored tool message's content for the wire: the same text and
    pictures it had when it was sent (with the private keys that let
    retire_old_tool_pictures clear it later), or the text with a note when the
    pictures can't be shown."""
    text = str(m.get("content") or "")
    if not show_images:
        return {"content": text + _BLIND_NOTE}
    files = [str(f) for f in (m.get("image_files") or [])]
    urls = [_file_data_url(f) for f in files]
    if not urls or any(u is None for u in urls):
        return {"content": text + _GONE_NOTE}
    return {"content": [{"type": "text", "text": text}] + [
                {"type": "image_url", "image_url": {"url": u}} for u in urls],
            "_tool_text": text, "_tool_image_files": files}
