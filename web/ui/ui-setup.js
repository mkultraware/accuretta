/* SPDX-License-Identifier: AGPL-3.0-only */
/* The first-run setup: what's on this PC, one choice of model, one button that
   downloads what's missing, tunes and starts it. The work itself runs in the
   bridge (server/setup_run.py); this shows it, so a reload in the middle picks
   it up again. Whether it opens by itself is decided by the server and set on
   <html> before the first paint (index.html). */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["setup"] = ({ $, afterSetup, api, closeSettings, esc, newChat }) => {
  const root = $("#setup");
  if (!root) return;
  const page = document.documentElement;
  const el = (id) => document.getElementById(id);
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const CHECK = '<svg viewBox="0 0 17 17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" role="img" aria-label="Done"><path d="M3 9.2 6.8 13 14 4.8"/></svg>';
  const SBX_BUSY = ["downloading", "extracting", "importing", "provisioning"];
  const SBX_BYTES = 230e6;

  // phase: scan | pick | run | failed | ready
  let phase = "scan", scan = null, job = null, sbx = null, pick = "", sbxOn = false;
  let editing = false, choseFolder = false, showAll = false, folderError = "", startError = "", busyClick = false;
  let again = false;                 // opened from Settings on a PC that's set up
  let samples = [], timed = { at: 0, stage: "", words: "" }, pollTimer = 0, sbxTimer = 0, visit = 0;
  const shown = { e: 0, m: 0 };      // how full the two pieces of the mark are drawn
  const want = { e: 0, m: 0 };
  let gliding = 0;

  const post = (path, body) => api(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
  });
  const amount = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`);
  // "11.1 of 19.2 GB", the same unit on both sides
  const amountOf = (part, whole) => (whole >= 1e9
    ? `${(Math.min(part, whole) / 1e9).toFixed(1)} of ${(whole / 1e9).toFixed(1)} GB`
    : `${Math.round(Math.min(part, whole) / 1e6)} of ${Math.round(whole / 1e6)} MB`);
  const article = (word) => (/^(?:8|11|18|80)\b/.test(word) || /^[aeio]/i.test(word) || /^[FHLMNRSX][A-Z0-9]/.test(word) ? "an" : "a");
  const cardWords = () => {
    const card = scan?.hardware?.card || job?.card;
    if (!card) return "this PC";
    return card.count > 1 ? "your cards" : `your ${card.name.replace(/ Laptop$/, "")}`;
  };
  const choices = () => (scan ? [...scan.models, ...(showAll ? scan.more : [])] : []);
  const chosen = () => choices().find(m => m.id === pick) || null;

  /* ----- the words ----- */
  function pcWords() {
    const { card, ram_gb: ram } = scan.hardware;
    const memory = ram ? `${ram} GB of RAM` : "";
    if (!card) {
      return `Your models run on this PC${memory ? `: ${memory}, and` : ", with"} no graphics card of its own. A small model works best.`;
    }
    const what = card.count > 1
      ? `${card.count} graphics cards with ${card.gb} GB together`
      : `${article(card.name)} ${card.name} with ${card.gb} GB`;
    return `Your models run on this PC: ${what}${memory ? `, and ${memory}` : ""}.`;
  }
  function needsWords(needs) {
    if (needs.card) return `Needs ${article(String(needs.card))} ${needs.card} GB card`;
    if (needs.ram) return `Needs ${needs.ram} GB of RAM`;
    if (needs.part) return "Part of it is missing";
    if (needs.maya) return "Needs the Maya engine";
    if (needs.engine) return "Needs a newer llama.cpp";
    return "";
  }
  function aboutWords(m) {
    if (m.about) return !m.here && m.have > 0 ? `${amount(m.have)} of it is already here.` : m.about;
    const with_ = m.drafter && m.vision ? "Its drafter and picture reader are here too."
      : m.drafter ? "Its drafter is here too." : m.vision ? "Its picture reader is here too." : "";
    return [m.quant, amount(m.size)].filter(Boolean).join(", ") + (with_ ? `. ${with_}` : "");
  }
  function engineTitle(engine) {
    if (engine.found) return `llama.cpp${engine.build ? ` b${engine.build}` : ""}`;
    return { CUDA: "llama.cpp for NVIDIA cards", VULKAN: "llama.cpp for AMD and Intel graphics" }[engine.kind]
      || "llama.cpp for this PC's processor";
  }
  // One the setup downloaded sits deep in the app's own folder: no news to anyone.
  const engineWhere = (folder, ours) => (ours ? "Installed." : `Found in ${folder}`);
  // Why a download stopped (llama_download.download_reason), or the error itself.
  function reasonWords(site) {
    return { network: `${site} stopped answering.`, server: `${site} answered with an error.`,
      damaged: "What arrived was damaged, so it was removed.", disk: "The drive is full.", folder: "Accuretta isn't allowed to write in that folder." }[job.reason]
      || job.error || `${site} stopped answering.`;
  }

  /* ----- what's left to download ----- */
  const engineNeed = () => (scan && !scan.engine.found ? scan.engine.bytes : 0);
  const modelNeed = (m) => (m && !m.here ? Math.max(0, m.size - (m.have || 0)) : 0);
  const sbxFresh = () => sbx && (sbx.state === "no_distro" || sbx.state === "present_unprovisioned");
  const isBusy = (d) => !!d && ["resolving", "downloading", "checking", "extracting"].includes(d.status);
  function leftToGo() {
    if (!job) return 0;
    const left = (d, whole) => (!d || d.status === "done" || d.status === "extracting" ? 0 : Math.max(0, (d.total || whole || 0) - d.written));
    return left(job.engine, job.engine_bytes) + left(job.model, job.size);
  }

  /* ----- drawing ----- */
  function set(id, html) { const node = el(id); if (node.__html !== html) { node.__html = html; node.innerHTML = html; } }
  function drawMark() {
    for (const [id, value] of [["su-g1", shown.e], ["su-g2", shown.m]]) {
      for (const stop of el(id).children) stop.setAttribute("offset", value);
    }
  }
  function fill(e, m) {
    want.e = e; want.m = m;
    if (calm || Math.abs(want.e - shown.e) + Math.abs(want.m - shown.m) < 0.012) {
      cancelAnimationFrame(gliding); gliding = 0;
      shown.e = want.e; shown.m = want.m;
      drawMark();
    } else if (!gliding) {
      const step = () => {
        shown.e += (want.e - shown.e) * 0.13;
        shown.m += (want.m - shown.m) * 0.13;
        const there = Math.abs(want.e - shown.e) + Math.abs(want.m - shown.m) < 0.004;
        if (there) { shown.e = want.e; shown.m = want.m; }
        drawMark();
        gliding = there ? 0 : requestAnimationFrame(step);
      };
      gliding = requestAnimationFrame(step);
    }
  }
  // mode: "" (off), busy (a known part of the way), sweep (no known length), failed
  function line(id, value, mode) {
    const row = el(id);
    row.classList.toggle("busy", mode === "busy" || mode === "sweep");
    row.classList.toggle("sweep", mode === "sweep");
    row.classList.toggle("failed", mode === "failed");
    row.querySelector(".su-line").style.transform = mode === "sweep" ? "" : `scaleX(${value})`;
  }

  function choiceHtml(m) {
    const no = needsWords(m.needs || {});
    return `<div class="su-choice${no ? " no" : ""}" data-id="${esc(m.id)}"><div><label>`
      + `<input type="radio" name="su-model" value="${esc(m.id)}"${m.id === pick ? " checked" : ""}${no ? " disabled" : ""}><span class="su-dot"></span>`
      + `<span><span class="su-t">${esc(m.name)}</span><span class="su-s">${esc(aboutWords(m))}</span></span>`
      + `<span class="su-m">${esc(no || (m.here ? "On this PC" : amount(m.size)))}</span></label></div></div>`;
  }
  function build() {
    const list = el("su-choices");
    if (phase === "scan") {
      list.innerHTML = '<div class="su-choice wait"><div><label><span class="su-t">Looking for models on this PC…</span></label></div></div>';
      el("su-folder").innerHTML = "";
      return;
    }
    // Reloaded in the middle of the work: only the model being set up is known.
    list.innerHTML = scan ? choices().map(choiceHtml).join("")
      : choiceHtml({ id: job.model_id, name: job.name, size: job.size, about: " ", here: !job.entry_id });
    drawFolder();
  }
  function drawFolder() {
    const box = el("su-folder");
    if (!scan) { box.innerHTML = ""; return; }
    if (editing) {
      box.innerHTML = `<form><input type="text" aria-label="Models folder" placeholder="D:\\MODELS" spellcheck="false" autocomplete="off" value="${esc(scan.found ? scan.folder : "")}">`
        + (scan.at_pc ? '<button class="su-btn2 short" type="button" data-act="browse">Browse</button>' : "")
        + '<button class="su-btn2 short" type="submit">Use this folder</button></form>'
        + (folderError ? `<p class="su-bad" role="alert">${esc(folderError)}</p>` : "");
      return;
    }
    const link = (act, text) => `<button class="su-link" type="button" data-act="${act}">${text}</button>`;
    let text;
    if (scan.found) {
      const more = !showAll && scan.more.length;
      text = `From ${esc(scan.folder)}. ${more ? `${link("more", `Show ${scan.more.length} more`)} or ` : ""}${link("folder", more ? "change folder" : "Change folder")}`;
    } else {
      text = (choseFolder ? `No models in ${esc(scan.folder)} yet, so a new one goes there. ` : `Goes into ${esc(scan.folder)}. `)
        + `Already have models? ${link("folder", "Choose their folder")}`;
    }
    box.innerHTML = `<p>${text}</p>`;
  }

  function drawEngine(locked) {
    const e = job?.engine;
    if (phase === "scan") {
      set("su-en-t", "<i>Looking for llama.cpp…</i>"); set("su-en-s", ""); set("su-en-m", "");
      line("su-engine", 0, "");
      return;
    }
    if (locked) {
      if (!job.engine_needed) {
        set("su-en-t", esc(engineTitle({ found: true, build: job.engine_build })));
        set("su-en-s", esc(engineWhere(job.engine_folder, job.engine_ours))); set("su-en-m", CHECK);
        line("su-engine", 1, "");
        return;
      }
      const total = e.total || job.engine_bytes, part = total ? e.written / total : 0;
      set("su-en-t", esc(engineTitle({ kind: job.kind })));
      if (e.status === "done") { set("su-en-s", "Installed."); set("su-en-m", CHECK); line("su-engine", 1, ""); }
      else if (phase === "failed" && job.part === "engine") {
        set("su-en-s", esc(reasonWords("GitHub"))); set("su-en-m", "");
        line("su-engine", Math.max(part, 0.02), "failed");
      } else if (e.status === "extracting") { set("su-en-s", "Unpacking"); set("su-en-m", ""); line("su-engine", 1, "sweep"); }
      else if (!e.total) { set("su-en-s", "Looking up the newest release"); set("su-en-m", ""); line("su-engine", 0, "busy"); }
      else { set("su-en-s", amountOf(e.written, total)); set("su-en-m", `${Math.floor(part * 100)}%`); line("su-engine", part, "busy"); }
      return;
    }
    const engine = scan.engine;
    set("su-en-t", esc(engineTitle(engine)));
    line("su-engine", 0, "");
    if (engine.found) { set("su-en-s", esc(engineWhere(engine.folder, engine.ours))); set("su-en-m", CHECK); return; }
    set("su-en-s", engine.old_folder
      ? esc(`The one in ${engine.old_folder} is too old for the newest models. This is the official release from GitHub.`)
      : "The program that runs the models. Official release from GitHub.");
    set("su-en-m", amount(engine.bytes));
  }

  function drawModel(locked) {
    for (const node of el("su-choices").querySelectorAll(".su-choice[data-id]")) {
      const mine = node.dataset.id === (locked ? job.model_id : pick);
      node.classList.toggle("gone", locked && !mine);
      if (!locked || !mine) continue;
      const d = job.model, total = d?.total || job.size, part = d && total ? d.written / total : 1;
      const percent = `${Math.floor(part * 100 + 1e-6)}%`;
      let text, right = "", mode = "";
      const engineBusy = job.engine_needed && job.engine.status !== "done";
      if (phase === "ready") { text = `Loaded, with settings chosen for ${cardWords()}.`; right = CHECK; }
      else if (phase === "failed" && job.part === "load") { text = job.error; mode = "failed"; }
      else if (phase === "failed" && job.part === "model") {
        const kept = d?.written && job.reason !== "damaged";
        text = (kept ? `${amountOf(d.written, total)} is here and kept. ` : "") + reasonWords("Hugging Face");
        right = kept ? percent : ""; mode = "failed";
      } else if (job.stage === "tune") { text = `Finding the best settings for ${cardWords()}`; mode = "sweep"; }
      else if (job.stage === "load") { text = "Loading"; mode = "sweep"; }
      else if (!d) { text = engineBusy ? "On this PC. It starts when llama.cpp is here." : "On this PC."; }
      else if (d.status === "done") text = "Downloaded and checked.";
      else if (d.status === "checking") { text = `Checking the ${amount(job.had)} that's already here`; right = percent; mode = "busy"; }
      else { text = amountOf(d.written, total); right = percent; mode = phase === "run" || isBusy(d) ? "busy" : ""; }
      const about = node.querySelector(".su-s"), end = node.querySelector(".su-m");
      if (about.textContent !== text) about.textContent = text;
      if (end.__html !== right) { end.__html = right; end.innerHTML = right; }
      line("su-model", mode === "failed" ? Math.max(job.part === "load" ? 1 : part, 0.02) : part, mode);
    }
    if (!locked) line("su-model", 0, "");
  }

  function drawSandbox(locked) {
    const row = el("su-sandbox");
    row.hidden = !!scan && !scan.windows;
    const p = sbx?.provision || {}, busy = SBX_BUSY.includes(p.status), title = "Linux sandbox";
    const optional = `${title} <i>optional</i>`;
    if (phase === "scan" || !sbx) { set("su-sb-t", optional); set("su-sb-s", ""); set("su-sb-m", ""); line("su-sandbox", 0, ""); return; }
    line("su-sandbox", (Number(p.pct) || 0) / 100, busy ? "busy" : "");
    if (busy) {
      set("su-sb-t", title); set("su-sb-s", "Setting up in the background."); set("su-sb-m", `${Math.floor(Number(p.pct) || 0)}%`);
    } else if (sbx.state === "ready") {
      set("su-sb-t", title); set("su-sb-s", "Ready."); set("su-sb-m", CHECK);
    } else if (sbx.state === "no_wsl") {
      set("su-sb-t", optional); set("su-sb-m", "");
      set("su-sb-s", "Needs WSL, a Windows feature that takes a restart to add. You can do that any time in Settings.");
    } else if (locked) {
      const failed = p.status === "failed";
      set("su-sb-t", failed ? title : optional); set("su-sb-m", "");
      set("su-sb-s", failed ? esc(`It couldn't be set up: ${p.error || "no reason given"}. You can try again in Settings.`)
        : job.sandbox ? "Setting up in the background." : "Off. You can add it later in Settings.");
    } else if (scan.offline) {
      set("su-sb-t", optional); set("su-sb-s", "Offline mode is on, so it can't be set up now."); set("su-sb-m", "");
    } else {
      set("su-sb-t", optional);
      set("su-sb-s", sbx.state === "needs_hardening"
        ? "It's here, but needs a security update before it can be used."
        : "A separate Linux for security tools, 230 MB. It can still reach your Windows files, so never run unknown files in it.");
      if (!el("su-sbx")) set("su-sb-m", '<label class="su-switch"><input type="checkbox" id="su-sbx" role="switch" aria-label="Set up the Linux sandbox"><span></span></label>');
      el("su-sbx").checked = sbxOn;
    }
  }

  function timeWords() {
    const left = leftToGo(), now = performance.now();
    if (left && timed.words && now - timed.at < 2500 && job.stage === timed.stage) return timed.words;
    timed = { at: now, stage: job.stage, words: timeLeft(left) };
    return timed.words;
  }
  function timeLeft(left) {
    const first = samples[0], last = samples[samples.length - 1];
    const secs = first && last ? (last.t - first.t) / 1000 : 0;
    const rate = secs >= 3 ? (first.left - last.left) / secs : 0;
    if (!left) return "Almost there.";
    const rest = " You can do other things in the meantime.";
    if (job.model?.status === "checking" && job.engine?.status !== "downloading") return "Checking what's already here." + rest;
    if (rate < 1000) return (secs >= 3 ? "Waiting for the download." : "Starting the download.") + rest;
    const minutes = Math.round(left / rate / 60);
    if (minutes <= 1) return "About a minute left." + rest;
    if (minutes < 90) return `About ${minutes} minutes left.${rest}`;
    return `About ${Math.round(minutes / 60)} hours left.${rest}`;
  }
  const button = (act, text, cls, off) => `<button class="${cls}" type="button" data-act="${act}"${off ? " disabled" : ""}>${text}</button>`;

  function pickFoot() {
    const m = chosen(), model = modelNeed(m), engine = engineNeed();
    const need = model + engine + (sbxOn && sbxFresh() ? SBX_BYTES : 0);
    const room = engine ? scan.engine_room : 0;
    const drive = model + (scan.same_drive ? room : 0);
    let words = "Nothing to download", bad = "";
    if (need) words = `${amount(need)} to download${scan.free != null ? `, ${Math.floor(scan.free / 1e9)} GB free` : ""}`;
    if (!m) { words = ""; bad = "Nothing here can run yet."; }
    else if (need && scan.offline) bad = "Offline mode is on, so nothing can be downloaded.";
    else if (engine && !scan.engine.can_download) bad = "Install llama.cpp first, then open this again.";
    else if (model && scan.free != null && scan.free - drive < scan.margin) {
      bad = `Not enough room: ${words}. Pick a smaller model or another folder.`;
    } else if (engine && scan.engine_free != null && scan.engine_free < room) {
      bad = `Not enough room for llama.cpp: ${amount(room)} is needed and ${amount(scan.engine_free)} is free.`;
    }
    const go = !need ? "Start" : m && !m.here && m.have > 0 ? "Resume and start" : "Download and start";
    return button("go", go, "su-btn", !!bad || busyClick)
      + `<span class="su-sum${bad || startError ? " su-bad" : ""}"${startError ? ' role="alert"' : ""}>${esc(startError || bad || words)}</span>`
      + button("skip", again ? "Close" : "Skip for now", "su-link");
  }

  function draw() {
    const locked = phase === "run" || phase === "failed" || phase === "ready";
    el("su-rows").classList.toggle("running", locked);
    drawEngine(locked); drawModel(locked); drawSandbox(locked);
    const d = job?.model;
    if (locked) {
      const e = job.engine_needed ? (job.engine.status === "done" || job.engine.status === "extracting" ? 1 : job.engine.total ? job.engine.written / job.engine.total : 0) : 1;
      fill(e, d ? (d.status === "done" ? 1 : d.total ? d.written / d.total : 0) : 1);
    } else if (scan && phase === "pick") {
      const m = chosen();
      fill(scan.engine.found ? 1 : 0, !m ? 0 : m.here ? 1 : m.size ? (m.have || 0) / m.size : 0);
    } else fill(0, 0);

    const stopping = job?.status === "stopping";
    set("su-h1", phase === "run" ? "Setting up" : phase === "ready" ? "Ready to go"
      : phase === "failed" ? (job.part === "load" ? "The model didn't start" : "The download stopped") : "Set up Accuretta");
    set("su-lede", esc(phase === "scan" ? "Looking at this PC…"
      : phase === "pick" ? pcWords()
      : phase === "ready" ? (SBX_BUSY.includes(sbx?.provision?.status) ? "The sandbox is still setting up. You can start without it." : "Everything is in place.")
      : phase === "failed" ? (job.part === "load" ? `${job.entry_id || job.engine_needed ? "What was downloaded is kept. " : ""}Try again, or pick another model.`
        : job.part === "engine" || job.reason === "damaged" ? "Everything else is fine. Try again when you're ready."
        : "Everything else is fine. Try again and it carries on from where it was.")
      : stopping ? "Stopping." : timeWords()));
    const left = phase === "run" ? leftToGo() : 0;
    set("su-foot", phase === "scan" ? ""
      : phase === "run" ? button("stop", stopping ? "Stopping" : "Stop", "su-btn2", stopping) + '<span class="su-sum" id="su-left"></span>'
      : phase === "failed" ? button("retry", "Try again", "su-btn", busyClick) + button("back", "Pick another model", "su-btn2")
        + (startError ? `<span class="su-sum su-bad" role="alert">${esc(startError)}</span>` : "")
      : phase === "ready" ? button("open", again ? "Done" : "Start your first session", "su-btn")
      : pickFoot());
    if (phase === "run") el("su-left").textContent = left && !stopping ? `${amount(left)} to go` : "";
  }

  /* ----- talking to the bridge ----- */
  function follow(status) {
    // A job from the bridge decides which screen is up.
    job = status;
    if (job.engine_needed && !job.engine) job.engine = { status: "resolving", written: 0, total: 0 };
    phase = job.status === "ready" ? "ready" : job.status === "failed" ? "failed" : "run";
    editing = false;
    // The picked row stays where it is and the others fold away around it. After
    // a reload there is no row yet.
    if (![...el("su-choices").querySelectorAll("[data-id]")].some(n => n.dataset.id === job.model_id)) build();
    const now = performance.now(), left = leftToGo();
    if (samples.length && left > samples[samples.length - 1].left) samples = [];
    samples.push({ t: now, left });
    while (samples.length > 2 && now - samples[0].t > 20000) samples.shift();
    draw();
  }
  function poll(delay) {
    clearTimeout(pollTimer);
    const mine = visit;
    pollTimer = setTimeout(async () => {
      let status = null;
      try { status = await api("/api/setup/progress"); } catch (_) {}
      if (mine !== visit) return;
      if (!status || !status.status) { poll(1500); return; }          // the bridge didn't answer: ask again
      if (status.status === "stopped" || status.status === "idle") { look(true); return; }
      follow(status);
      // After a failure the other download carries on by itself: keep showing it.
      if (phase === "run" || (phase === "failed" && (isBusy(job.engine) || isBusy(job.model)))) poll(500);
    }, delay);
  }
  async function pollSandbox() {
    clearTimeout(sbxTimer);
    const mine = visit;
    try { const st = await api("/api/sandbox/status"); if (mine === visit && st?.state) sbx = st; } catch (_) {}
    if (mine !== visit) return;
    if (phase !== "scan") draw();
    const wanted = SBX_BUSY.includes(sbx?.provision?.status) || (phase === "run" && job?.sandbox);
    if (wanted) sbxTimer = setTimeout(pollSandbox, 3000);
  }
  async function look(back) {
    // Scan the PC and show the choices. Back from a stop they are known already:
    // they show at once, and the scan only brings them up to date.
    const mine = ++visit, before = pick;
    clearTimeout(pollTimer);
    const quiet = !!back && !!scan;
    if (quiet) {
      const m = chosen();
      if (m && !m.here && job?.model) m.have = Math.max(m.have || 0, job.model.written || 0);
    } else { scan = null; showAll = false; }
    phase = quiet ? "pick" : "scan"; job = null; samples = []; editing = false; startError = ""; folderError = "";
    build(); draw(); pollSandbox();
    let found = null;
    try { found = await api("/api/setup/scan"); } catch (_) {}
    if (mine !== visit) return;
    if (editing || phase === "run") return;      // moved on in the meantime
    if (!found || !found.hardware) {
      if (quiet) return;
      set("su-lede", "The app didn't answer. Trying again.");
      setTimeout(() => { if (mine === visit) look(); }, 2500);
      return;
    }
    scan = found;
    const can = (m) => !needsWords(m.needs || {});
    if (scan.more.some(m => m.id === before && can(m))) showAll = true;
    pick = (choices().find(m => m.id === before && can(m)) || choices().find(can) || { id: "" }).id;
    phase = "pick";
    build(); draw();
  }
  async function start() {
    if (busyClick) return;
    busyClick = true; startError = "";
    draw();
    let answer = null;
    const model = phase === "failed" ? job.model_id : pick;
    const withSbx = phase === "failed" ? false : sbxOn;
    try { answer = await post("/api/setup/start", { model, sandbox: withSbx, folder: scan?.found ? scan.folder : "" }); } catch (_) {}
    busyClick = false;
    if (!answer?.ok) { startError = answer?.error || "The app didn't answer. Try again."; draw(); return; }
    samples = [];
    let status = null;
    try { status = await api("/api/setup/progress"); } catch (_) {}
    if (status?.status && status.status !== "idle" && status.status !== "stopped") follow(status);
    poll(250);
    if (withSbx) { sbxOn = false; pollSandbox(); }
  }
  async function stop(back) {
    if (!back) { job.status = "stopping"; draw(); }
    try { await post("/api/setup/stop"); } catch (_) {}
    if (back) look(true); else poll(200);
  }
  async function useFolder(path) {
    if (!path) return;
    let answer = null;
    try { answer = await post("/api/models/scan-dir", { path }); } catch (_) {}
    if (!answer || answer.error) {
      folderError = answer ? "There is no folder like that on this PC." : "The app didn't answer. Try again.";
      const typed = el("su-folder").querySelector("input");
      drawFolder();
      const input = el("su-folder").querySelector("input");
      if (input) { input.value = path || typed?.value || ""; input.focus(); }
      return;
    }
    choseFolder = true;
    pick = "";              // another folder, other models: start from the best one there
    look();
  }

  /* ----- opening and closing ----- */
  function open() {
    page.setAttribute("data-setup", "open");
    const app = $("#app");
    if (app) app.inert = true;
    phase = "scan"; scan = null; job = null; pick = ""; sbxOn = false; choseFolder = false;
    build(); draw();
    root.scrollTop = 0;
    root.focus({ preventScroll: true });
    const mine = ++visit;
    // Work already under way (the page was reloaded) is shown at once.
    api("/api/setup/progress").catch(() => null).then((status) => {
      if (mine !== visit) return;
      if (status && ["running", "stopping", "failed"].includes(status.status)) { follow(status); poll(250); pollSandbox(); }
      else look();
    });
  }
  function close() {
    visit++;
    clearTimeout(pollTimer); clearTimeout(sbxTimer); cancelAnimationFrame(gliding); gliding = 0;
    page.removeAttribute("data-setup");
    const app = $("#app");
    if (app) app.inert = false;
    post("/api/setup/done").catch(() => {});
    return afterSetup().catch(() => {});
  }
  async function enter() {
    const first = !again;
    await close();
    if (!first) return;
    if ($("#chat-inner .bubble")) await newChat();
    $("#composer-input")?.focus();
  }

  root.addEventListener("click", async (event) => {
    const hit = event.target.closest("[data-act]");
    if (!hit || hit.disabled) return;
    const act = hit.dataset.act;
    if (act === "go" || act === "retry") start();
    else if (act === "stop") stop(false);
    else if (act === "back") stop(true);
    else if (act === "skip") close();
    else if (act === "open") enter();
    else if (act === "more") { showAll = true; build(); draw(); }
    else if (act === "folder") { editing = true; folderError = ""; drawFolder(); el("su-folder").querySelector("input").focus(); }
    else if (act === "browse") {
      hit.disabled = true;
      const answer = await post("/api/browse-folder", { title: "Pick your models folder" }).catch(() => null);
      hit.disabled = false;
      if (answer?.path) useFolder(answer.path);
    }
  });
  root.addEventListener("change", (event) => {
    if (event.target.name === "su-model") { pick = event.target.value; startError = ""; draw(); }
    else if (event.target.id === "su-sbx") { sbxOn = event.target.checked; draw(); }
  });
  root.addEventListener("submit", (event) => {
    event.preventDefault();
    useFolder(event.target.querySelector("input").value.trim());
  });
  // The app's own shortcuts (new chat, command palette) wait while this is up.
  window.addEventListener("keydown", (event) => {
    if (!page.hasAttribute("data-setup")) return;
    if (event.key === "Escape" && editing) { editing = false; drawFolder(); }
    event.stopPropagation();
  }, true);

  $("#btn-run-setup-wizard")?.addEventListener("click", () => {
    again = true;
    closeSettings();
    open();
  });

  if (page.hasAttribute("data-setup")) open();
  // Skipped before the bridge kept track of it: only this browser knew. Tell the
  // bridge, so no other window asks either.
  else if (document.querySelector('meta[name="accuretta-setup"]')) post("/api/setup/done").catch(() => {});
};
