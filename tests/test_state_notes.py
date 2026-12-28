"""The task-state note stays where it was sent.

It used to be rebuilt every round and attached to the newest tool result only,
so the previous result lost its copy every round. That rewrote earlier prompt
text each round, and hybrid models (Qwen3.5/3.6/3.8) then re-read from their
last context checkpoint, often 8K+ tokens back. Now notes stay put and a new
one is added only when the text changes, so within a task each request is an
exact extension of the previous one.
"""
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

import bridge
from _patching import bridge_patch
from accuretta.agent import token_budget

HEADER = "[task state from the harness: follow it]"
VERIFY = "Verification: capture a reproducing check before editing."
PLAN = "=== ACTIVE PLAN ===\n- active: step one"
LEDGER = "=== RECENT TOOL LEDGER (harness-recorded outcomes) ===\n- ls ok"


def tool(i):
    return {"role": "tool", "tool_call_id": f"c{i}", "content": f"r{i}"}


def asst(i):
    return {"role": "assistant", "content": f"step {i}",
            "tool_calls": [{"id": f"c{i}", "function": {"name": "ls", "arguments": "{}"}}]}


class StateNotesTests(unittest.TestCase):
    def run_rounds(self, sections_per_round):
        notes = bridge._StateNotes()
        conv = [{"role": "system", "content": "sys"}, {"role": "user", "content": "do it"}]
        sent = []
        for r, sections in enumerate(sections_per_round):
            if r:
                conv += [asst(r), tool(r)]
            sent.append(notes.apply(list(conv), HEADER, sections, "user", r))
        return notes, sent

    def assert_append_only(self, sent):
        for earlier, later in zip(sent, sent[1:]):
            self.assertEqual(later[:len(earlier)], earlier)

    def test_unchanged_note_stays_put_and_is_refreshed_periodically(self):
        every = bridge._STATE_NOTE_REFRESH_EVERY
        _, sent = self.run_rounds([[VERIFY]] * (2 * every + 1))
        self.assert_append_only(sent)
        # Placed at round 0, then re-added every few rounds near the end.
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in sent[-1]), 3)
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in sent[every - 1]), 1)
        # At turn start it is its own message right after the user's ask.
        self.assertEqual(sent[-1][2], {"role": "user", "content": HEADER + "\n" + VERIFY})

    def test_changed_note_rides_the_newest_tool_result_and_old_ones_stay(self):
        plan2 = "=== ACTIVE PLAN ===\n- done: step one\n- active: step two"
        _, sent = self.run_rounds([[VERIFY, PLAN], [VERIFY, PLAN], [VERIFY, plan2], [VERIFY, plan2]])
        self.assert_append_only(sent)
        last = sent[-1]
        notes = [m for m in last if HEADER in str(m.get("content"))]
        self.assertEqual(len(notes), 2)
        self.assertIn("step two", notes[1]["content"])
        self.assertEqual(notes[1]["role"], "tool")          # inside a tool result, never its own message mid-task
        self.assertTrue(notes[1]["content"].startswith("r2\n\n" + HEADER))

    def test_ledger_alone_refreshes_every_few_rounds(self):
        rounds = [[VERIFY, f"{LEDGER} {i}"] for i in range(9)]
        _, sent = self.run_rounds(rounds)
        self.assert_append_only(sent)
        n_notes = sum(HEADER in str(m.get("content")) for m in sent[-1])
        # Round 0 places it; the ledger then changes every round but only rides
        # along with the refresh every _STATE_NOTE_REFRESH_EVERY rounds.
        self.assertEqual(n_notes, 1 + (8 // bridge._STATE_NOTE_REFRESH_EVERY))
        self.assertIn(f"{LEDGER} 8", sent[-1][-1]["content"])

    def test_trimmed_anchor_drops_its_note_and_a_fresh_one_is_placed(self):
        notes = bridge._StateNotes()
        conv = [{"role": "user", "content": "do it"}, asst(1), tool(1)]
        notes.apply(list(conv), HEADER, [VERIFY], "user", 1)
        # The trimmer dropped the message holding the note.
        conv2 = [{"role": "user", "content": "do it"}, asst(2), tool(2)]
        out = notes.apply(conv2, HEADER, [VERIFY], "user", 2)
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in out), 1)
        self.assertIn(HEADER, out[-1]["content"])

    def test_pile_up_is_capped(self):
        big = "x " * 2000
        rounds = [[VERIFY, f"=== ACTIVE PLAN ===\n{big}{i}"] for i in range(12)]
        notes, sent = self.run_rounds(rounds)
        self.assertLessEqual(notes.kept_tokens(),
                             bridge._STATE_NOTE_KEEP_TOKENS + bridge._approx_tokens(big) + 200)

    def long_task(self, steps, ctx, note=900, change=None):
        """A task whose plan changes every fourth step. Returns the notes, the
        conversation and how often a request rewrote what an earlier one sent."""
        notes, conv, before, rewrites = bridge._StateNotes(), [{"role": "user", "content": "do it"}], [], 0
        for i in range(steps):
            conv = conv + [asst(i), tool(i)]
            if change:
                conv = change(i, conv)
            plan = f"=== ACTIVE PLAN ===\n- active: step {i // 4}\n" + "word " * note
            out = notes.apply(list(conv), HEADER, [VERIFY, plan], "user", i, brief=["=== TASK STATE ==="], ctx=ctx)
            rewrites += out[:len(before)] != before
            before = out
        return notes, conv, rewrites

    def test_a_long_task_is_never_read_again_for_the_notes_alone(self):
        # Nano, 2026-12-22: 71 steps, 262,144 context. The notes passed 4% of it
        # and were dropped: 150,000 tokens read again, four minutes.
        notes, _, rewrites = self.long_task(80, 262144)
        self.assertGreater(notes.kept_tokens(), 262144 * 0.04)
        self.assertEqual(rewrites, 0)

    def test_old_notes_go_when_earlier_text_changes_anyway(self):
        def fold(i, conv):          # step 50: the start of the chat becomes a summary
            return ([{"role": "user", "content": "summary"}] + conv[-32:]) if i == 50 else conv
        notes, _, rewrites = self.long_task(51, 262144, note=1500, change=fold)
        self.assertEqual(rewrites, 1)                       # the fold's own
        self.assertEqual(len(notes.placed), 1)
        # few enough of them stay: nothing to win by sending the note again
        notes, _, _ = self.long_task(51, 262144, note=100, change=fold)
        self.assertGreater(len(notes.placed), 1)

    def test_notes_before_the_change_stay(self):
        def late(i, conv):          # an old message near the end changes
            return conv[:101] + [dict(conv[101], content="shorter")] + conv[102:] if i == 60 else conv
        notes, conv, _ = self.long_task(61, 262144, change=late)
        at = {id(m): n for n, m in enumerate(conv)}
        places = [at[id(p["anchor"])] for p in notes.placed]
        self.assertGreater(sum(n < 101 for n in places), 5)
        self.assertEqual([n for n in places if n >= 101], [len(conv) - 1])

    def test_the_safety_net_grows_with_the_context(self):
        limit = bridge._state_note_hard_limit
        self.assertEqual(limit(0), bridge._STATE_NOTE_KEEP_TOKENS)
        self.assertEqual(limit(8192), bridge._STATE_NOTE_KEEP_TOKENS)
        # Half the context: a fold comes first at every size (its trigger is
        # never under half), and takes the notes with it. At 15% a chat of many
        # messages was read again for its notes alone: 209,000 tokens (2026-12-27).
        for ctx in (32768, 262144, 400128):
            self.assertEqual(limit(ctx), ctx // 2)
            self.assertLessEqual(limit(ctx), bridge._summary_trigger_limit(ctx))
        notes, _, rewrites = self.long_task(40, 0)
        self.assertGreater(rewrites, 0)
        self.assertLess(notes.kept_tokens(), 2 * bridge._STATE_NOTE_KEEP_TOKENS)

    def test_no_new_note_while_a_tool_call_is_carried(self):
        notes = bridge._StateNotes()
        conv = [{"role": "user", "content": "do it"}, asst(1), tool(1)]
        first = notes.apply(list(conv), HEADER, [VERIFY], "user", 1)
        carry = {"role": "assistant", "content": "<tool_call>partial"}
        out = notes.apply(conv + [carry], HEADER, [VERIFY, PLAN], "user", 2, allow_new=False)
        self.assertIs(out[-1], carry)                       # the unfinished call stays last
        self.assertEqual(out[:len(first)], first)           # the earlier note stays put

    def test_no_sections_sends_nothing(self):
        notes = bridge._StateNotes()
        conv = [{"role": "user", "content": "chat"}]
        self.assertEqual(notes.apply(list(conv), HEADER, [], "user", 0), conv)


class OnceSectionTests(unittest.TestCase):
    """An attached skill (1.7k tokens) used to ride in every full note. A few
    plan updates filled the kept notes past their cap, they were all dropped,
    and the model read the whole chat again: 30,530 tokens mid-task on Qwen4
    (2026-12-11). It now goes out once while a kept note still carries it."""

    SKILL = "=== ACTIVE SKILL: frontend-design (user-loaded) ===\n" + "Use a 4px grid. " * 120

    def rounds(self, n, skill):
        notes = bridge._StateNotes()
        conv = [{"role": "user", "content": "build the page"}]
        sent = []
        for r in range(n):
            if r:
                conv += [asst(r), tool(r)]
            plan = f"=== ACTIVE PLAN ===\n- active: step {r}"
            sent.append(notes.apply(list(conv), HEADER, [VERIFY, skill, plan], "user", r))
        return sent

    def test_the_skill_is_sent_once_across_plan_updates(self):
        sent = self.rounds(5, self.SKILL)
        last = sent[-1]
        self.assertEqual(sum(self.SKILL in str(m.get("content")) for m in last), 1)
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in last), 5)
        for earlier, later in zip(sent, sent[1:]):
            self.assertEqual(later[:len(earlier) - 1], earlier[:-1])

    def test_after_a_reset_the_skill_comes_back(self):
        big = "=== ACTIVE SKILL: huge ===\n" + "step. " * 6000
        sent = self.rounds(3, big)
        for one in sent:
            self.assertEqual(sum(big in str(m.get("content")) for m in one), 1)
            self.assertIn(big, str(one[-1].get("content")))


class NewsOnlyTests(unittest.TestCase):
    """A note carries what the kept notes don't say yet. Every plan step and
    every message used to send all of it again: 1,400 tokens, most of them in the
    prompt already, until the pile was dropped and the chat read again whole."""

    BRIEF = ["=== TASK STATE (unchanged; the notes above still apply) ===\n- active: x"]
    PINS = "=== PINNED FOR THIS SESSION (facts) ===\n- the port is 8799"
    GOAL = "=== OBJECTIVE (what this is about) ===\noriginal ask: build it"

    def setUp(self):
        bridge._CARRIED_STATE_NOTES.clear()
        self.addCleanup(bridge._CARRIED_STATE_NOTES.clear)
        self.notes_dir = Path(tempfile.mkdtemp()) / "state_notes"
        self.addCleanup(shutil.rmtree, self.notes_dir.parent, True)
        patcher = bridge_patch("_STATE_NOTES_DIR", self.notes_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def plan(step):
        return f"=== ACTIVE PLAN (progress) ===\n- active: step {step}"

    @staticmethod
    def ledger(first, last):
        return "\n".join(["=== RECENT TOOL LEDGER (outcomes) ==="] + [f"- ok: call {i}" for i in range(first, last + 1)])

    def apply(self, notes, conv, sections, r, brief=BRIEF):
        return notes.apply(list(conv), HEADER, sections, "user", r, brief=brief, ctx=262144)

    def test_a_plan_step_sends_the_plan_and_the_new_ledger_lines(self):
        notes, conv = bridge._StateNotes(), [{"role": "user", "content": "do it"}]
        first = self.apply(notes, conv, [VERIFY, self.PINS, self.plan(1), self.ledger(1, 5), self.GOAL], 0)
        conv += [asst(1), tool(1)]
        second = self.apply(notes, conv, [VERIFY, self.PINS, self.plan(2), self.ledger(3, 7), self.GOAL], 1)
        self.assertEqual(second[:len(first)], first)
        note = second[-1]["content"]
        self.assertIn("step 2", note)
        self.assertEqual([i for i in range(1, 8) if f"call {i}" in note], [6, 7])
        for old in (VERIFY, "8799", "original ask"):
            self.assertNotIn(old, note)
        self.assertIn(token_budget._STATE_NOTE_NEWS_LINE, note)

    def test_an_engagement_keeps_whole_notes(self):
        # No brief: the mission and its scope go out with every note, as before.
        notes, conv = bridge._StateNotes(), [{"role": "user", "content": "do it"}]
        self.apply(notes, conv, [self.PINS, self.plan(1)], 0, brief=None)
        out = self.apply(notes, conv + [asst(1), tool(1)], [self.PINS, self.plan(2)], 1, brief=None)
        self.assertIn("8799", out[-1]["content"])

    def test_a_section_that_is_gone_brings_a_whole_note(self):
        # A finished plan or a removed pin still stands in an older note: only a
        # whole one says it no longer holds.
        notes, conv = bridge._StateNotes(), [{"role": "user", "content": "do it"}]
        self.apply(notes, conv, [VERIFY, self.PINS, self.plan(1)], 0)
        out = self.apply(notes, conv + [asst(1), tool(1)], [VERIFY, self.plan(1)], 1)
        self.assertIn(VERIFY, out[-1]["content"])
        self.assertIn("step 1", out[-1]["content"])
        self.assertNotIn(token_budget._STATE_NOTE_NEWS_LINE, out[-1]["content"])

    def test_the_ledger_goes_on_where_it_stopped(self):
        notes = bridge._StateNotes()
        same = "=== RECENT TOOL LEDGER ===\n" + "\n".join(["- ok: update_plan"] * 16)
        for before, now, want in [
                (self.ledger(1, 16), self.ledger(4, 19), [17, 18, 19]),
                (self.ledger(1, 3), self.ledger(1, 3), []),
                (self.ledger(1, 16), self.ledger(40, 55), list(range(40, 56)))]:
            told = [{"body": "", "full": True, "parts": token_budget._note_parts([before])}]
            texts, urgent, gone = notes._news([now], told)
            self.assertEqual([int(x.rsplit(" ", 1)[1]) for t in texts for x in t.split("\n")[1:]], want)
            self.assertFalse(urgent or gone)        # the ledger alone waits for the refresh
        told = [{"body": "", "full": True, "parts": token_budget._note_parts([same])}]
        self.assertEqual(notes._news([same], told)[0], [])

    def turn(self, conv, sections_of, n_rounds):
        conv, notes, sent = [dict(m) for m in conv], bridge._StateNotes("chat-n", carry=True), []
        for r in range(n_rounds):
            if r:
                conv += [asst(len(conv)), tool(len(conv))]
            sent.append(self.apply(notes, conv, sections_of(r), r))
        return sent, conv + [{"role": "assistant", "content": "done"}]

    def test_a_new_message_brings_only_what_is_new(self):
        base = [VERIFY, self.PINS, self.plan(1)]
        sent1, stored = self.turn([{"role": "user", "content": "first"}], lambda r: base + [self.ledger(1, 1 + r)], 3)
        sent2, _ = self.turn(stored + [{"role": "user", "content": "second"}],
                             lambda r: base + [self.ledger(1, 3), self.GOAL], 1)
        self.assertEqual(sent2[0][:len(sent1[-1])], sent1[-1])
        note = sent2[0][-1]["content"]
        self.assertEqual([i for i in range(1, 4) if f"call {i}" in note], [2, 3])
        self.assertIn("original ask", note)
        self.assertNotIn("8799", note)

    def test_nothing_new_sends_nothing_and_the_refresh_counts_across_messages(self):
        every, whole = bridge._STATE_NOTE_REFRESH_EVERY, bridge._STATE_NOTE_FULL_EVERY
        stored, kinds = [], []
        for i in range(whole + 2):                   # one-round turns
            sent, stored = self.turn(stored + [{"role": "user", "content": f"message {i}"}], lambda r: [VERIFY], 1)
            tail = sent[0][-1]["content"]
            kinds.append("whole" if VERIFY in tail else "brief" if "TASK STATE" in tail else "")
        self.assertEqual([i for i, k in enumerate(kinds) if k == "whole"], [0, whole])
        self.assertEqual([i for i, k in enumerate(kinds) if k == "brief"], list(range(every, whole, every)))

    def test_a_file_from_an_older_version_still_only_adds(self):
        sent1, stored = self.turn([{"role": "user", "content": "first"}], lambda r: [VERIFY, self.PINS], 2)
        bridge._CARRIED_STATE_NOTES.clear()
        path = self.notes_dir / "chat-n.json"
        row = json.loads(path.read_text(encoding="utf-8"))
        for note in row["notes"]:
            del note["parts"]
        path.write_text(json.dumps(row), encoding="utf-8")
        sent2, _ = self.turn(stored + [{"role": "user", "content": "second"}], lambda r: [VERIFY, self.PINS], 1)
        self.assertEqual(sent2[0][:len(sent1[-1])], sent1[-1])
        self.assertIn("8799", sent2[0][-1]["content"])        # unknown what it was told: a whole note

    def test_whatever_happens_the_newest_text_of_every_section_is_in_the_prompt(self):
        rng = random.Random(20261228)
        for _ in range(60):
            conv, notes, before = [{"role": "user", "content": "start"}], bridge._StateNotes("chat-n", carry=True), []
            bridge._CARRIED_STATE_NOTES.clear()
            state, calls = {"plan": 0, "pins": 0, "goal": 0, "skill": 0}, 1
            for r in range(60):
                kept = True
                what = rng.random()
                if r and what < 0.12:               # a new message, maybe after a restart
                    conv = [dict(m) for m in conv] + [{"role": "assistant", "content": "done"},
                                                      {"role": "user", "content": f"message {r}"}]
                    if what < 0.04:
                        bridge._CARRIED_STATE_NOTES.clear()
                    notes = bridge._StateNotes("chat-n", carry=True)
                elif r and what < 0.16 and len(conv) > 8:     # folded, or an old message edited
                    cut, kept = rng.randrange(1, len(conv) - 4), False
                    conv = [{"role": "user", "content": f"summary {r}"}] + conv[cut:]
                elif r:
                    conv, calls = conv + [asst(r), tool(r)], calls + 1
                for key in state:
                    if rng.random() < 0.15:
                        state[key] = rng.randrange(4)         # 0: the section is not there
                sections = [VERIFY] + [t for t in (
                    state["skill"] and f"=== ACTIVE SKILL: s{state['skill']} ===\nrule",
                    state["pins"] and f"=== PINNED FOR THIS SESSION ===\n- fact {state['pins']}",
                    state["plan"] and self.plan(state["plan"]),
                    self.ledger(max(1, calls - 15), calls),
                    state["goal"] and f"=== OBJECTIVE ===\ncurrent task: {state['goal']}") if t]
                out = self.apply(notes, conv, sections, r)
                if kept:
                    self.assertEqual(out[:len(before)], before)       # nothing sent earlier changed
                before = out
                text = "\n".join(str(m["content"]) for m in out)
                for s in sections:
                    if s.startswith("=== RECENT"):
                        continue
                    self.assertIn(s, text)
                    if not s.startswith("=== ACTIVE SKILL"):          # and none after it is older
                        head = s.split("\n")[0]
                        self.assertEqual(text.rfind(head), text.rfind(s))


class CarriedNotesTests(unittest.TestCase):
    """Where earlier reasoning goes back to the model (Qwen4), the previous
    turn's notes stay put when the user sends a new message. When they
    vanished, the prompt changed at the start of the previous task and Qwen4
    re-read 22,204 of 23,392 tokens (~40 s) before replying (2026-12-04).
    The notes live in memory only: the stored chat never gets them."""

    def setUp(self):
        bridge._CARRIED_STATE_NOTES.clear()
        self.addCleanup(bridge._CARRIED_STATE_NOTES.clear)
        self.notes_dir = Path(tempfile.mkdtemp()) / "state_notes"
        self.addCleanup(shutil.rmtree, self.notes_dir.parent, True)
        patcher = bridge_patch("_STATE_NOTES_DIR", self.notes_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def turn(self, chat_id, conv, carry, n_rounds=3, sections=(VERIFY,)):
        """One turn: tool rounds on a reloaded copy of the chat, like the
        bridge does (new message objects every turn). Returns the requests and
        the chat as stored afterwards (no notes in it)."""
        conv = [dict(m) for m in conv]
        notes = bridge._StateNotes(chat_id, carry=carry)
        sent = []
        for r in range(n_rounds):
            if r:
                conv += [asst(len(conv)), tool(len(conv))]
            sent.append(notes.apply(list(conv), HEADER, list(sections), "user", r))
        return sent, conv + [{"role": "assistant", "content": "done"}]

    def test_new_message_only_adds_to_the_prompt(self):
        conv = [{"role": "system", "content": "sys"}, {"role": "user", "content": "first ask"}]
        sent1, stored = self.turn("chat-a", conv, carry=True)
        sent2, _ = self.turn("chat-a", stored + [{"role": "user", "content": "second ask"}], carry=True)
        last1, first2 = sent1[-1], sent2[0]
        self.assertEqual(first2[:len(last1)], last1)
        # The new message still gets a fresh note right after it.
        self.assertEqual(first2[-2]["content"], "second ask")
        self.assertEqual(first2[-1], {"role": "user", "content": HEADER + "\n" + VERIFY})

    def test_stored_chat_never_holds_a_note(self):
        conv = [{"role": "user", "content": "first ask"}]
        _, stored = self.turn("chat-a", conv, carry=True)
        _, stored = self.turn("chat-a", stored + [{"role": "user", "content": "again"}], carry=True)
        self.assertFalse(any(HEADER in str(m.get("content")) for m in stored))

    def test_reasoning_stripping_models_keep_turn_local_notes(self):
        conv = [{"role": "user", "content": "first ask"}]
        _, stored = self.turn("chat-a", conv, carry=False)
        sent2, _ = self.turn("chat-a", stored + [{"role": "user", "content": "second ask"}], carry=False)
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in sent2[0]), 1)
        self.assertEqual(bridge._CARRIED_STATE_NOTES, {})

    def test_notes_stay_with_their_own_chat(self):
        _, stored = self.turn("chat-a", [{"role": "user", "content": "same words"}], carry=True)
        sent_b, _ = self.turn("chat-b", [{"role": "user", "content": "same words"}], carry=True, n_rounds=1)
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in sent_b[0]), 1)
        self.assertIn("chat-a", bridge._CARRIED_STATE_NOTES)

    def test_note_on_a_changed_message_is_dropped_not_moved(self):
        conv = [{"role": "user", "content": "first ask"}]
        sent1, stored = self.turn("chat-a", conv, carry=True, n_rounds=1)
        stored[0] = {"role": "user", "content": "first ask, edited"}
        sent2, _ = self.turn("chat-a", stored + [{"role": "user", "content": "next"}], carry=True, n_rounds=1)
        notes = [i for i, m in enumerate(sent2[0]) if HEADER in str(m.get("content"))]
        self.assertEqual(notes, [len(sent2[0]) - 1])

    def restart(self):
        bridge._CARRIED_STATE_NOTES.clear()

    def test_a_restart_keeps_the_prompt(self):
        # The notes are memory and a file: after an app restart the next
        # message still only adds to the prompt, so a chat whose model memory
        # was loaded back from disk (kv_disk) is not read again.
        conv = [{"role": "system", "content": "sys"}, {"role": "user", "content": "first ask"}]
        sent1, stored = self.turn("chat-a", conv, carry=True)
        self.restart()
        sent2, _ = self.turn("chat-a", stored + [{"role": "user", "content": "second ask"}], carry=True)
        self.assertEqual(sent2[0][:len(sent1[-1])], sent1[-1])

    def test_the_file_is_written_only_when_the_notes_change(self):
        writes = []
        real = token_budget._write_saved_state_notes
        with bridge_patch("_write_saved_state_notes",
                          lambda cid, recs: (writes.append(len(recs)), real(cid, recs))):
            self.turn("chat-a", [{"role": "user", "content": "first ask"}], carry=True, n_rounds=4)
        self.assertEqual(writes, [1])
        saved = json.loads((self.notes_dir / "chat-a.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["chat_id"], "chat-a")
        self.assertEqual(saved["notes"][0]["body"], HEADER + "\n" + VERIFY)

    def test_reasoning_stripping_models_write_no_file(self):
        self.turn("chat-a", [{"role": "user", "content": "first ask"}], carry=False)
        self.assertFalse(self.notes_dir.exists() and any(self.notes_dir.iterdir()))

    def test_a_damaged_or_foreign_file_is_ignored(self):
        self.notes_dir.mkdir(parents=True)
        (self.notes_dir / "chat-a.json").write_text("{ half written", encoding="utf-8")
        (self.notes_dir / "chat-b.json").write_text(json.dumps(
            {"chat_id": "chat-z", "notes": [{"body": "x", "kind": "after", "role": "user",
                                             "full": True, "digest": "d", "nth": 0}]}), encoding="utf-8")
        for cid in ("chat-a", "chat-b"):
            sent, _ = self.turn(cid, [{"role": "user", "content": "first ask"}], carry=True, n_rounds=1)
            self.assertEqual(sum(HEADER in str(m.get("content")) for m in sent[0]), 1)

    def test_a_deleted_chat_loses_its_notes(self):
        self.turn("chat-a", [{"role": "user", "content": "first ask"}], carry=True, n_rounds=1)
        self.assertTrue((self.notes_dir / "chat-a.json").exists())
        token_budget._forget_state_notes("chat-a")
        self.assertFalse((self.notes_dir / "chat-a.json").exists())
        self.assertNotIn("chat-a", bridge._CARRIED_STATE_NOTES)

    def test_repeated_words_keep_each_note_on_its_own_message(self):
        conv = [{"role": "user", "content": "continue"}]
        _, stored = self.turn("chat-a", conv, carry=True, n_rounds=1)
        sent2, stored = self.turn("chat-a", stored + [{"role": "user", "content": "continue"}],
                                  carry=True, n_rounds=1)
        sent3, _ = self.turn("chat-a", stored + [{"role": "user", "content": "continue"}],
                             carry=True, n_rounds=1)
        self.assertEqual(sent3[0][:len(sent2[0])], sent2[0])
        self.assertEqual(sum(HEADER in str(m.get("content")) for m in sent3[0]), 3)


if __name__ == "__main__":
    unittest.main()
