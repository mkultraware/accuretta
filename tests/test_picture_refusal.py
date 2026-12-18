"""A picture the chat model can't see is refused before anything is saved,
and the refusal says what to do.

2026-12-18: a picture went to Qwen4 while pictures were off (a
model switch had turned the manual projector off) and the projector file sat
one folder up. The bridge refused with "load a vision-capable GGUF", which
was the wrong advice, and the composer showed the error in a hidden bubble.
These pin the bridge half: nothing saved, and when the model's projector is
on disk the message names the switch instead of a download.
"""
import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import bridge
from _patching import bridge_patch

_LOOPBACK = ".".join(("127", "0", "0", "1"))
_PIXEL = "data:image/png;base64,iVBORw0KGgo="


class PictureRefusalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bridge.Handler.log_message = lambda self, fmt, *a: None
        cls.httpd = bridge.AccurettaHTTPServer((_LOOPBACK, 0), bridge.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.chats = {"chats": {}, "order": []}
        self.saved = []
        self.settings = {
            "model": "stub", "model_path": "", "summarize_history": False,
            "desktop_enabled": False, "red_team_enabled": False,
            "rt_mission_state": False, "max_tool_rounds": 4,
            "mmproj_mode": "off", "mmproj_auto": False, "mmproj_path": "",
        }
        model = r"D:\MODELS\gsq-rco\Qwen4-35B-A3B-GSQ-RCO-IQ3_S-00001-of-00002.gguf"
        stubs = {
            "get_chats": lambda: self.chats,
            "save_json": lambda *a, **k: self.saved.append(a[0] if a else None),
            "get_settings": lambda: dict(self.settings),
            "broadcast_event": lambda evt: None,
            "_separate_vision_server_ready": lambda: False,
            "find_mmproj_for": lambda path: self.found if path == model else "",
            "run_chat_turn": lambda *a, **k: self.fail("a refused turn must not run"),
        }
        for name, stub in stubs.items():
            patcher = bridge_patch(name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)
        llama = bridge._llama
        for name, value in (("is_vision_capable", lambda: False),
                            ("loaded_model", lambda: model)):
            patcher = mock.patch.object(llama, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.found = ""

    def _send_picture(self):
        body = json.dumps({"message": "what is in this picture?", "mode": "agent",
                           "images": [_PIXEL]}).encode()
        req = urllib.request.Request(
            f"http://{_LOOPBACK}:{self.port}/api/chat", data=body,
            headers={"Content-Type": "application/json",
                     "X-Accuretta-Token": bridge._REQUEST_TOKEN})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=15)
        self.assertEqual(caught.exception.code, 400)
        return json.loads(caught.exception.read().decode("utf-8"))["error"]

    def test_projector_on_disk_names_the_switch(self):
        self.found = r"D:\MODELS\Qwen4-35B-A3B-mmproj-F16.gguf"
        error = self._send_picture()
        self.assertIn("Pictures are turned off", error)
        self.assertIn("Qwen4-35B-A3B-mmproj-F16.gguf", error)
        self.assertIn("automatic", error)
        self.assertNotIn("load a vision-capable GGUF", error)
        self.assertEqual(self.chats, {"chats": {}, "order": []}, "nothing may be saved")

    def test_no_projector_keeps_the_download_advice(self):
        error = self._send_picture()
        self.assertIn("can't see images", error)
        self.assertNotIn("Pictures are turned off", error)
        self.assertEqual(self.chats, {"chats": {}, "order": []})

    def test_projector_set_to_automatic_is_not_called_off(self):
        # Automatic but nothing loaded (say the projector failed): the switch
        # is already right, so don't tell the user to flip it.
        self.settings["mmproj_mode"] = "auto"
        self.found = r"D:\MODELS\Qwen4-35B-A3B-mmproj-F16.gguf"
        error = self._send_picture()
        self.assertNotIn("Pictures are turned off", error)


if __name__ == "__main__":
    unittest.main()
