"""Lock screen notifications: what leaves this PC, where it may go, and when the phone
stays quiet (accuretta/server/phone_push.py, web/ui/ui-lock-notes.js)."""
import base64
import json
import re
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import bridge
from accuretta.server import phone_push as push
from presence_notify import PresenceNotify

try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    ec = None

ROOT = bridge.ROOT
PHONE = "https://web.push.apple.com/QFAKE"


def key_from(text):
    return ec.derive_private_key(int.from_bytes(push._unb64(text), "big"), ec.SECP256R1())


@unittest.skipUnless(ec, "needs cryptography")
class PhonePushTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.idle = 9999.0
        self.posted, self.answer = [], (201, "")
        self.waiting = []
        self.phone_key, self.auth = ec.generate_private_key(ec.SECP256R1()), b"a" * 16
        presence = PresenceNotify(recent_focus_s=-1, run_escalator=False, idle_seconds=lambda: self.idle)
        for name, value in {
            "STORE": Path(folder.name) / "phone_push.json", "_offline_active": False, "_presence": presence,
            "_idle_seconds": lambda: self.idle, "_seen_at": 0.0, "_in_front": set(), "_running": {}, "_watcher": None,
            "_NEXT_TASK_S": 0, "_TEST_DELAY_S": 0, "start_phone_push": lambda: None,
            "_post": self.post, "list_approvals": lambda: self.waiting,
            "get_chats": lambda: {"chats": {"c1": {"title": "Site redesign"}}},
        }.items():
            patch = mock.patch.object(push, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def post(self, endpoint, body, headers):
        self.posted.append((endpoint, body, headers))
        return self.answer

    def subscription(self, endpoint=PHONE):
        return {"endpoint": endpoint, "keys": {"p256dh": push._b64(push._public_bytes(self.phone_key)), "auth": push._b64(self.auth)}}

    def read(self, body):
        """What the phone does with a message."""
        salt, theirs = body[:16], body[21:86]
        shared = self.phone_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
        secret = push._hkdf(self.auth, shared, b"WebPush: info\x00" + push._public_bytes(self.phone_key) + theirs, 32)
        plain = AESGCM(push._hkdf(salt, secret, b"Content-Encoding: aes128gcm\x00", 16)).decrypt(
            push._hkdf(salt, secret, b"Content-Encoding: nonce\x00", 12), body[86:], None)
        self.assertEqual(plain[-1:], b"\x02")
        return json.loads(plain[:-1])

    def test_the_encryption_matches_the_standards_own_example(self):
        # RFC 8291, section 5 / appendix A
        body = push._encrypt(
            b"When I grow up, I want to be a watermelon",
            push._unb64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),
            push._unb64("BTBZMqHH6r4Tts7J_aSIgg"),
            one_time=key_from("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), salt=push._unb64("DGv6ra1nlYgDCS1FRnbzlw"))
        self.assertEqual(push._b64(body), (
            "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"))

    def test_a_message_is_signed_and_only_the_phone_can_read_it(self):
        self.assertTrue(push.add_phone(self.subscription())["ok"])
        self.assertTrue(push.send_test(PHONE)["ok"])
        endpoint, body, headers = self.posted[0]
        self.assertEqual(endpoint, PHONE)
        self.assertNotIn(b"agent", body)
        self.assertIn("agent", self.read(body)["body"])
        token, public = re.fullmatch(r"vapid t=(\S+), k=(\S+)", headers["Authorization"]).groups()
        head, claims, signature = token.split(".")
        raw = push._unb64(signature)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push._unb64(public)).verify(
            encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
            f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        claims = json.loads(push._unb64(claims))
        self.assertEqual(claims["aud"], "https://web.push.apple.com")
        self.assertLess(claims["exp"] - time.time(), 24 * 3600)      # Apple refuses longer
        self.assertTrue(claims["sub"].startswith("https://github.com/"))   # the app, never the user
        self.assertEqual(public, push.push_info()["key"])            # the key the phone signed up with

    def test_it_never_posts_anywhere_but_a_push_service(self):
        for bad in ("http://web.push.apple.com/x", "https://192.168.1.1/x", "https://push.apple.com.evil.test/x",
                    "https://evilpush.apple.com.test/", "https://notpush.apple.com@127.0.0.1/x",
                    "https://web.push.apple.com:8443/x", "https://localhost/x", "file:///c:/x", ""):
            with self.subTest(bad):
                self.assertFalse(push.add_phone(self.subscription(bad))["ok"])
        self.assertTrue(push._endpoint_ok("https://fcm.googleapis.com/fcm/send/abc"))
        self.assertFalse(push.add_phone({"endpoint": PHONE, "keys": {"p256dh": "AAAA", "auth": "AA"}})["ok"])
        self.assertFalse(push.add_phone(None)["ok"])
        self.assertEqual(push._load()["phones"], [])
        self.assertIsNone(push._NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere.test"))

    def test_nothing_is_sent_in_offline_mode(self):
        push.add_phone(self.subscription())
        with mock.patch.object(push, "_offline_active", True):
            self.assertFalse(push.send_test(PHONE)["ok"])
            self.assertEqual(push.push_info(), {"ready": False, "why": "offline", "key": ""})
        self.assertEqual(self.posted, [])

    def test_a_phone_that_left_is_forgotten(self):
        push.add_phone(self.subscription())
        push.add_phone(self.subscription())
        self.assertEqual(len(push._load()["phones"]), 1)             # signing up again replaces it
        self.answer = (410, "")
        self.assertFalse(push.send_test(PHONE)["ok"])
        self.assertEqual(push._load()["phones"], [])

    def ask(self, **details):
        entry = {"id": "a1", "chat_id": "c1", "title": "Command on Windows host",
                 "command": "curl -u admin:hunter2 x", "details": details}
        self.waiting = [entry]
        push._announce_approval_wait(entry)

    def test_an_approval_says_what_and_why_but_never_the_command(self):
        push.add_phone(self.subscription())
        self.ask(soft_reasons=["deletes files it did not create"])
        message = self.read(self.posted[0][1])
        self.assertEqual(message["title"], "Needs your OK: Site redesign")
        self.assertEqual(message["body"], "Command on Windows host. It asks because it deletes files it did not create.")
        self.assertEqual((message["chat"], message["badge"]), ("c1", 1))
        self.assertNotIn("hunter2", json.dumps(message))

    def test_someone_at_the_pc_is_left_alone_until_they_leave(self):
        push.add_phone(self.subscription())
        self.idle = 5
        self.ask()
        push._presence.tick()
        self.assertEqual(self.posted, [])
        self.idle = 400                                              # they left without answering
        push._presence.tick()
        self.assertEqual(len(self.posted), 1)

    def test_an_answered_approval_is_never_sent(self):
        push.add_phone(self.subscription())
        self.idle = 5
        self.ask()
        self.waiting, self.idle = [], 400
        push._presence.tick()
        self.assertEqual(self.posted, [])

    def finish(self, took=60.0, **message):
        push._running["c1"] = {"started": time.monotonic() - took, "text": "", "error": "", "stopped": False}
        push._on_event({"type": "final", "chat_id": "c1", "message": {"content": "All **done**.\n\n```js\nx\n```", **message}})
        with mock.patch.object(push.threading, "Thread") as thread:
            push._on_event({"type": "chat_end", "chat_id": "c1"})
        for call in thread.call_args_list:
            call.kwargs["target"](*call.kwargs["args"])

    def test_a_long_task_says_so_and_a_short_or_stopped_one_does_not(self):
        push.add_phone(self.subscription())
        self.finish(took=10)
        self.finish(_stopped=True)
        self.assertEqual(self.posted, [])
        self.finish()
        message = self.read(self.posted[0][1])
        self.assertEqual((message["title"], message["body"]), ("Finished: Site redesign", "All done."))

    def test_the_reply_is_shortened_to_plain_words(self):
        self.assertEqual(push._plain("<think>hm</think>## Result\n\n- [parser.js](file:///c:/x) `drops` it\n\n| A | B |\n|---|---|\n| 1 | 2 |"),
                         "Result parser.js drops it A B 1 2")
        self.assertLessEqual(len(push._plain("word " * 200)), 161)

    def test_an_app_left_in_front_on_an_empty_desk_is_nobody_looking(self):
        push.add_phone(self.subscription())
        push.note_page("desktop", True, at_this_pc=True)             # its regular signal, mouse untouched for hours
        self.finish()
        self.assertEqual(len(self.posted), 1)

    def test_a_phone_with_the_app_open_is_not_told_what_it_shows(self):
        push.add_phone(self.subscription())
        push.note_page("phone", True, at_this_pc=False)
        self.finish()
        push.note_page("phone", True, at_this_pc=False)              # still open: they saw it end
        push.note_page("phone", False, at_this_pc=False)
        push._presence.tick()
        self.assertEqual(self.posted, [])

    def test_a_phone_just_put_away_counts_as_away(self):
        push.add_phone(self.subscription())
        push.note_page("phone", True, at_this_pc=False)
        push.note_page("phone", False, at_this_pc=False)
        self.finish()
        self.assertEqual(len(self.posted), 1)


class PhonePageTests(unittest.TestCase):
    def test_the_worker_always_shows_something_and_never_serves_the_app(self):
        worker = (ROOT / "web/js/push-worker.js").read_text(encoding="utf-8")
        self.assertNotIn('addEventListener("fetch"', worker)         # an old copy of the app would stick
        self.assertIn("showNotification(String(m.title ||", worker)
        self.assertIn("web/js/push-worker.js", bridge.STATIC_WHITELIST)

    def test_a_page_without_notifications_does_not_trip_over_them(self):
        # Safari has no Notification outside the Home Screen: naming it stopped the approval handler
        page = (ROOT / "web/ui/ui-notifications.js").read_text(encoding="utf-8")
        self.assertLess(page.index('typeof Notification === "undefined"'), page.index("Notification.permission"))

    def test_the_question_comes_straight_from_the_tap(self):
        page = (ROOT / "web/ui/ui-lock-notes.js").read_text(encoding="utf-8")
        flip = page[page.index("const flip ="):page.index("const step =")]
        self.assertEqual(flip.count("await"), 2)
        self.assertLess(flip.index("Notification.requestPermission()"), flip.index("signUp()"))

    def test_the_installer_brings_the_package_it_needs(self):
        self.assertRegex((ROOT / "tools/installer/requirements-installer.txt").read_text(encoding="utf-8"), r"(?m)^cryptography")


if __name__ == "__main__":
    unittest.main()
