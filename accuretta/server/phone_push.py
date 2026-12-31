# SPDX-License-Identifier: AGPL-3.0-only
"""Notifications on a phone's lock screen, for an agent that waits or has finished.

This is Web Push: the phone gives the app an address at its maker's push service (Apple,
Google, Mozilla), and this PC posts to it. The text is encrypted for that one phone
(RFC 8291), so the service passes on something it can't read. Nothing is sent, and no key
is made, until someone turns it on in the phone's settings (web/ui/ui-lock-notes.js); the
part that shows the message on the phone is web/js/push-worker.js.

The phone stays quiet while the person is already there: with Accuretta in front on the
phone, or using the PC for a task they gave there. Then the message waits, is dropped if
they deal with it, and is sent once they leave.

Whether they are there is asked, not remembered. A phone that is locked or swiped away often
doesn't get to say goodbye, and used to count as in front for up to 90 seconds more, so a
question that came up right after was held back. Now every open page is asked at the moment
something happens ("presence:ask", web/ui/ui-presence.js); a phone that is away can't answer.
A task given from the phone doesn't wait for the PC's mouse and keyboard either.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from accuretta.core.chats import get_chats
from accuretta.core.errors import _error_store
from accuretta.core.events import broadcast_event
from accuretta.core.events import subscribe
from accuretta.core.paths import DATA
from accuretta.core.persistence import load_json
from accuretta.core.persistence import save_json
from accuretta.core.public_tls import _public_source_tls
from accuretta.core.settings import _offline_active
from accuretta.core.updates import _UPDATE_REPO
from accuretta.security.approval_list import list_approvals
from presence_notify import _windows_input_idle_seconds


STORE = DATA / "phone_push.json"      # this PC's signing key and the phones that asked

# The only places a message is ever posted. The address comes from the phone, and this PC
# must not be talked into posting anywhere else, such as a machine on the home network.
_PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")

_MAX_PHONES = 8
_MAX_STEPS = 24            # the last things phones did on the way to a notification
_SETTING_UP_S = 1800.0     # from "add it to the Home Screen" to the icon being opened
_LONG_TASK_S = 40.0        # shorter ones end without a word, as with the sound
_NEXT_TASK_S = 3.0         # a queued message starts right after: then it isn't finished yet
_APPROVAL_AFTER_S = 120.0  # someone is there but hasn't answered (approvals expire after 5-10 min)
_DONE_AFTER_S = 600.0
_TEST_DELAY_S = 5.0        # time to lock the phone
_ANSWER_S = 3.0            # an open page answers "are you in front?" well within this
_ASK_AGAIN_S = 5.0         # someone is there: look again after this
_AT_DESK_S = 150.0         # the PC's mouse or keyboard was used this recently
_RETRY_S, _RETRIES = 15.0, 20   # the push service couldn't be reached

_store_lock = threading.RLock()
_idle_seconds = _windows_input_idle_seconds
_seen_at = 0.0             # when someone last had Accuretta in front of them, on any device
_away_seen_at = 0.0        # the same, on a phone or another PC
_answered = threading.Event()
_given_here: dict[str, bool] = {}   # chat -> its last message or answer came from this PC
_running: dict[str, dict] = {}
_watcher: threading.Thread | None = None


# ---- keys and phones -----------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    text = str(text or "").strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _why_not() -> str:
    if _offline_active:
        return "offline"
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return "package"
    return ""


def _load() -> dict:
    data = load_json(STORE, {})
    data = data if isinstance(data, dict) else {}
    data["phones"] = [p for p in (data.get("phones") or []) if isinstance(p, dict) and p.get("endpoint")]
    return data


def _signing_key():
    """This PC's key pair. The push service ties a phone's address to it."""
    from cryptography.hazmat.primitives.asymmetric import ec
    with _store_lock:
        data = _load()
        if not data.get("key"):
            value = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
            data["key"] = _b64(value.to_bytes(32, "big"))
            save_json(STORE, data)
        return ec.derive_private_key(int.from_bytes(_unb64(data["key"]), "big"), ec.SECP256R1())


def _public_bytes(key) -> bytes:
    from cryptography.hazmat.primitives import serialization as s
    return key.public_key().public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)


def push_info() -> dict:
    why = _why_not()
    return {"ready": not why, "why": why, "key": "" if why else _b64(_public_bytes(_signing_key()))}


def _endpoint_ok(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and port in (None, 443) and not parts.username and len(url) <= 2048
            and any(host == h or host.endswith("." + h) for h in _PUSH_HOSTS))


def add_phone(subscription) -> dict:
    why = _why_not()
    if why:
        return {"ok": False, "error": why}
    sub = subscription if isinstance(subscription, dict) else {}
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    endpoint = str(sub.get("endpoint") or "")
    try:
        public, auth = _unb64(keys.get("p256dh")), _unb64(keys.get("auth"))
    except ValueError:
        public = auth = b""
    if not _endpoint_ok(endpoint) or len(public) != 65 or public[0] != 4 or len(auth) != 16:
        return {"ok": False, "error": "This phone's push service is not supported."}
    with _store_lock:
        data = _load()
        phones = [p for p in data["phones"] if p["endpoint"] != endpoint]
        phones.append({"endpoint": endpoint, "p256dh": _b64(public), "auth": _b64(auth), "added": int(time.time())})
        data["phones"] = phones[-_MAX_PHONES:]
        save_json(STORE, data)
    note_step("signed up", urllib.parse.urlsplit(endpoint).hostname or "")
    start_phone_push()
    return {"ok": True}


def remove_phone(endpoint: str) -> dict:
    with _store_lock:
        data = _load()
        kept = [p for p in data["phones"] if p["endpoint"] != str(endpoint or "")]
        if len(kept) != len(data["phones"]):
            data["phones"] = kept
            save_json(STORE, data)
    return {"ok": True}


def note_step(step: str, detail: str = "", *, failed: bool = False) -> dict:
    """Write down how far a phone got. Signing up is done on the phone, over several screens,
    and a phone shows nobody its errors: without this, "it doesn't work" can't be looked up.
    A failure is also listed with the app's other errors.

    "setting_up" is for the freshly made Home Screen icon: it starts with no memory of the
    page that asked for it, so this PC tells it to carry on with the setting."""
    step, detail = " ".join(str(step or "").split())[:40], " ".join(str(detail or "").split())[:300]
    now = time.time()
    with _store_lock:
        data = _load()
        steps = [s for s in (data.get("steps") or []) if isinstance(s, dict)]
        last = next((s for s in reversed(steps) if s.get("step") in ("add the icon", "signed up")), {})
        setting_up = last.get("step") == "add the icon" and now - float(last.get("at") or 0) < _SETTING_UP_S
        steps.append({"at": round(now), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "step": step, "detail": detail})
        data["steps"] = steps[-_MAX_STEPS:]
        save_json(STORE, data)
    print(f"[phone] {step} {detail}".rstrip(), flush=True)
    if failed:
        try:
            _error_store.record("interface", "LockScreenNotification", f"{step}: {detail}"[:500], "phone", "")
        except Exception:
            pass
    return {"ok": True, "setting_up": setting_up}


# ---- one message ---------------------------------------------------------

def _hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, secret, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def _encrypt(plain: bytes, public: bytes, auth: bytes, *, one_time=None, salt: bytes | None = None) -> bytes:
    """RFC 8291 with RFC 8188's aes128gcm, as one record. one_time and salt are fresh for
    every message; only the test passes them, to check against the RFC's own example."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    one_time = one_time or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    mine = _public_bytes(one_time)
    shared = one_time.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public))
    secret = _hkdf(auth, shared, b"WebPush: info\x00" + public + mine, 32)
    key = _hkdf(salt, secret, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, secret, b"Content-Encoding: nonce\x00", 12)
    return salt + (4096).to_bytes(4, "big") + bytes([len(mine)]) + mine + AESGCM(key).encrypt(nonce, plain + b"\x02", None)


def _signature(endpoint: str) -> str:
    """RFC 8292: proof that the message comes from the PC this phone signed up with."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    parts = urllib.parse.urlsplit(endpoint)
    # "sub" must be a way to reach the sender's maker: the app's public page, never the user.
    claims = {"aud": f"https://{parts.hostname}", "exp": int(time.time()) + 6 * 3600,
              "sub": f"https://github.com/{_UPDATE_REPO}"}
    key = _signing_key()
    head = ".".join(_b64(json.dumps(x, separators=(",", ":")).encode()) for x in ({"typ": "JWT", "alg": "ES256"}, claims))
    r, s = decode_dss_signature(key.sign(head.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={head}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={_b64(_public_bytes(key))}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _post(endpoint: str, body: bytes, headers: dict) -> tuple[int, str]:
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_public_source_tls()))
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=12) as reply:
            return reply.status, ""
    except urllib.error.HTTPError as err:
        return err.code, err.read(300).decode("utf-8", "replace")


def _deliver(phone: dict, message: dict, ttl: int, topic: str = "") -> tuple[bool, str]:
    """(taken by the push service, else why not). A phone that is gone is forgotten."""
    if _why_not() or not _endpoint_ok(phone.get("endpoint", "")):
        return False, "Notifications can't be sent right now."
    headers = {"Authorization": _signature(phone["endpoint"]), "Content-Encoding": "aes128gcm",
               "Content-Type": "application/octet-stream", "TTL": str(int(ttl)), "Urgency": "high"}
    if topic:   # a newer message about the same thing replaces one still on its way
        headers["Topic"] = _b64(hashlib.sha256(topic.encode()).digest())[:32]
    body = _encrypt(json.dumps(message, ensure_ascii=False).encode("utf-8"), _unb64(phone["p256dh"]), _unb64(phone["auth"]))
    try:
        status, detail = _post(phone["endpoint"], body, headers)
    except Exception as err:
        note_step("not sent", str(err), failed=True)
        return False, "This PC couldn't reach the phone's notification service."
    if 200 <= status < 300:
        return True, ""
    if status in (404, 410):
        remove_phone(phone["endpoint"])
        note_step("sign-up ended", str(status))
        return False, "This phone's sign-up has ended. Turn the switch off and on again."
    note_step("refused", f"{status} {detail}", failed=True)
    return False, f"The phone's notification service said no ({status}). {detail[:120]}".strip()


def _send_all(message: dict, ttl: int, topic: str) -> bool:
    phones = _load()["phones"]
    taken = [_deliver(p, message, ttl, topic)[0] for p in phones]
    # No phone left to tell is as good as told; a retry would only repeat it.
    return any(taken) or not _load()["phones"]


def send_test(endpoint: str) -> dict:
    phone = next((p for p in _load()["phones"] if p["endpoint"] == str(endpoint or "")), None)
    if not phone:
        return {"ok": False, "error": "This phone is not registered. Turn notifications off and on again."}
    time.sleep(_TEST_DELAY_S)
    ok, error = _deliver(phone, {"title": "Accuretta", "body": "Notifications are working.", "tag": "test"}, 60)
    if ok:
        note_step("test sent")
    return {"ok": ok, "error": error}


# ---- is anyone there -----------------------------------------------------

def note_page(focused: bool, at_this_pc: bool) -> None:
    """A page says it's in front (web/ui/ui-presence.js), by itself or because it was asked.
    At this PC that only counts as far as the mouse and keyboard back it up: a window left
    open on an empty desk is nobody looking."""
    global _seen_at, _away_seen_at
    if not focused:
        return
    now = time.monotonic()
    idle = _idle_seconds() if at_this_pc else None
    if idle is None:
        _seen_at = _away_seen_at = now
        _answered.set()
    else:
        _seen_at = max(_seen_at, now - idle)


def note_given(chat_id: str, at_this_pc: bool) -> None:
    """Where the person is with this chat: the last place they wrote or answered from."""
    _given_here.pop(chat_id, None)
    _given_here[chat_id] = at_this_pc
    while len(_given_here) > 200:
        _given_here.pop(next(iter(_given_here)))


def _someone_there(chat_id: str) -> bool:
    # The page that runs the task hears of an approval first, down its own stream, and may
    # have answered a moment before it is asked here.
    since = time.monotonic() - 1.0
    _answered.clear()
    broadcast_event({"type": "presence:ask"})
    if _away_seen_at < since:
        _answered.wait(_ANSWER_S)
    if _away_seen_at >= since:
        return True
    if not _given_here.get(chat_id, True):
        return False
    idle = _idle_seconds()
    return idle is not None and idle <= _AT_DESK_S


def _tell_when_away(chat_id: str, over, send, limit_s: float) -> None:
    """Send it as soon as nobody is there, or after limit_s in any case; not at all once
    over() says it has been dealt with. Runs on a thread of its own."""
    until, tries = time.monotonic() + limit_s, 0
    while not over():
        if time.monotonic() < until and _someone_there(chat_id):
            time.sleep(_ASK_AGAIN_S)
            continue
        if over() or send() or tries >= _RETRIES:
            return
        tries += 1
        time.sleep(_RETRY_S)


# ---- what is worth a message ---------------------------------------------

# A message reads like one from any chat app: the chat's name, then what was said. An iPhone
# puts "from <the icon's name>" on a line of its own between the two, and no app can turn
# that off (WebKit, WebPushDaemon.mm), so the app's name is not repeated here.

def _chat_name(chat_id: str) -> str:
    title = str(((get_chats().get("chats") or {}).get(chat_id) or {}).get("title") or "").strip()
    return "Accuretta" if not title or title.lower() in ("new session", "new chat") else title[:60]


def _plain(text: str, limit: int = 160) -> str:
    text = re.sub(r"<think>.*?(</think>|$)|```.*?(```|$)", " ", str(text or ""), flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?m)^\s*(#{1,6}|[-*>]|\d+\.)\s+|^[-:| ]{3,}$|\|", " ", text)
    text = re.sub(r"[*`]+", "", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _announce_approval_wait(entry: dict) -> None:
    aid, chat_id = str(entry.get("id") or ""), str(entry.get("chat_id") or "")

    def send() -> bool:
        # Only that it waits. Never the command: it can hold a password.
        body = "Approval required" + (": possible hidden instruction" if (entry.get("details") or {}).get("from_log") else "")
        return _send_all({"title": _chat_name(chat_id), "body": body, "tag": f"ok:{chat_id}",
                          "chat": chat_id, "badge": len(list_approvals())}, 600, f"ok:{chat_id}")

    _tell_when_away(chat_id, lambda: all(str(a.get("id")) != aid for a in list_approvals()), send, _APPROVAL_AFTER_S)


def _announce_end(chat_id: str, turn: dict, ended: float) -> None:
    time.sleep(_NEXT_TASK_S)
    if chat_id in _running:
        return

    def send() -> bool:
        body = f"Stopped with an error. {_plain(turn['error'])}" if turn["error"] else _plain(turn["text"])
        return _send_all({"title": _chat_name(chat_id), "body": body.strip() or "The reply is ready.",
                          "tag": f"end:{chat_id}", "chat": chat_id, "badge": len(list_approvals())}, 4 * 3600, f"end:{chat_id}")

    _tell_when_away(chat_id, lambda: chat_id in _running or _seen_at >= ended, send, _DONE_AFTER_S)


def _on_event(evt: dict) -> None:
    kind = evt.get("type")
    if kind not in ("chat_start", "final", "error", "chat_end", "approval:new"):
        return
    chat_id = str(evt.get("chat_id") or "")
    turn = _running.get(chat_id)
    if kind == "approval:new" and _load()["phones"]:
        threading.Thread(target=_announce_approval_wait, args=(evt.get("approval") or {},), daemon=True).start()
    elif kind == "chat_start":
        _running[chat_id] = {"started": time.monotonic(), "text": "", "error": "", "stopped": False}
    elif turn and kind == "error":
        turn["error"] = str(evt.get("error") or "The agent stopped with an error.")
    elif turn and kind == "final":
        message = evt.get("message") or {}
        turn["text"] = str(message.get("content") or "")
        turn["stopped"] = bool(message.get("_stopped"))
        if message.get("_failed") and not turn["error"]:
            turn["error"] = turn["text"] or "The agent stopped with an error."
    elif turn and kind == "chat_end":
        _running.pop(chat_id, None)
        ended = time.monotonic()
        if not turn["stopped"] and ended - turn["started"] >= _LONG_TASK_S and _load()["phones"]:
            threading.Thread(target=_announce_end, args=(chat_id, turn, ended), daemon=True).start()


def start_phone_push() -> None:
    """Follow the app's events once a phone has asked. Called at start-up and on sign-up."""
    global _watcher
    with _store_lock:
        if _watcher or _why_not() or not _load()["phones"]:
            return
        queue, _ = subscribe()

        def follow():
            while True:
                try:
                    _on_event(queue.get())
                except Exception as err:
                    print(f"[phone] {err}", flush=True)

        _watcher = threading.Thread(target=follow, name="phone-push", daemon=True)
        _watcher.start()
