/* SPDX-License-Identifier: AGPL-3.0-only */
/* The microphone in the message box: talk instead of typing.
   It records from the press on, while the bridge loads the model
   (accuretta/runtime/speech.py), so the first words are never lost. The sound is
   cut at the pauses and every piece is read whole; the piece still being spoken is
   read again every moment, so the words appear while you talk. When it stops, the
   bridge ends the model's process. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
(() => {
  const RATE = 16000, FRAME = 320, SECOND = RATE / FRAME;   // looked at 20 ms at a time

  /* The browser's rate (44,100 or 48,000 a second) to the model's 16,000,
     with everything above 7 kHz taken out first so it can't fold back as noise. */
  function makeResampler(from) {
    if (from === RATE) return (sound) => sound;
    const step = from / RATE, reach = Math.ceil(12 * Math.max(1, step)), cut = Math.min(1, 14000 / from);
    const weight = (x) => {
      if (Math.abs(x) >= reach) return 0;
      const p = Math.PI * cut * x;
      return cut * (x ? Math.sin(p) / p : 1) * (.54 + .46 * Math.cos(Math.PI * x / reach));
    };
    let kept = new Float32Array(reach), next = reach;       // next: where the coming sample lies in it
    return (sound) => {
      const all = new Float32Array(kept.length + sound.length);
      all.set(kept); all.set(sound, kept.length);
      const out = [];
      for (; next + reach < all.length; next += step) {
        let sum = 0;
        for (let i = Math.ceil(next - reach); i <= next + reach; i++) sum += all[i] * weight(i - next);
        out.push(sum);
      }
      const drop = Math.max(0, Math.floor(next) - reach);
      kept = all.slice(drop); next -= drop;
      return Float32Array.from(out);
    };
  }

  /* Cuts the sound into pieces at the pauses. A piece ends after one second of
     quiet, after half a second once it is 6 seconds long, and at the quietest
     spot near its end when somebody talks on for 15. Quiet is not sent at all. */
  function makeCutter({ longest = 15, long = 6 } = {}) {
    let sound = new Int16Array(RATE * 20), have = 0;        // the piece so far
    let start = 0;                                          // where it lies in the whole recording
    let loud = [], voiced = 0, hush = 0, floor = .002;
    const lead = 15;                                        // 300 ms kept before the first word

    const drop = (frames) => {
      const n = Math.min(frames * FRAME, have);
      sound.copyWithin(0, n, have);
      have -= n; start += n; loud.splice(0, frames);
    };
    const take = (frames) => {
      const piece = { at: start, pcm: sound.slice(0, Math.min(frames * FRAME, have)) };
      drop(frames);
      voiced = 0; hush = 0;
      return piece;
    };
    const speaks = () => voiced >= 6;

    function add(samples) {
      const done = [];
      if (have + samples.length > sound.length) {
        const more = new Int16Array(2 * (have + samples.length));
        more.set(sound.subarray(0, have)); sound = more;
      }
      for (let i = 0; i < samples.length; i++) sound[have + i] = Math.max(-1, Math.min(1, samples[i])) * 32767;
      have += samples.length;
      while ((loud.length + 1) * FRAME <= have) {
        let sum = 0;
        for (let i = loud.length * FRAME, end = i + FRAME; i < end; i++) sum += sound[i] * sound[i];
        const e = Math.sqrt(sum / FRAME) / 32767;
        loud.push(e);
        // The room's own noise: found fast when it is quiet, forgotten slowly.
        floor = e < floor ? .7 * floor + .3 * e : Math.min(.02, Math.max(floor, .0002) * 1.003);
        if (e > Math.max(.004, 3 * floor)) { voiced++; hush = 0; } else hush++;
        if (!speaks()) {
          if (hush > lead) voiced = 0;                      // a click, not a word
          if (!voiced && loud.length > lead) drop(loud.length - lead);
          continue;
        }
        const long_enough = loud.length > long * SECOND;
        if (hush >= SECOND || (long_enough && hush >= SECOND / 2)) done.push(take(loud.length - hush + 10));
        else if (loud.length >= longest * SECOND) {
          let best = 0, least = Infinity;
          for (let k = Math.floor(longest * SECOND * .6); k < loud.length - 4; k++) {
            let around = 0;
            for (let j = k - 4; j <= k + 4; j++) around += loud[j];
            if (around < least) { least = around; best = k; }
          }
          const rest = loud.length - best;
          done.push(take(best));
          voiced = rest;                                    // still in the middle of talking
        }
      }
      return done;
    }
    return {
      add,
      level: (back = 0) => loud[loud.length - 1 - back] || 0,   // so many times 20 ms ago
      quietFor: () => (voiced ? hush / SECOND : Infinity),
      /* What was said since the last cut; null while nobody talks. */
      open: () => (speaks() ? { at: start, pcm: sound.slice(0, Math.max(0, have - Math.max(0, hush - 10) * FRAME)) } : null),
      end: () => (speaks() ? take(loud.length - Math.max(0, hush - 10)) : null),
      /* The words up to here were changed by hand: go on after them. */
      skipTo: (at) => { if (at > start) { const f = Math.min(loud.length, Math.floor((at - start) / FRAME)); drop(f); voiced = Math.min(voiced, loud.length); } },
    };
  }
  /* The model likes to finish a sentence it has only heard half of. While somebody
     talks, only the words that two readings in a row agree on are shown; words that
     already stand there are corrected, never taken away. */
  function agreed(before, now, shown) {
    const bare = (word) => word.toLowerCase().replace(/[^\p{L}\p{N}']/gu, "");
    let same = 0;
    while (same < now.length && same < before.length && bare(now[same]) === bare(before[same])) same++;
    return now.slice(0, Math.max(same, Math.min(shown, now.length)));
  }
  window.Acc.speechParts = { makeResampler, makeCutter, agreed, RATE };
})();

window.Acc.sections["speech"] = ({ $, esc, state, toast }) => {
  const button = $("#btn-mic"), input = $("#composer-input");
  if (!button || !input) return;
  const { makeResampler, makeCutter, agreed, RATE } = window.Acc.speechParts;
  const ALLOWED = "accuretta:microphone";
  const STOP_AFTER_QUIET = 60;                              // seconds: a forgotten microphone turns itself off
  const inAppWindow = () => !!window.pywebview;
  const post = (path, body, more = {}) => fetch("/api/speech/" + path, { method: "POST", ...more, body: body ?? "{}",
    headers: { "Content-Type": "application/json", ...(more.headers || {}) } });

  const LISTENING = "Listening…", PHONE = matchMedia("(pointer: coarse)").matches;
  const wait = (ms) => new Promise(r => setTimeout(r, ms));
  let info = null, talk = null, sheet = null, hint = "";

  // ---- what the bridge has
  async function ask() {
    try {
      const reply = await fetch("/api/speech");
      if (reply.ok) info = await reply.json();
    } catch (_) {}
    button.hidden = !info?.supported;
    return info;
  }

  // ---- the words in the box
  /* Written where the caret was; the rest of the text stays around them. */
  function show(t) {
    const words = [t.words, t.newest].filter(Boolean).join(" ");
    const glue = words && t.before && !/\s$/.test(t.before) ? " " : "";
    const after = words && t.after && !/^[\s.,;:!?)]/.test(t.after) ? " " : "";
    const text = t.before + glue + words + after + t.after;
    if (state.chatId !== t.chat) {                          // another chat is open: it goes to that chat's draft
      if (t.chat) localStorage.setItem("accuretta:draft:" + t.chat, text);
      return;
    }
    if (input.value === text) return;
    input.value = text;
    const caret = (t.before + glue + words).length;
    try { input.setSelectionRange(caret, caret); } catch (_) {}
    t.own = true;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    t.own = false;
    if (caret === text.length) input.scrollTop = input.scrollHeight;
  }
  input.addEventListener("input", () => {
    const t = talk;
    if (!t || t.own) return;
    // Typed in between: what stands there is yours now, the next words follow the caret.
    const at = input.selectionStart ?? input.value.length;
    t.before = input.value.slice(0, at); t.after = input.value.slice(at);
    t.words = ""; forget(t); t.turn++;
    t.cutter.skipTo(t.shownTo);
    t.waiting = t.waiting.map(p => (t.shownTo > p.at ? { at: t.shownTo, pcm: p.pcm.subarray(t.shownTo - p.at) } : p))
      .filter(p => p.pcm.length > RATE / 5);
  });

  // ---- pieces to the bridge, one at a time
  const forget = (t) => { t.newest = ""; t.guess = []; t.shown = 0; };
  /* A phone that had the app minimized comes back with a dead connection: a request on
     it hangs. So every request has a time limit and is sent again; the sound is still here.
     A reading of words still being spoken isn't worth that, the next one brings them. */
  const requests = new Set();
  async function hear(t, piece, live) {
    for (let tries = 0; ; tries++) {
      const request = new AbortController(), limit = setTimeout(() => request.abort(), live ? 5000 : 10000);
      requests.add(request);
      try {
        const reply = await post("hear", piece.pcm, { signal: request.signal,
          headers: { "Content-Type": "application/octet-stream", "X-Speech-Page": t.id } });
        const said = await reply.json();
        if (reply.ok) return String(said.text || "").trim();
        throw Object.assign(new Error(said.error || "Dictation failed."), { final: true });
      } catch (error) {
        if (error.final) throw error;
        if (live || t.dropped) return null;
        if (tries >= 4) throw new Error("Couldn't connect to Accuretta.");
      } finally { clearTimeout(limit); requests.delete(request); }
      await wait(300 * (tries + 1));
    }
  }
  async function work(t) {
    if (t.busy) return t.busy;
    return (t.busy = (async () => {
      await null;                                           // so t.busy is set before it is cleared again
      try {
        while (!t.failed) {
          const ready = t.waiting.shift();
          let piece = ready;
          if (!piece) {
            // The piece still being spoken: again when there is something new, and
            // never for more than a third of the time, so the chat model keeps its processor.
            if (t.ending || performance.now() < t.again) break;
            piece = t.cutter.open();
            if (!piece) break;
            const fresh = piece.at + piece.pcm.length - t.heardTo;
            if (t.cutter.quietFor() > .35) {                // a pause: what was heard stands
              if (fresh <= 0 && t.shown === t.guess.length) break;
              if (fresh <= 0) { t.shown = t.guess.length; t.newest = t.guess.join(" "); show(t); break; }
            } else if (fresh < RATE * .4) break;
          }
          const turn = t.turn, began = performance.now();
          t.sent++;
          const text = await hear(t, piece, !ready);
          if (text !== null) t.answered++;
          const took = performance.now() - began;
          t.again = performance.now() + Math.max(350, Math.min(2 * took, 2000));
          if (t.dropped) break;
          if (turn !== t.turn || text === null) continue;                    // typed in the meantime
          const end = piece.at + piece.pcm.length;
          if (ready) { t.words = [t.words, text].filter(Boolean).join(" "); forget(t); t.shownTo = end; }
          else {
            const now = text.split(/\s+/).filter(Boolean), sure = agreed(t.guess, now, t.shown);
            t.guess = now; t.shown = sure.length; t.shownTo = t.heardTo;
            // Its end isn't known yet, so neither is the full stop.
            t.newest = sure.join(" ").replace(sure.length < now.length ? /[.,;:!?…]+$/ : /$^/, "");
          }
          t.heardTo = end;
          show(t);
        }
      } catch (error) {
        t.failed = true;
        toast(error.message, "err");
        stop();
      } finally { t.busy = null; }
    })());
  }

  // ---- the button
  function paint(mode) {
    button.dataset.state = mode;
    button.setAttribute("aria-pressed", String(mode === "on"));
    button.title = mode === "on" ? "Stop dictation (Esc)" : "Dictate";
    button.setAttribute("aria-label", mode === "on" ? "Stop dictation" : "Dictate");
  }
  function drawLevel(t) {
    // The newest on the right; the others show what it was a moment before.
    button.querySelectorAll(".mic-bars b").forEach((bar, i) => {
      const loud = Math.min(1, Math.max(0, (Math.log10(t.cutter.level((3 - i) * 4) + 1e-5) + 2.3) / 1.7));
      bar.style.transform = `scaleY(${(.2 + .8 * loud * loud).toFixed(2)})`;
    });
  }

  function refused(error) {
    const name = error?.name;
    if (name === "NotFoundError") return "No microphone found.";
    if (name === "NotReadableError") return "The microphone is in use by another app.";
    if (name !== "NotAllowedError" && name !== "SecurityError") return "Couldn't start the microphone.";
    return inAppWindow()
      ? "Microphone access is turned off in Windows. Turn it on in Settings > Privacy & security > Microphone."
      : "Microphone access is blocked. Allow it in your browser settings.";
  }

  function start() {
    if (!navigator.mediaDevices?.getUserMedia) {
      toast("Microphone access requires HTTPS. Open Accuretta from its Tailscale address.", "warn", 8000);
      return;
    }
    const at = document.activeElement === input || input.selectionStart ? input.selectionStart : input.value.length;
    const t = talk = {
      id: Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, "0")).join(""),
      chat: state.chatId, before: input.value.slice(0, at), after: input.value.slice(at), words: "", newest: "",
      cutter: makeCutter(), waiting: [], shownTo: 0, heardTo: 0, guess: [], shown: 0, turn: 0, again: 0, busy: null,
      began: performance.now(), voiceAt: performance.now(), blocks: 0, sent: 0, answered: 0, sounding: false, steps: [],
    };
    paint("on");
    if (PHONE) window.AccurettaSound?.hold(true);
    t.sound = newSound();                                   // inside the tap, or an iPhone keeps it silent
    post("open", JSON.stringify({ page: t.id })).catch(() => {});         // loads while you start talking
    capture(t).catch((error) => {
      if (talk !== t || t.ending) return;
      note(t, "failed " + (error?.name || "Error"));
      toast(error?.plain ? error.message : refused(error), "err", 8000);
      stop();
    });
  }

  // ---- the microphone
  /* What happened at the start, for finding faults on a phone nobody can look into:
     times and names of steps, never sound or words. */
  const note = (t, step) => { if (t.steps.length < 30) t.steps.push(`${Math.round(performance.now() - t.began)} ${step}`); };
  /* A phone whose microphone needed repairing, or that got no text at all, says how it went in the
     error log on the PC. Steps and counts only. */
  const report = (t) => {
    if (!PHONE || (t.answered && !t.steps.some(s => / (nothing|failed|all new)/.test(s)))) return;
    const steps = t.steps.join(" | ");
    fetch("/api/client-error", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type: "Dictation", location: "phone " + t.id.slice(0, 4), message: steps, trace: steps }) }).catch(() => {});
  };
  const newSound = () => {
    const sound = new (window.AudioContext || window.webkitAudioContext)();
    Promise.resolve(sound.resume?.()).catch(() => {});      // never waited for: an iPhone may not answer
    return sound;
  };
  const letGo = (t) => {
    t.stream?.getTracks().forEach(track => track.stop());
    Promise.resolve(t.sound?.close?.()).catch(() => {});
  };
  async function openMicrophone(t) {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } })
      .catch((error) => { throw Object.assign(new Error(error?.message), { name: error?.name, refused: true }); });
    if (t.ending) { stream.getTracks().forEach(track => track.stop()); return; }
    t.stream = stream;
    stream.getAudioTracks()[0].addEventListener("ended", () => { if (t.stream === stream) { note(t, "ended"); stop(); } });
  }
  async function connect(t) {
    const { sound, stream } = t;
    await Promise.race([sound.audioWorklet.addModule("/web/js/speech-worklet.js?v=1"), wait(1500)]);
    if (t.ending || sound !== t.sound) return;
    const toRate = makeResampler(sound.sampleRate);
    const tap = new AudioWorkletNode(sound, "accuretta-microphone", { numberOfOutputs: 1 });
    tap.port.onmessage = ({ data }) => { if (!t.ending && sound === t.sound) listen(t, data, toRate); };
    sound.createMediaStreamSource(stream).connect(tap);
    tap.connect(sound.destination);                         // silent; without it Safari doesn't run the tap
  }
  /* Without the sound system: the browser's own recorder, decoded again with what is
     new about every 0.8 seconds. Slower to show words, but it only needs the microphone. */
  function record(t) {
    const kind = ["audio/webm;codecs=opus", "audio/mp4"].find(k => window.MediaRecorder?.isTypeSupported(k));
    if (!kind) throw new Error();
    const recorder = t.recorder = new MediaRecorder(t.stream, { mimeType: kind }), parts = [];
    let had = 0, turn = Promise.resolve();
    recorder.ondataavailable = ({ data }) => {
      if (data.size) parts.push(data);
      turn = turn.then(async () => {
        if (!parts.length || t.done || recorder !== t.recorder) return;
        const whole = await new Blob(parts, { type: kind }).arrayBuffer();
        const sound = (await new OfflineAudioContext(1, 1, RATE).decodeAudioData(whole)).getChannelData(0);   // comes out in the model's rate
        const fresh = sound.slice(had);
        had = Math.max(had, sound.length);
        if (fresh.length) listen(t, fresh, x => x, true);
      }).catch(() => {});                                   // half a packet: the next one completes it
    };
    t.recorded = () => new Promise((done) => {              // the last words, when it stops
      if (recorder.state === "inactive") return done();
      recorder.onstop = () => turn.then(done);
      recorder.stop();
      setTimeout(done, 1500);
    });
    recorder.start(800);
  }
  function listen(t, data, toRate, recorded) {
    if (t.done || (t.ending && !recorded)) return;
    // Said only once it is true: words before this moment would be lost.
    if (!t.blocks++ && input.placeholder !== LISTENING) { hint = input.placeholder; input.placeholder = LISTENING; }
    if (!t.sounding) t.sounding = data.some(x => x !== 0);
    t.waiting.push(...t.cutter.add(toRate(data)));
    if (t.ending) return;                                   // the recorder's last words: stop() sends them
    drawLevel(t);
    const now = performance.now();
    if (t.cutter.quietFor() < 1) t.voiceAt = now;
    if (state.chatId !== t.chat || now - t.voiceAt > STOP_AFTER_QUIET * 1000) return stop();
    work(t);
  }
  /* An iPhone that had the app minimized can hand over a sound system that says it
     runs and delivers nothing (WebKit bugs 263627, 276687, 281566), or a microphone
     that is silent for good. So nobody is taken at their word: what counts is sound
     arriving, and when none does, more and more is started anew. */
  async function capture(t) {
    if (inAppWindow()) await window.pywebview.api?.allow_microphone?.();
    const arrives = async (ms) => {
      const before = t.blocks, began = performance.now();
      while (!t.ending && t.blocks === before) {
        const waited = performance.now() - began;
        if (waited > ms || (waited > 400 && !t.recorder && t.sound.state !== "running")) break;
        await wait(40);
      }
      return t.ending || t.blocks > before;
    };
    const anew = () => { const old = t.sound; t.sound = newSound(); Promise.resolve(old.close?.()).catch(() => {}); };
    const allNew = async () => {
      if (t.recorder) { t.recorder.onstop = null; t.recorder.stop(); t.recorder = null; }
      if (navigator.audioSession) navigator.audioSession.type = "play-and-record";
      const old = t.stream; t.stream = null;
      old?.getTracks().forEach(track => track.stop());
      await openMicrophone(t);
      if (!t.ending) { anew(); await connect(t); }
    };
    const ways = [
      ["start", async () => { await openMicrophone(t); if (!t.ending) await connect(t); }, 900],
      ["new sound", async () => { anew(); await connect(t); }, 900],       // made while the microphone is open
      ["wake", async () => { await Promise.race([t.sound.suspend(), wait(250)]); Promise.resolve(t.sound.resume()).catch(() => {}); }, 700],
      ["recorder", async () => record(t), 2500],
      ["all new", allNew, 1500],
    ];
    const go = async ([name, way, patience]) => {
      note(t, name);
      try { await way(); } catch (error) { if (error.refused) throw error; note(t, "no " + (error.name || "")); }
      if (await arrives(patience)) { note(t, "sound"); return true; }
      note(t, "nothing, " + t.sound.state);
      return false;
    };
    let works = false;
    for (const way of ways) if (!t.ending && (works = await go(way))) break;
    if (t.ending) return;
    if (!works) throw Object.assign(new Error("Couldn't start the microphone. Close Accuretta and open it again."), { plain: true });
    // It can also deliver nothing but zeros. A quiet room does too on some phones, so this
    // starts it anew, then without the sound system, and only then says so. It keeps
    // listening; nobody was talking, so nothing is lost.
    const muted = () => t.stream?.getAudioTracks()[0]?.muted;
    const silent = async (ms) => {
      const end = performance.now() + ms;
      while (!t.ending && !t.sounding && performance.now() < end) await wait(80);
      return !t.ending && !t.sounding;
    };
    if (!await silent(2500)) return;
    await go([muted() ? "all new, muted" : "all new, empty", allNew, 1500]);
    if (!await silent(2000)) return;
    await go([muted() ? "recorder, muted" : "recorder, empty", async () => {
      const old = t.sound;
      t.sound = { state: "off" };                           // its zeros don't count any more
      Promise.resolve(old.close?.()).catch(() => {});
      record(t);
    }, 2500]);
    if (await silent(2500)) { note(t, "silent"); toast("No sound from the microphone.", "err", 8000); }
  }

  /* Ends the recording, waits for the last words (well under a second) and lets the model go. */
  function stop() {
    const t = talk;
    if (!t) return Promise.resolve();
    if (t.ending) return t.ending;
    return (t.ending = (async () => {
      paint("ending");
      t.stoppedAt = performance.now();
      await t.recorded?.();
      t.done = true;
      const last = t.cutter.end();
      if (last) t.waiting.push(last);
      letGo(t);
      if (navigator.audioSession?.type === "play-and-record") navigator.audioSession.type = "auto";
      await t.busy;
      if (!t.failed) await work(t);
      note(t, `end, ${t.blocks} blocks, ${t.sounding ? "sound" : "silence"}, ${t.sent} sent, ${t.answered} answered`);
      report(t);
      post("close", JSON.stringify({ page: t.id, steps: t.steps }), { keepalive: true }).catch(() => {});
      if (talk !== t) return;                               // pressed again in the meantime
      talk = null;
      if (PHONE) window.AccurettaSound?.hold(false);
      if (input.placeholder === LISTENING) input.placeholder = hint;
      paint("off");
    })());
  }

  // ---- asking first, in Accuretta's own look
  /* The app's window would ask with a Windows popup that names an address; this asks instead.
     A browser and a phone always ask themselves, so there it only shows for the download. */
  function askFirst(needsDownload) {
    if (sheet) return;
    const here = inAppWindow(), size = info.download_mb;
    const scrim = document.createElement("div"), box = document.createElement("aside");
    scrim.className = "modal-scrim";
    box.className = "modal confirm-modal speech-modal";
    box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true"); box.setAttribute("aria-labelledby", "speech-title");
    const where = here || !matchMedia("(pointer: coarse)").matches ? "this PC" : "your PC";
    box.innerHTML = `
      <div class="modal-head"><h3 id="speech-title">${here ? "Allow microphone access?" : "Install dictation"}</h3>
        <button class="iconbtn" data-act="close" aria-label="Close"><i class="ph ph-x"></i></button></div>
      <div class="modal-body">
        <p>Audio is processed on ${where} and is not saved.</p>
        ${needsDownload ? `<p class="speech-size">Download size: ${esc(size)} MB. Supported language: English.</p>
        <div class="speech-progress" hidden><div class="speech-bar"><span></span></div><p role="status"></p></div>` : ""}
        <div class="confirm-actions"><button class="btn" data-act="close">Cancel</button>
          <button class="btn accent" data-act="go">${here ? (needsDownload ? "Allow and download" : "Allow") : "Download"}</button></div>
      </div>`;
    document.body.append(scrim, box);
    const close = () => {
      if (!sheet) return;
      sheet = null;
      document.removeEventListener("keydown", onKey, true);
      scrim.classList.remove("open"); box.classList.remove("open");
      setTimeout(() => { scrim.remove(); box.remove(); }, 220);
      button.focus?.({ preventScroll: true });
    };
    const onKey = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); } };
    const go = box.querySelector('[data-act="go"]'), progress = box.querySelector(".speech-progress");
    sheet = {
      close,
      draw(job) {
        if (!progress) return;
        const busy = job.status === "downloading";
        box.querySelector(".speech-size").hidden = busy;
        progress.hidden = !busy && job.status !== "failed";
        progress.querySelector(".speech-bar").hidden = !busy;
        progress.querySelector("span").style.width = Math.min(100, 100 * (job.done_mb || 0) / size) + "%";
        progress.querySelector("p").textContent = busy ? `Downloading: ${job.done_mb || 0} of ${size} MB` : (job.error || "");
        go.hidden = busy;
        go.textContent = job.status === "failed" ? "Retry" : go.textContent;
        box.querySelector('.confirm-actions [data-act="close"]').textContent = busy ? "Hide" : "Cancel";
      },
    };
    box.querySelectorAll('[data-act="close"]').forEach(b => b.addEventListener("click", close));
    scrim.addEventListener("click", close);
    document.addEventListener("keydown", onKey, true);
    go.addEventListener("click", async () => {
      if (here) localStorage.setItem(ALLOWED, "yes");
      if (!needsDownload) { close(); start(); return; }
      const reply = await post("install").catch(() => null);
      const said = await reply?.json().catch(() => null);
      if (!reply?.ok) { sheet?.draw({ status: "failed", error: said?.error || "Couldn't connect to Accuretta." }); return; }
      info = said; follow();
    });
    if (needsDownload && info.job?.status === "downloading") follow();
    requestAnimationFrame(() => { scrim.classList.add("open"); box.classList.add("open"); go.focus({ preventScroll: true }); });
  }
  let following = false;
  async function follow() {
    if (following) return;
    following = true;
    while (info?.job?.status === "downloading") {
      sheet?.draw(info.job);
      await new Promise(r => setTimeout(r, 500));
      await ask();
    }
    following = false;
    if (info?.installed) { sheet?.close(); toast("Dictation installed.", "ok"); }
    else if (sheet) sheet.draw(info?.job || {});
    else toast(info?.job?.error || "Couldn't download dictation.", "err");
  }

  async function press() {
    if (talk && !talk.ending) return void stop();
    if (talk && performance.now() - talk.stoppedAt < 1000) return;       // a double tap
    // Still waiting for last words over a connection that is gone: a new start goes first.
    if (talk) { talk.dropped = true; requests.forEach(r => r.abort()); talk = null; if (input.placeholder === LISTENING) input.placeholder = hint; }
    // The answer from when the page opened is enough to start at once.
    if (!info?.installed) await ask();
    if (!info?.supported) return;
    if (!info.installed) return askFirst(true);
    if (inAppWindow() && localStorage.getItem(ALLOWED) !== "yes") return askFirst(false);
    start();
  }
  button.addEventListener("click", press);
  // Pressing it must not take the caret out of the box (a phone would fold its keyboard).
  button.addEventListener("pointerdown", (e) => { if (document.activeElement === input) e.preventDefault(); });
  button.addEventListener("mousedown", (e) => { if (document.activeElement === input) e.preventDefault(); });

  // Sending while it listens: the last words first, then the message.
  const sendAfter = async (e) => {
    e.preventDefault(); e.stopImmediatePropagation();
    const t = talk;
    if (t.sends) return;
    t.sends = true;
    await stop();
    if (!t.failed) $("#btn-send")?.click();
  };
  window.addEventListener("click", (e) => { if (talk && e.target.closest?.("#btn-send")) sendAfter(e); }, true);
  window.addEventListener("keydown", (e) => {
    if (!talk) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); stop(); }
    else if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.target === input) sendAfter(e);
  }, true);
  // A phone that locks, or a page that closes, lets go of the microphone at once.
  let hiddenAt = 0;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { hiddenAt = performance.now(); if (matchMedia("(pointer: coarse)").matches) stop(); }
    // Back again: what is still under way hangs on the old connection. Send it anew now.
    else if (performance.now() - hiddenAt > 1500) requests.forEach(r => r.abort());
  });
  window.addEventListener("pagehide", () => { if (talk) { letGo(talk); post("close", JSON.stringify({ page: talk.id }), { keepalive: true }).catch(() => {}); } });

  paint("off");
  ask();
};
