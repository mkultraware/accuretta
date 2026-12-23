/* SPDX-License-Identifier: AGPL-3.0-only */
/* The model's short words between its steps ("Found it, looking for the parser"): one
   line under the tool box that swaps to the newest, however many a model writes. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["work-note"] = ({ esc }) => {
  // Longer than this, or laid out like a reply, and a step's text is the answer.
  // (Notes of two or three sentences are common; an answer passes this in a second.)
  const NOTE_MAX = 320;
  const NOTE_MIN = 16;   // a new note takes the line once it has a few words, not one letter
  const LAID_OUT_RE = /(^|\n)[ \t]*(#{1,6}\s|```|~~~|[-*+]\s|\d+[.)]\s|\||>\s|!\[|\$\$)/;
  const LEAVE_MS = 200;

  function noteLine(text) {
    let s = String(text || "").replace(/\u2063/g, "");
    // Before a code block or a table: the words are the note, the rest is not one line.
    const cut = s.search(/(^|\n)[ \t]*(```|~~~|\|)/);
    if (cut > 0 && s.slice(0, cut).trim()) s = s.slice(0, cut);
    return s.replace(/(^|\n)[ \t]*(?:#{1,6}|[-*+]|>)[ \t]+/g, "$1")
      .replace(/\[([^\]\n]+)\]\([^)\n]*\)/g, "$1")
      .replace(/`+|\*\*/g, "")
      .replace(/\s+/g, " ").trim().slice(0, 400);
  }

  // After the first tool call a step's text goes into the line until it is clearly the
  // answer; before it, the text is the reply. `base` is where this step's text starts.
  function stepIsNote(row, text, base) {
    if (!row._toolsRan || row._noteRelease || row._answerAt === base) return false;
    if (text.trim().length > NOTE_MAX || LAID_OUT_RE.test(text)) { row._answerAt = base; return false; }
    return true;
  }

  function buildNote(row, bubble) {
    const el = document.createElement("div");
    el.className = "work-note";
    el.setAttribute("role", "button");
    el.tabIndex = 0;
    el.setAttribute("aria-expanded", "false");
    el.innerHTML = `<div class="work-note-line"></div><div class="work-note-all"></div>`;
    const toggle = () => {
      if (el.classList.contains("open") && String(window.getSelection?.() || "").trim()) return;   // copying from it
      const open = el.classList.toggle("open");
      el.setAttribute("aria-expanded", String(open));
      el.title = open ? "Show only the newest note" : "Show all notes";
      if (open) fillAll(row._note, el);
      else if (row._note?.done) endWorkNote(row);   // the reply is there: nothing left to follow
    };
    el.title = "Show all notes";
    el.addEventListener("click", toggle);
    el.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      e.preventDefault();
      toggle();
    });
    bubble.before(el);
    return el;
  }

  function fillAll(n, el) {
    const all = el.lastElementChild;
    const atEnd = all.scrollHeight - all.scrollTop - all.clientHeight < 24;
    const html = n.shown.map(note => `<p>${esc(note.replace(/[\u2063`]/g, "").trim())}</p>`).join("");
    if (n.allHtml === html && all.childElementCount) return;
    n.allHtml = html;
    all.innerHTML = html;
    if (atEnd) all.scrollTop = all.scrollHeight;
  }

  // interim: the finished steps' text. live: this step's text while it is a note.
  // answering: the reply itself is on screen, so the line makes way for it.
  // kept: a step's result that stays on screen as text, so it is not a note.
  function paintWorkNote(row, bubble, interim, live, answering, kept = "") {
    const n = row._note || (row._note = { list: [], end: 0, key: -1, el: null, shown: [], allHtml: "", done: false });
    if (interim.length > n.end) {
      for (const part of interim.slice(n.end).split("\u2063")) if (noteLine(part)) n.list.push(part);
      n.end = interim.length;
    }
    const notes = n.list.filter(note => !kept || note.trim() !== kept);
    n.shown = noteLine(live).length >= NOTE_MIN ? [...notes, live] : notes;
    if (answering) { endWorkNote(row); return; }
    n.done = false;
    if (!n.shown.length) return;
    if (!n.el) { n.el = buildNote(row, bubble); n.key = -1; }
    const key = n.shown.length - 1;
    const text = noteLine(n.shown[key]);
    const box = n.el.firstElementChild;
    let cur = box.querySelector(":scope > span:not(.out)");
    if (key !== n.key || !cur) {
      const old = cur;
      cur = document.createElement("span");
      if (old) {
        old.classList.add("out");
        setTimeout(() => old.remove(), LEAVE_MS);
        cur.className = "in";
      }
      box.appendChild(cur);
      n.key = key;
    }
    if (cur.textContent !== text) cur.textContent = text;
    if (n.el.classList.contains("open")) fillAll(n, n.el);
  }

  // The answer is here: the line folds away, or stays while it is open and being read.
  function endWorkNote(row) {
    const n = row?._note;
    const el = n?.el;
    if (!el) return;
    n.done = true;
    if (el.classList.contains("open")) {
      n.shown = n.list.filter(note => note.trim() !== row._kept);   // this step's text was the reply, not a note
      fillAll(n, el);
      return;
    }
    n.el = null;
    el.classList.add("leaving");
    setTimeout(() => el.remove(), LEAVE_MS);
  }

  // An update was sent mid-task: the reply starts over under it.
  function resetWorkNote(row) {
    if (!row) return;
    row._note?.el?.remove();
    row._note = null;
    row._toolsRan = false;
    row._kept = "";
    row._answerAt = -1;
  }
  return { stepIsNote, paintWorkNote, endWorkNote, resetWorkNote };
};
