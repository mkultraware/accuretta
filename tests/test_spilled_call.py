"""A tool call with one mark missing is still that call, and never text in the chat.

2026-12-25, Mistral 5 Nano (a 3-bit file), an OSINT project: the model wrote
`{"path "C:\\\\Users...` instead of `{"path": "C:\\\\Users...`. The model server read an
empty write_file call and sent the whole file after it as the answer, so the chat
filled with raw escaped code and nothing was saved."""
import json
import unittest

import bridge  # noqa: F401  (registers the tools)
from accuretta.agent.spilled_call import (native_call_args, read_slipped_args, reads_as_call_rest,
                                          rejoin_spilled_call)
from test_reply_without_limit import run_turn

CODE = ('"""Scores."""\nimport re\n\nprint("hi", "there")\nd = {"a": "b", "content": 1}\n'
        's = f"{re.escape(\'\\\\n\')}"\n# <b>\u00e9</b>\n' * 40)
CALL = {"path": "C:\\Users\\me\\test 1\\risk_engine.py", "content": CODE}
JSON = json.dumps(CALL)
REST = JSON[len('{"path": "'):]


def once(text, old, new):
    assert old in text
    return text.replace(old, new, 1)


def spilled(rest, step=7, args="{}", name="write_file"):
    """The deltas maya's server sent: thinking, a call without its arguments, the rest as text."""
    return ([{"reasoning_content": "I'll write."},
             {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": name, "arguments": ""}}]},
             {"tool_calls": [{"index": 0, "function": {"arguments": args}}]}]
            + [{"content": rest[i:i + step]} for i in range(0, len(rest), step)])


def shown(events):
    return "".join(e.get("content") or "" for e in events if e["type"] == "delta")


class ReadingSlips(unittest.TestCase):
    def test_one_missing_mark_does_not_cost_the_call(self):
        slips = {
            'path "C:': once(JSON, '"path": "', '"path "'),
            'both keys': once(once(JSON, '"path": "', '"path "'), '"content": "', '"content "'),
            'colon': once(JSON, '"path": ', '"path" '),
            "value's quote": once(JSON, '"path": "', '"path": '),
            "last value's quote": once(JSON, '"content": "', '"content":'),
            "opening": JSON[2:],
            "key's first quote": once(JSON, '{"path', '{path'),
            "key's last quote": once(JSON, '"path": ', '"path: '),
            "second key's first quote": once(JSON, ', "content"', ', content"'),
        }
        for what, raw in slips.items():
            with self.subTest(what):
                self.assertRaises(ValueError, json.loads, raw)
                self.assertEqual(native_call_args("write_file", raw), CALL)

    def test_quotes_without_their_backslash(self):
        text = 'print("hi", "there")\\nd = {"a": "b", "c": 1}\\n'
        raw = '{"path": "a.py", "content": "' + text + '"}'
        self.assertEqual(native_call_args("write_file", raw)["content"], text.replace("\\n", "\n"))

    def test_other_text_is_left_to_the_old_repair(self):
        for name, raw, want in (
                ("write_file", JSON, CALL),
                ("web_search", '{"query":Casemiro news today}', {"query": "Casemiro news today"}),
                ("write_file", '{"path":<|"|>a.py<|"|>,"content":<|"|>x<|"|>}', {"path": "a.py", "content": "x"}),
                ("write_file", '{"path": "a.py"}', {"path": "a.py"}), ("write_file", "", {}), ("write_file", None, {})):
            self.assertEqual(native_call_args(name, raw), want)
        self.assertIsNone(read_slipped_args("write_file", "I saved it."))
        self.assertIsNone(read_slipped_args("write_file", once(JSON, '"path": "', '"path "')[:-9]))   # cut off
        self.assertIsNone(read_slipped_args("no_such_tool", JSON))

    def test_the_rest_of_a_call_is_told_from_an_answer(self):
        self.assertEqual(rejoin_spilled_call("write_file", "{}", REST), CALL)
        self.assertEqual(rejoin_spilled_call("write_file", '{"path": "a.py"}', 'x = \\"1\\"\\n"}'),
                         {"path": "a.py", "content": 'x = "1"\n'})
        self.assertEqual(rejoin_spilled_call("write_file", '{"path": "a.py", "content": "print("}', 'hi\\")"}'),
                         {"path": "a.py", "content": 'print("hi")'})
        self.assertTrue(reads_as_call_rest("write_file", "{}", REST[:300]))
        self.assertTrue(reads_as_call_rest("write_file", JSON, 'hi\\")\\n"}'))
        for text in ("I've saved the file, take a look.", "\n", 'The config is {"a": "b"}', 'It says "ok".',
                     'Example: {"path": "a", "content": "b"} as you see.',
                     "Run `print(\"a\")`\nand C:\\\\x."):
            for args in ("{}", JSON):
                self.assertIsNone(rejoin_spilled_call("write_file", args, text), text)
                self.assertFalse(reads_as_call_rest("write_file", args, text), text)


class InTheChat(unittest.TestCase):
    def test_the_file_is_written_and_nothing_shows(self):
        final, requests, events, ran, _ = run_turn([spilled(REST), "Done."])
        self.assertEqual(ran, [("write_file", CALL)])
        self.assertEqual(shown(events), "Done.")
        sent = requests[1]["messages"][-2]
        self.assertEqual(json.loads(sent["tool_calls"][0]["function"]["arguments"]), CALL)
        self.assertNotIn("risk_engine", sent.get("content") or "")
        rows = [e for e in events if e["type"] == "tool_progress"]        # the live "Writing" row, as usual
        self.assertEqual(rows[-1]["path"], CALL["path"])
        self.assertGreater(rows[-1]["added"], 200)

    def test_a_rest_that_never_ended_is_hidden_and_the_call_not_run_with_it(self):
        _, requests, events, ran, _ = run_turn([spilled(REST[:900]), "Done."])
        self.assertEqual(ran, [])
        self.assertTrue(shown(events).startswith("Done."))
        self.assertIn("was not executed", requests[1]["messages"][-1]["content"])   # asked for again

    def test_a_file_is_never_written_cut_short(self):
        # The server ended the text at a quote without its backslash and sent the rest as the answer.
        args = '{"path": "a.py", "content": "d = {", "c": 1}'
        _, _, events, ran, _ = run_turn([spilled('\\ns = 1\\n"}', args=args), "Done."])
        self.assertEqual(ran, [])
        self.assertTrue(shown(events).startswith("Done."))

    def test_a_real_answer_after_a_call_still_shows(self):
        _, _, events, ran, _ = run_turn([spilled("I've written the file.", args=JSON), "Done."])
        self.assertEqual(ran, [("write_file", CALL)])
        self.assertEqual(shown(events), "I've written the file.Done.")

    def test_a_server_that_passes_the_broken_arguments_on(self):
        raw = once(JSON, '"path": "', '"path "')
        _, _, _, ran, _ = run_turn([spilled("", args=raw), "Done."])
        self.assertEqual(ran, [("write_file", CALL)])


if __name__ == "__main__":
    unittest.main()
