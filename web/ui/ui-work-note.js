/* SPDX-License-Identifier: AGPL-3.0-only */
/* The model's short words between its steps ("Found it, looking for the parser"). They
   stand under the plan step they are about, or over the tools when there is no plan: one
   note at a time, always whole. A click shows them all. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["work-note"] = ({ esc }) => {
  // Longer than this, or laid out like a reply, and a step's text is the answer.
  const NOTE_MAX = 320;
  const LAID_OUT_RE = /(^|\n)[ \t]*(#{1,6}\s|```|~~~|[-*+]\s|\d+[.)]\s|\||>\s|!\[|\$\$)/;
  const HOLD_MS = 2500;   // words that may be either wait this long for a tool call, then they are the reply
  const FIRST_HOLD_MS = 1200;   // ... and the first words of a reply less
  const SETS_OUT_RE = /^(?:(?:ok|okay|sure|right|alright|got it|on it)[,.!]? )?(?:let me|let's|i'll|i will|i'm going to|i need to|i'm (?:check|look|read)ing|first,?|checking|looking|reading|starting)\b/i;
  const STAY_MS = 1600;   // a note stands long enough to be read, so quick ones don't chase each other
  const SHOW_MAX = 600;   // a longer one ends at a whole sentence; a click shows the rest
  const SWAP_MS = 200;
  const steady = () => window.Acc.steady;

  const fitsNote = text => !!text.trim() && text.trim().length <= NOTE_MAX && !LAID_OUT_RE.test(text);

  function noteWords(text) {
    let s = String(text || "").replace(/\u2063/g, "");
    // Before a code block or a table: the words are the note, the rest is not.
    const cut = s.search(/(^|\n)[ \t]*(```|~~~|\|)/);
    if (cut > 0 && s.slice(0, cut).trim()) s = s.slice(0, cut);
    s = s.replace(/(^|\n)[ \t]*(?:#{1,6}|[-*+]|>)[ \t]+/g, "$1")
      .replace(/\[([^\]\n]+)\]\([^)\n]*\)/g, "$1")
      .replace(/`+|\*\*/g, "")
      .replace(/\s+/g, " ").trim();
    if (s.length <= SHOW_MAX) return s;
    s = s.slice(0, SHOW_MAX);
    const end = Math.max(s.lastIndexOf(". "), s.lastIndexOf("! "), s.lastIndexOf("? "));
    return end > SHOW_MAX / 3 ? s.slice(0, end + 1) : `${s.slice(0, s.lastIndexOf(" "))}\u2026`;
  }

  const planOf = row => row.querySelector(".bubble-col > #plan-panel:not(.plan-hidden)");
  function stepsLeft(row) {
    const steps = [...(planOf(row)?.querySelectorAll(".plan-step") || [])];
    return steps.length ? steps.filter(step => !step.classList.contains("is-done")).length : -1;
  }

  // A step's text is a note once its tool call is being written. Until then it is held back,
  // so nothing shows in one place and moves to the other. It is the reply when every step of
  // the plan is done, when it is long or laid out, or when no call has come for a while.
  // Before the first tool call it is the reply, unless it opens with what the model is about
  // to do. `base` is where this step's text starts.
  function stepIsNote(row, text, base) {
    if (row._noteRelease) return false;
    if (row._callAt === base) return true;
    if (row._answerAt === base) return false;
    const said = text.trim(), first = !row._toolsRan;
    if (!said) return !first;
    if (row._heldAt !== base) { row._heldAt = base; row._heldFrom = performance.now(); }
    const left = stepsLeft(row);
    const waited = left < 2 && performance.now() - row._heldFrom > (first ? FIRST_HOLD_MS : HOLD_MS);
    const plain = first && said.length >= 12 && !SETS_OUT_RE.test(said.replace(/\u2019/g, "'"));
    if (left === 0 || waited || plain || !fitsNote(text)) { row._answerAt = base; return false; }
    return true;
  }

  function buildNote(row) {
    const el = document.createElement("div");
    el.className = "work-note";
    el.setAttribute("role", "button");
    el.tabIndex = 0;
    el.setAttribute("aria-expanded", "false");
    el.title = "Show all notes";
    el.innerHTML = `<div class="work-note-now"></div><div class="work-note-all"></div>`;
    const toggle = () => {
      const n = row._note;
      if (!n || n.el !== el) return;
      if (n.open && String(window.getSelection?.() || "").trim()) return;   // copying from it
      n.open = !n.open;
      const change = () => { el.classList.toggle("open", n.open); if (n.open) fillAll(n); };
      el.setAttribute("aria-expanded", String(n.open));
      el.title = n.open ? "Show only the newest note" : "Show all notes";
      if (!n.open && n.done) { endWorkNote(row); return; }   // the reply is there: nothing left to follow
      if (steady()) steady().resize(el, change); else change();
      if (!n.open) show(row, n);   // others may have come while it was open
    };
    el.addEventListener("click", toggle);
    el.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      e.preventDefault();
      toggle();
    });
    return el;
  }

  function fillAll(n) {
    const all = n.el.lastElementChild;
    const atEnd = all.scrollHeight - all.scrollTop - all.clientHeight < 24;
    const html = n.shown.map(note => `<p>${esc(note.replace(/[\u2063`]/g, "").trim())}</p>`).join("");
    if (n.allHtml === html && all.childElementCount) return;
    n.allHtml = html;
    all.innerHTML = html;
    if (atEnd) all.scrollTop = all.scrollHeight;
  }

  // Under the step the plan is at; without a plan over the tools.
  function homeOf(row, bubble) {
    const plan = planOf(row);
    const step = plan?.querySelector(".plan-step.is-active") || plan?.querySelector(".plan-step.is-current-fallback");
    if (step) return { step, quiet: plan.classList.contains("plan-complete") };   // folded away: nothing to see
    return { before: bubble.parentElement.querySelector(":scope > .tool-stack") || bubble };
  }
  const isHome = (el, home) => (home.step ? el.previousElementSibling === home.step : el.nextElementSibling === home.before);

  function putWords(el, text) {
    const now = el.firstElementChild, old = now.querySelector(":scope > p:not(.out)");
    const p = document.createElement("p");
    p.textContent = text;
    if (old) {
      p.className = "in";
      old.classList.add("out");
      setTimeout(() => old.remove(), SWAP_MS);
    }
    now.appendChild(p);
  }

  // One movement for one change: the note opens with all its words in it, a new one in the
  // same place glides from the old height to its own, and one under another step opens there
  // while the old one folds.
  function show(row, n) {
    if (n.el && !n.el.isConnected) n.el = null;
    if (n.open && n.el) { fillAll(n); return; }
    const text = noteWords(n.shown[n.shown.length - 1]);
    if (n.el && n.text === text) return;
    const stood = performance.now() - n.since;
    if (n.el && stood < STAY_MS) {   // the newest one by then takes over
      n.wait ||= setTimeout(() => { n.wait = 0; if (row._note === n && row.isConnected && !n.done) show(row, n); }, STAY_MS - stood);
      return;
    }
    n.since = performance.now();
    const home = homeOf(row, n.bubble), old = n.el;
    n.text = text;
    if (old && isHome(old, home)) {
      if (steady() && !home.quiet) steady().resize(old, () => putWords(old, text)); else putWords(old, text);
      return;
    }
    const el = n.el = buildNote(row);
    n.open = false;
    n.allHtml = "";
    putWords(el, text);
    if (home.step) home.step.after(el); else home.before.before(el);
    if (home.quiet || !steady()) old?.remove();
    else if (old) steady().swap(old, el);
    else steady().open(el);
  }

  /** A step is over, its tool call is here: these were its words. */
  function addNote(row, words) {
    const n = noteOf(row);
    if (noteWords(words)) n.list.push(words);
  }
  function noteOf(row) {
    return row._note || (row._note = { list: [], shown: [], el: null, bubble: null, text: "", allHtml: "", open: false, done: false, since: 0, wait: 0 });
  }

  // words: what this step says, while its tool call is still being written.
  // answering: the reply itself is on screen, so the note makes way for it.
  // kept: a step's result that stays on screen as text, so it is not a note.
  function paintWorkNote(row, bubble, words, answering, kept = "") {
    const n = noteOf(row);
    n.bubble = bubble;
    const notes = n.list.filter(note => !kept || note.trim() !== kept);
    n.shown = noteWords(words) ? [...notes, words] : notes;
    if (answering) { endWorkNote(row); return; }
    n.done = false;
    if (n.shown.length) show(row, n);
    else if (n.el) endWorkNote(row);   // it turned out to be a result that stays
  }

  // The reply is here: the note folds away, or stays while it is open and being read.
  function endWorkNote(row) {
    const n = row?._note;
    const el = n?.el;
    if (!el) return;
    n.done = true;
    if (n.open && el.isConnected) {
      n.shown = n.list.filter(note => note.trim() !== row._kept);   // this step's text was the reply, not a note
      fillAll(n);
      return;
    }
    n.el = null;
    n.open = false;
    if (steady()) steady().close(el, () => el.remove()); else el.remove();
  }

  /** The first plan of a reply opens over its tools: a note that stood there goes under the
      plan's step. Gives back the room it had, where the steps then start from. */
  window.Acc.noteIntoPlan = (panel) => {
    const row = panel.closest(".bubble-row"), n = row?._note, el = n?.el;
    if (!el?.isConnected || el.parentElement !== panel.parentElement) return 0;
    const home = homeOf(row, n.bubble);
    if (!home.step) return 0;
    steady()?.stop(el);
    const space = getComputedStyle(el);
    const room = el.offsetHeight ? el.offsetHeight + (parseFloat(space.marginTop) || 0) + (parseFloat(space.marginBottom) || 0) : 0;
    home.step.after(el);
    return room;
  };

  // An update was sent mid-task: the reply starts over under it.
  function resetWorkNote(row) {
    if (!row) return;
    row._note?.el?.remove();
    row._note = null;
    row._toolsRan = false;
    row._kept = "";
    row._answerAt = row._callAt = row._heldAt = -1;
    row._planComing = false;
  }
  return { stepIsNote, fitsNote, addNote, paintWorkNote, endWorkNote, resetWorkNote };
};
