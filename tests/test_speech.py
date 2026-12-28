# SPDX-License-Identifier: AGPL-3.0-only
"""Dictation: the model is in memory only while a microphone is on, the page cuts the
sound at the pauses without losing words, and nothing that was said is kept."""
import hashlib
import io
import json
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import bridge
import speech_worker
from accuretta.runtime import speech
from accuretta.server import http_handler

ROOT = bridge.ROOT
read = lambda path: (ROOT / path).read_text(encoding="utf-8").replace("\r\n", "\n")
PAGE = read("web/ui/ui-speech.js")
ONE, TWO = "a" * 16, "b" * 16

# A helper without a model: says how much sound it got, and ends or fails when told to.
STAND_IN = """
import json, os, struct, sys
say = lambda v: print(json.dumps(v), flush=True)
if len(sys.argv) > 1: say({"error": sys.argv[1]}); raise SystemExit(1)
say({"ready": True})
while head := sys.stdin.buffer.read(4):
    sound = sys.stdin.buffer.read(struct.unpack("<I", head)[0])
    if sound.startswith(b"end!"): os._exit(3)
    say({"error": "no"} if sound.startswith(b"fail") else {"text": f"{len(sound)} {os.getpid()}"})
"""


def until(true, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if true():
            return True
        time.sleep(.02)
    return False


class TheModelIsOnlyThereWhileSomebodyTalks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.script = Path(folder.name) / "stand_in.py"
        self.script.write_text(STAND_IN, encoding="utf-8")
        self.worker = speech.SpeechWorker([sys.executable, "-u", str(self.script)])
        self.addCleanup(self.worker.quit)

    def test_it_starts_with_the_press_and_ends_with_the_stop(self):
        self.assertFalse(self.worker.alive())
        self.worker.open(ONE)
        proc = self.worker._proc
        self.assertTrue(self.worker.alive())
        size, pid = self.worker.hear(ONE, b"x" * 640).split()
        self.assertEqual((size, int(pid)), ("640", proc.pid))
        self.worker.close(ONE)
        self.assertIsNotNone(proc.poll())
        self.assertFalse(self.worker.alive())

    def test_the_last_microphone_out_ends_it(self):
        self.worker.open(ONE)
        self.worker.open(TWO)
        proc = self.worker._proc
        self.worker.close(ONE)
        self.assertIsNone(proc.poll())
        self.assertEqual(self.worker.hear(TWO, b"xx").split()[1], str(proc.pid))
        self.worker.close(TWO)
        self.assertIsNotNone(proc.poll())

    def test_a_page_that_went_away_does_not_keep_it(self):
        with mock.patch.object(speech, "IDLE_S", .4):
            self.worker.open(ONE)
            proc = self.worker._proc
            self.assertTrue(until(lambda: proc.poll() is not None))
            # The page was only quiet: its next words start it again.
            self.assertEqual(self.worker.hear(ONE, b"xxxx").split()[0], "4")

    def test_sound_is_heard_again_when_the_helper_ended(self):
        first = self.worker.hear(ONE, b"xx").split()[1]
        self.worker._proc.kill()
        self.worker._proc.wait()
        size, second = self.worker.hear(ONE, b"xxxxxx").split()
        self.assertEqual(size, "6")
        self.assertNotEqual(first, second)

    def test_a_failure_says_why_and_leaves_nothing_running(self):
        with self.assertRaisesRegex(RuntimeError, r"^Dictation failed: no\.$"):
            self.worker.hear(ONE, b"fail")
        self.assertFalse(self.worker.alive())
        with self.assertRaisesRegex(RuntimeError, "stopped unexpectedly"):
            self.worker.hear(ONE, b"end!")
        self.assertFalse(self.worker.alive())
        broken = speech.SpeechWorker([sys.executable, "-u", str(self.script), "unsupported processor"])
        with self.assertRaisesRegex(RuntimeError, "unsupported processor"):
            broken.hear(ONE, b"xx")

    def test_it_ends_by_itself_when_the_app_is_gone(self):
        said = []
        speech_worker.serve(lambda pcm: str(len(pcm)), io.BytesIO(struct.pack("<I", 4) + b"abcd" + struct.pack("<I", 9) + b"abc"), said.append)
        self.assertEqual([x["text"] for x in said], ["4"])      # half a piece is not answered

    def test_too_much_sound_at_once_is_refused(self):
        said = []
        speech_worker.serve(lambda pcm: "", io.BytesIO(struct.pack("<I", speech_worker.MAX_BYTES + 2)), said.append)
        self.assertEqual(said, [{"error": "audio is too long"}])


class TheDownload(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "bin" / "speech"
        pack = io.BytesIO()
        with tarfile.open(fileobj=pack, mode="w:gz") as tar:
            for name in ("top/transcribe.dll", "top/ggml.dll", "top/ggml-vulkan.dll", "top/licenses/LICENSE",
                         "top/readme.txt", "top/../../evil.dll", "top/licenses/../../../evil.txt"):
                item = tarfile.TarInfo(name)
                item.size = 4
                tar.addfile(item, io.BytesIO(b"data"))
        files = {"/program": pack.getvalue(), "/model": b"m" * 5000}

        class Files(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(files[self.path])

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        parts = tuple({"what": n, "url": f"http://127.0.0.1:{server.server_port}/{n}", "size": len(files["/" + n]),
                       "sha256": hashlib.sha256(files["/" + n]).hexdigest()} for n in ("program", "model"))
        for name, value in (("SPEECH_DIR", self.home), ("_PARTS", parts), ("_job", {"status": "idle"}), ("_offline_active", False)):
            patch = mock.patch.object(speech, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def install(self):
        code, _ = speech.start_speech_install()
        self.assertEqual(code, 202)
        self.assertTrue(until(lambda: speech.speech_state()["job"]["status"] != "downloading"))
        until(lambda: len(list(self.home.parent.iterdir())) == int(speech.installed()))
        return speech.speech_state()

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_only_what_it_needs_lands_in_its_own_folder(self):
        self.assertFalse(speech.speech_state()["installed"])
        self.assertTrue(self.install()["installed"])
        found = sorted(p.relative_to(self.home.parent).as_posix() for p in self.home.parent.rglob("*") if p.is_file())
        self.assertEqual(found, ["speech/moonshine-streaming-medium-Q8_0.gguf", "speech/program/ggml.dll",
                                 "speech/program/licenses/LICENSE", "speech/program/transcribe.dll"])
        self.assertEqual(speech.start_speech_install()[0], 200)     # nothing to do twice

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_a_changed_file_is_not_installed(self):
        bad = dict(speech._PARTS[1], sha256="0" * 64)
        with mock.patch.object(speech, "_PARTS", (speech._PARTS[0], bad)):
            state = self.install()
        self.assertFalse(state["installed"])
        self.assertEqual(state["job"]["error"], "The downloaded file failed verification.")
        self.assertEqual(list(self.home.parent.iterdir()), [])

    def test_offline_mode_downloads_nothing(self):
        with mock.patch.object(speech, "_offline_active", True):
            self.assertEqual(speech.start_speech_install()[0], 409)

    def test_the_real_files_are_fixed_versions(self):
        text = read("accuretta/runtime/speech.py")
        self.assertIn("/releases/download/v0.6.0/", text)
        self.assertRegex(text, r"/resolve/\"\s+\"[0-9a-f]{40}/moonshine")
        self.assertEqual(len(re.findall(r'"sha256": "[0-9a-f]{64}"', text)), 2)


class NothingIsKept(unittest.TestCase):
    def test_no_sound_or_text_is_written_or_printed(self):
        worker = read("speech_worker.py")
        self.assertNotIn("open(", worker.replace("open_model(", "").replace("fdopen(", "").replace("transcribe_open(", ""))
        serving = read("accuretta/server/http_handler.py").split("def _handle_speech(self):")[1].split("def _handle_api_get")[0]
        running = read("accuretta/runtime/speech.py").split("class SpeechWorker:")[1]
        for text in (serving, running, PAGE):
            self.assertNotRegex(text, r"\bprint\(|console\.|save_json|write_text|write_bytes")
        # Only a chat's own draft goes into the browser's storage, as with typed words.
        self.assertEqual(sorted(re.findall(r"localStorage\.setItem\(([^,]+),", PAGE)), ['"accuretta:draft:" + t.chat', "ALLOWED"])

    def test_the_page_and_its_recorder_are_served(self):
        for name in ("web/ui/ui-speech.js", "web/js/speech-worklet.js"):
            self.assertIn(name, http_handler.STATIC_WHITELIST)
        self.assertRegex(read("index.html"), r'<button type="button" id="btn-mic" hidden>')


class TheAppWindow(unittest.TestCase):
    def test_only_the_apps_own_page_and_only_the_microphone(self):
        import accuretta_app as app
        api = app.DesktopWindowApi()
        own = f"http://127.0.0.1:{app.PORT}/"
        self.assertFalse(app._microphone_answer(api, "Microphone", own))
        api.allow_microphone()
        self.assertTrue(app._microphone_answer(api, "Microphone", own))
        for kind, address in (("Camera", own), ("Microphone", "https://example.com/"), ("Microphone", "null"),
                              ("Microphone", own + "evil"), ("Microphone", f"http://127.0.0.1:{app.PORT}0/")):
            self.assertFalse(app._microphone_answer(api, kind, address), (kind, address))


@unittest.skipUnless(shutil.which("node"), "needs Node")
class TheSoundInThePage(unittest.TestCase):
    def run_js(self, code):
        script = "globalThis.window = globalThis;\n" + PAGE + """
const { makeResampler, makeCutter, agreed, RATE } = window.Acc.speechParts;
// Speech as far as the cutter is concerned: a loud tone. [seconds, loudness] after each other.
const sound = (...parts) => { const out = []; for (const [s, loud] of parts) for (let i = 0; i < s * RATE; i++) out.push(loud * Math.sin(i * .3)); return Float32Array.from(out); };
const cut = (all, options) => { const c = makeCutter(options), out = []; for (let i = 0; i < all.length; i += 341) out.push(...c.add(all.subarray(i, i + 341))); const last = c.end(); return [out, last].map(x => [].concat(x || []).map(p => [+(p.at / RATE).toFixed(2), +(p.pcm.length / RATE).toFixed(2)])); };
const say = (v) => console.log(JSON.stringify(v));
""" + code
        out = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-800:])
        return json.loads(out.stdout)

    def test_it_cuts_at_the_pauses_and_keeps_every_word(self):
        done, last = self.run_js("say(cut(sound([1, 0], [3, .2], [1.5, 0], [2, .2])))")
        self.assertEqual(len(done), 1)
        (at, long), (at2, long2) = done[0], last[0]
        self.assertTrue(.6 <= at <= 1 and 4 <= at + long <= 4.4, (at, long))        # words at 1 to 4
        self.assertTrue(5.1 <= at2 <= 5.5 and 7.4 <= at2 + long2 <= 7.5, (at2, long2))  # and 5.5 to 7.5

    def test_quiet_and_clicks_are_not_sent(self):
        self.assertEqual(self.run_js("say(cut(sound([4, 0], [.06, .3], [4, 0])))"), [[], []])
        self.assertEqual(self.run_js("say(cut(sound([8, .003])))"), [[], []])

    def test_talking_on_is_cut_without_a_gap(self):
        done, last = self.run_js("say(cut(sound([9, .2], [.2, .02], [30, .2])))")
        pieces = done + last
        self.assertGreaterEqual(len(pieces), 3)
        for (a, n), (b, _) in zip(pieces, pieces[1:]):
            self.assertAlmostEqual(a + n, b, delta=.021)
        self.assertLessEqual(max(n for _, n in pieces), 15.1)
        self.assertAlmostEqual(pieces[0][0] + pieces[0][1], 9.1, delta=.15)         # at the short pause

    def test_words_changed_by_hand_are_not_heard_again(self):
        self.assertEqual(self.run_js("""const c = makeCutter(); c.add(sound([4, .2])); c.skipTo(2 * RATE); const p = c.end(); say([p.at / RATE, p.pcm.length / RATE])"""), [2, 2])

    def test_every_browsers_rate_becomes_the_models(self):
        for rate in (16000, 44100, 48000):
            n, voice, hiss = self.run_js(f"""
const loud = (hz) => {{ const f = makeResampler({rate}), out = []; for (let k = 0; k < 40; k++) out.push(...f(Float32Array.from({{ length: 1024 }}, (_, i) => Math.sin(2 * Math.PI * hz * (k * 1024 + i) / {rate})))); const mid = out.slice(500, -500); return [out.length, Math.sqrt(mid.reduce((s, x) => s + x * x, 0) / mid.length)]; }};
say([loud(1000)[0], loud(1000)[1], loud(7900 < {rate} / 2 && {rate} > 16000 ? 12000 : 1000)[1]])""")
            self.assertAlmostEqual(n, 40 * 1024 * 16000 / rate, delta=40)
            self.assertAlmostEqual(voice, .707, delta=.03)
            if rate > 16000:
                self.assertLess(hiss, .02)      # folded back it would be a 4 kHz whistle

    def test_only_words_two_readings_agree_on_are_shown(self):
        show = lambda before, now, shown: " ".join(self.run_js(f"say(agreed({json.dumps(before.split())}, {json.dumps(now.split())}, {shown}))"))
        self.assertEqual(show("", "I thought this was a good idea.", 0), "")
        self.assertEqual(show("I thought this was a good idea.", "I thought this was brought in", 0), "I thought this was")
        self.assertEqual(show("mail again.", "Mail again, and", 0), "Mail again,")
        self.assertEqual(show("tell me which side", "tell me which site leaked", 4), "tell me which site")  # corrected, not taken away


# A phone just real enough for the button: sound systems that may be stuck, one recorder, one bridge.
PHONE = """
const wait = ms => new Promise(r => setTimeout(r, ms)), on = {}, input = { value: "", placeholder: "Ask", selectionStart: 0, scrollHeight: 0, addEventListener() {}, dispatchEvent() {}, setSelectionRange() {} };
const button = { dataset: {}, hidden: true, addEventListener: (n, f) => { button["on" + n] = f; }, setAttribute() {}, querySelectorAll: () => [] };
const P = { reports: [], silent: () => false, made: 0, mics: 0, dead: () => false, says: "interrupted", hear: async () => ({ text: "words" }), sent: [], said: [], stopped: 0 };
globalThis.document = { hidden: false, addEventListener: (n, f) => { on[n] = f; }, activeElement: null };
globalThis.addEventListener = () => {}; globalThis.Event = class {}; globalThis.matchMedia = () => ({ matches: true });
globalThis.localStorage = { getItem() {}, setItem() {} };
const later = (ms) => new Promise(r => setTimeout(r, ms));
globalThis.AudioContext = class {
  constructor() { this.n = ++P.made; this.sampleRate = 16000; this.stuck = P.dead(this.n); this.audioWorklet = { addModule: async () => {} }; this.destination = {}; }
  get state() { return this.stuck ? P.says : "running"; }
  resume() { return this.stuck ? new Promise(() => {}) : Promise.resolve(); }
  suspend() { return this.stuck ? new Promise(() => {}) : Promise.resolve(); }
  close() { this.closed = true; return new Promise(() => {}); }
  createMediaStreamSource() { return { connect: (tap) => { if (!this.stuck) (async () => { for (let k = 0; !this.closed; k++) { await later(5); tap.port.onmessage?.({ data: Float32Array.from({ length: 1024 }, (_, i) => P.silent() ? 0 : .2 * Math.sin(i * .3)) }); } })(); } }; }
};
globalThis.AudioWorkletNode = class { constructor() { this.port = {}; } connect() {} };
Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: { getUserMedia: async () => { P.mics++; const track = { stop: () => { P.stopped++; }, addEventListener() {}, muted: false }; return { getTracks: () => [track], getAudioTracks: () => [track] }; } } } });
globalThis.fetch = async (path, options = {}) => {
  const what = path.split("/").pop();
  if (what === "speech") return { ok: true, json: async () => ({ supported: true, installed: true, job: {} }) };
  if (what === "close") P.sent.push(JSON.parse(options.body));
  if (what === "client-error") P.reports.push(JSON.parse(options.body));
  if (what !== "hear") return { ok: true, json: async () => ({}) };
  const answer = P.hear(); options.signal.addEventListener("abort", () => answer.stop?.());
  return { ok: true, json: async () => answer };
};
window.Acc.sections["speech"]({ $: s => (s === "#btn-mic" ? button : input), esc: String, state: { chatId: "a" }, toast: m => P.said.push(m) });
const press = () => button.onclick(), steps = (i = -1) => P.sent.at(i).steps.map(s => s.replace(/^\\d+ /, "").replace(/^end, .*/, "end"));
"""


@unittest.skipUnless(shutil.which("node"), "needs Node")
class AfterThePhoneAppWasMinimized(unittest.TestCase):
    """An iPhone shows the microphone as open, and no sound arrives (reported 2026-12-28)."""

    def phone(self, code):
        script = "globalThis.window = globalThis;\n" + PAGE + PHONE.replace("\\\\", "\\") + "(async () => { await wait(20);\n" + code + "\nprocess.exit(0); })();"
        out = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-900:])
        return json.loads(out.stdout)

    def test_a_sound_system_that_never_answers_is_replaced(self):
        for says in ("interrupted", "suspended", "running"):
            with self.subTest(says=says):
                steps, words, hint, mics = self.phone(f"""P.says = "{says}"; P.dead = n => n === 1; await press();
                    await wait(200); const early = input.placeholder; await wait(1600); const during = input.placeholder; await press(); await wait(150);
                    console.log(JSON.stringify([steps(), input.value, [early, during, input.placeholder], P.mics]));""")
                self.assertEqual(steps, ["start", "nothing, " + says, "new sound", "sound", "end"])
                self.assertIn("words", words)
                self.assertEqual(hint, ["Ask", "Listening…", "Ask"])       # not said before it is true
                self.assertEqual(mics, 1)

    def test_when_nothing_helps_it_says_so_and_closes_the_microphone(self):
        steps, said, state, opened, stopped = self.phone("""P.dead = () => true; await press(); await wait(2800);
            console.log(JSON.stringify([steps(), P.said, button.dataset.state, P.mics, P.stopped]));""")
        self.assertEqual([s for s in steps if not s.startswith("no")], ["start", "new sound", "wake", "recorder", "all new", "failed Error", "end"])
        self.assertEqual(said, ["Couldn't start the microphone. Close Accuretta and open it again."])
        self.assertEqual(state, "off")
        self.assertGreaterEqual(stopped, opened)

    def test_a_request_on_a_dead_connection_does_not_hold_up_the_button(self):
        state, during, words, state2 = self.phone("""const never = () => { let stop; const p = new Promise((_, no) => { stop = () => no(new Error("aborted")); }); p.stop = stop; p.catch(() => {}); return p; };
            P.hear = never; await press(); await wait(400); document.hidden = true; on.visibilitychange(); await wait(60);
            const state = button.dataset.state; await wait(1500); P.hear = async () => ({ text: "words" }); document.hidden = false; on.visibilitychange(); await wait(500);
            const during = [button.dataset.state, input.value];
            input.value = ""; P.hear = never; await press(); await wait(400); press(); await wait(1100); await press(); P.hear = async () => ({ text: "again" }); await wait(300); const state2 = button.dataset.state; await wait(300);
            console.log(JSON.stringify([state, during, input.value, state2]));""")
        self.assertEqual(state, "ending")
        self.assertEqual(during, ["off", "words"])     # sent again after coming back, nothing lost
        self.assertEqual(state2, "on")                 # a new press goes before old words
        self.assertIn("again", words)

    def test_a_double_tap_keeps_the_last_words(self):
        self.assertEqual(self.phone("""P.hear = async () => { await wait(150); return { text: "words" }; }; await press(); await wait(400); press(); await wait(20); press(); await wait(600);
            console.log(JSON.stringify([button.dataset.state, input.value, P.mics]));"""), ["off", "words", 1])

    def test_only_a_start_that_went_wrong_is_reported_and_only_in_steps_and_counts(self):
        fine, stuck = self.phone("""await press(); await wait(500); await press(); await wait(150); const fine = P.reports.length;
            input.value = ""; const made = P.made; P.dead = n => n === made + 1; await press(); await wait(1500); await press(); await wait(150);
            console.log(JSON.stringify([fine, P.reports]));""")
        self.assertEqual(fine, 0)
        self.assertEqual(len(stuck), 1)
        self.assertEqual(stuck[0]["type"], "Dictation")
        self.assertIn("nothing, interrupted", stuck[0]["message"])
        self.assertNotIn("words", stuck[0]["message"])

    def test_pure_silence_is_said_instead_of_pretending_to_listen(self):
        said, state, steps = self.phone("""P.silent = () => true; await press(); await wait(8800); const s = button.dataset.state;
            await press(); await wait(150); console.log(JSON.stringify([P.said, s, steps()]));""")
        self.assertEqual(said, ["No sound from the microphone."])
        self.assertEqual(state, "on")
        self.assertEqual([s for s in steps if not s.startswith("no")], ["start", "sound", "all new, empty", "sound", "recorder, empty", "silent", "end"])

    def test_the_notification_sounds_are_let_go_when_the_phone_app_is_minimized(self):
        """One sound system left open while minimized kept every later one from running."""
        cues = (ROOT / "web/js/sound-cues.js").read_text(encoding="utf-8")
        page = (ROOT / "web/ui/ui-notifications.js").read_text(encoding="utf-8")
        script = """globalThis.window = globalThis; const on = {}, open = new Set(); let made = 0;
            const node = () => new Proxy({}, { get: (o, k) => o[k] ??= k === "connect" ? () => {} : { setValueAtTime() {}, exponentialRampToValueAtTime() {}, linearRampToValueAtTime() {} } });
            globalThis.AudioContext = class { constructor() { made++; open.add(this); this.sampleRate = 100; this.state = "running"; this.currentTime = 0; this.destination = {}; }
              createBuffer() { return { getChannelData: () => new Float32Array(200) }; } createBiquadFilter() { return node(); } createDynamicsCompressor() { return node(); }
              createGain() { return node(); } createConvolver() { return node(); } createOscillator() { return Object.assign(node(), { start() {}, stop() {} }); }
              resume() { return Promise.resolve(); } close() { open.delete(this); return new Promise(() => {}); } };
            globalThis.document = { hidden: false, addEventListener: (n, f) => { on[n] = f; } };
            """ + cues + page + """
            const say = []; Acc.sections["notifications"]({ isMobile: () => true, state: { settings: {} } });
            const tap = (mic) => on.pointerdown({ target: { closest: () => mic } });
            tap(true); say.push(made); tap(false); tap(false); say.push(made, open.size);
            document.hidden = true; on.visibilitychange(); say.push(open.size); document.hidden = false; tap(false); say.push(open.size);
            AccurettaSound.hold(true); tap(false); AccurettaSound.play("done"); say.push(open.size); AccurettaSound.hold(false); tap(false); say.push(open.size);
            console.log(JSON.stringify(say));"""
        out = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-900:])
        self.assertEqual(json.loads(out.stdout), [0, 1, 1, 0, 1, 0, 1])

    def test_nothing_waits_for_an_answer_that_may_never_come(self):
        self.assertNotRegex(PAGE, r"await\s+[\w.]*(resume|close|suspend)\??\.?\(")

    def test_how_it_started_is_kept_without_sound_or_words(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(speech, "STARTS_FILE", Path(folder) / "starts.json"):
                for n in range(25):
                    speech.note_start([f"{n} start", "9 new sound", 5, "<b>x</b>", "x" * 90], phone=True)
                speech.note_start("not a list", phone=True)
                kept = json.loads(speech.STARTS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(kept), 20)
        self.assertEqual(kept[-1]["steps"], ["24 start", "9 new sound"])


class TheWording(unittest.TestCase):
    def test_the_window_uses_standard_wording(self):
        for text in ("Allow microphone access?", "Install dictation", "Audio is processed on ${where} and is not saved.",
                     "Download size: ${esc(size)} MB. Supported language: English."):
            self.assertIn(text, PAGE)

    def test_a_phone_keeps_the_models_name(self):
        phone = read("web/css/phone.css")
        self.assertIn("#app .composer .model-pill > .model-pill-caret { display: none; }", phone)
        self.assertIn('document.getElementById("btn-mic") || document.getElementById("wb-act")', read("web/ui/ui-render-helpers.js"))


if __name__ == "__main__":
    unittest.main()
