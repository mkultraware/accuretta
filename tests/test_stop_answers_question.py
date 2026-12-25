"""Stop, pressed while the agent waits for an OK, answers the question: don't allow."""
import contextvars
import threading
import time
import unittest

import bridge
from _patching import bridge_patch


class StopAnswersQuestionTests(unittest.TestCase):
    def ask(self, chat_id):
        out = {}

        def run():
            bridge._current_chat_id.set(chat_id)
            started = time.monotonic()
            out["answer"] = bridge.request_approval(
                "Run this?", "git push origin main", {"kind": "shell", "force_prompt": True}, timeout_s=4)
            out["seconds"] = time.monotonic() - started

        with bridge_patch("get_settings", return_value={**bridge.DEFAULT_SETTINGS, "permission_mode": "hard"}):
            worker = threading.Thread(target=lambda: contextvars.Context().run(run))
            worker.start()
            time.sleep(.4)
            self.assertTrue(worker.is_alive(), "it should be waiting for an answer")
            bridge.cancel_chat("stop-test")
            worker.join(6)
        return out

    def setUp(self):
        self.stop = bridge._register_cancel("stop-test")
        self.addCleanup(bridge._unregister_cancel, "stop-test")

    def test_stop_refuses_the_open_question_at_once(self):
        out = self.ask("stop-test")
        self.assertEqual(out["answer"]["decision"], "deny")
        self.assertLess(out["seconds"], 2)

    def test_another_chats_stop_leaves_it_waiting(self):
        out = self.ask("another-chat")
        self.assertGreater(out["seconds"], 3)


if __name__ == "__main__":
    unittest.main()
