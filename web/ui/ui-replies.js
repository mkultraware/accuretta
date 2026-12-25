/* SPDX-License-Identifier: AGPL-3.0-only */
/* replies: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["replies"] = ({ state, wbClock, wbDecorateFileRefs, wbDuration }) => {
  // No header above replies: the think line already says how long it took and
  // the composer names the model. The model and duration are still recorded
  // on the message for the sidebar row and the line under the reply.
  function wbLiveModel() { return state.settings?.model || state.loadedModel || ""; }
  function wbDecorateLiveRow(row) {
    if (row) row._wbModel = wbLiveModel();
  }
  // The line under a reply: when it was done and how long it took, then its tokens and
  // speed. A phone has room for one half at a time (phone.css); a tap swaps them.
  function wbReplyLine(when, sum) {
    return `<span class="m-line">${[when && `<span class="m-when">${when}</span>`, when && sum && '<span class="m-comma">, </span>',
      sum && `<span class="m-sum">${sum}</span>`].filter(Boolean).join("")}</span>`;
  }
  document.addEventListener("click", (event) => {
    const line = event.target.closest?.(".bubble-meta");
    if (line?.querySelector(".m-when") && line.querySelector(".m-sum")) line.classList.toggle("shows-sum");
  });
  function wbFinishLiveRow(row, msg) {
    if (!row) return;
    const secs = row._workStart ? Math.max(1, Math.round((Date.now() - row._workStart) / 1000)) : 0;
    if (msg) {
      if (row._wbModel && !msg.model) msg.model = row._wbModel;
      if (secs && !msg._worked_s) msg._worked_s = secs;
    }
    const finished = `${wbClock(Math.floor(Date.now() / 1000))}${secs ? `, ${wbDuration(secs)}` : ""}`;
    row.dataset.wbFinished = finished;
    const meta = row.querySelector(".bubble-meta");
    if (meta && !meta.dataset.done) {
      meta.dataset.done = "1";
      const rest = meta.textContent.replace(/streaming…?/i, "").trim();
      meta.innerHTML = wbReplyLine(finished, /tokens/.test(rest) ? rest : "");
    }
    // The final bubble is re-rendered in the finish batch; decorate after it.
    requestAnimationFrame(() => requestAnimationFrame(() => wbDecorateFileRefs(row.querySelector(".bubble.agent"))));
  }
  return { wbLiveModel, wbDecorateLiveRow, wbFinishLiveRow, wbReplyLine };
};
