/* SPDX-License-Identifier: AGPL-3.0-only */
/* task-progress panel: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["task-progress"] = ({ esc, state }) => {
  // A checklist driven by the `plan` event that the update_plan tool emits.
  function _inlinePlanHost() {
    const liveCol = state?.liveTurn?.row?.querySelector?.(".bubble-col");
    if (liveCol && liveCol.isConnected) return liveCol;
    const rows = document.querySelectorAll("#chat-inner > .bubble-row:not(.user) > .bubble-col");
    if (rows.length) return rows[rows.length - 1];
    return document.getElementById("chat-inner") || document.querySelector(".center");
  }

  // Safely return a docked .tool-stack back to its owning .bubble-col before
  // moving, minimizing, folding, hiding, or removing #plan-panel.
  function _undockPlanTools(panel) {
    if (!panel) return;
    const stack = panel._dockedStack;
    const owner = panel._dockedHost;
    panel._dockedStack = null;
    panel._dockedHost = null;
    if (!stack || !owner || !owner.isConnected) return;
    if (stack.parentElement === owner) return;
    const bubble = owner.querySelector(":scope > .bubble");
    if (panel.parentElement === owner && panel.nextSibling) {
      owner.insertBefore(stack, panel.nextSibling);
    } else if (bubble) {
      owner.insertBefore(stack, bubble);
    } else {
      owner.appendChild(stack);
    }
  }

  // Dock the active turn's .tool-stack inside the plan card (under the steps,
  // borderless). Only a minimized or hidden plan leaves it outside.
  function _syncPlanToolDock(panel, host) {
    if (!panel) return;
    const wantInside = !!host && host.classList?.contains("bubble-col")
      && panel.parentElement === host
      && !panel.classList.contains("d-plan-minimized")
      && !panel.classList.contains("plan-hidden");   // finished, steps and tools fold together

    if (!wantInside) {
      _undockPlanTools(panel);
      return;
    }
    const slot = panel.querySelector(":scope > .plan-body > .plan-tool-slot");
    if (!slot) return;
    // If we previously docked a different turn's stack, return it first.
    if (panel._dockedHost && panel._dockedHost !== host) _undockPlanTools(panel);
    const stack = panel._dockedStack || host.querySelector(":scope > .tool-stack");
    if (!stack) return;
    if (stack.parentElement !== slot) slot.appendChild(stack);
    panel._dockedStack = stack;
    panel._dockedHost = host;
  }

  /** Keep #plan-panel inside the active turn, right after its .think-line. */
  function _reparentPlan() {
    const panel = document.getElementById("plan-panel");
    if (!panel) return;
    const host = _inlinePlanHost();
    if (host) {
      if (panel._dockedHost && panel._dockedHost !== host) _undockPlanTools(panel);
      panel.style.left = "";
      panel.style.top = "";
      panel.style.right = "";
      const think = host.querySelector(":scope > .think-line");
      const stack = host.querySelector(":scope > .tool-stack");
      if (think && think.nextSibling !== panel) {
        think.after(panel);
      } else if (!think && stack && stack.previousSibling !== panel) {
        host.insertBefore(panel, stack);
      } else if (panel.parentElement !== host) {
        host.prepend(panel);
      }
    }
    panel.classList.remove("plan-in-chat", "collapsed");
    panel.classList.add("plan-inline-desktop");
    _syncPlanToolDock(panel, host);
  }

  // Reflect the plan panel's presence/visibility on the topbar toggle button.
  function setPlanBtn(active) {
    const btn = document.getElementById("btn-toggle-plan");
    if (btn) {
      btn.classList.toggle("active", !!active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
    const panel = document.getElementById("plan-panel");
    if (panel) _syncPlanToolDock(panel, _inlinePlanHost());
  }

  // "n/N" where n rolls: the old digit slides up and out as the new one rises in.
  function _setPlanCount(panel, done, total) {
    const num = panel.querySelector(".plan-count-num");
    const tot = panel.querySelector(".plan-count-tot");
    if (!num || !tot) return;
    tot.textContent = `/${total}`;
    const cur = num.querySelector(".pcn:not(.pcn-out)");
    if (cur && cur.textContent === String(done)) return;
    const next = document.createElement("span");
    next.className = cur ? "pcn pcn-in" : "pcn";
    next.textContent = String(done);
    if (cur) {
      cur.classList.add("pcn-out");
      setTimeout(() => cur.remove(), 420);
    }
    num.appendChild(next);
  }

  function _syncDesktopPlanMeta(panel, steps) {
    if (!panel) return;
    const total = steps.length;
    const done = steps.filter(s => s.status === "done").length;
    const complete = total > 0 && done === total;

    const doneLabel = panel.querySelector(".plan-done-label");
    if (doneLabel) doneLabel.textContent = `Completed ${total} step${total === 1 ? "" : "s"}${panel.dataset.took || ""}`;

    const minCount = panel.querySelector(".plan-d-min-count");
    if (minCount) minCount.textContent = `${done}/${total}`;

    // Auto-fold desktop plan once all steps finish (unless user explicitly opened it).
    if (complete && !panel.dataset.desktopCompleted) {
      panel.dataset.desktopCompleted = "1";
      panel.classList.remove("d-plan-minimized");
      panel.classList.add("d-plan-folded");
    } else if (!complete) {
      delete panel.dataset.desktopCompleted;
      panel.classList.remove("d-plan-folded");
    }
  }

  function renderPlanPanel(steps) {
    let panel = document.getElementById("plan-panel");
    const isNew = !panel;
    // no plan over the empty screen (a second device may open a chat before its first words arrive)
    if (!steps || !steps.length || document.querySelector("#chat-inner > .welcome-screen")) {
      if (panel) {
        _undockPlanTools(panel);
        panel.remove();
      }
      setPlanBtn(false);
      return;
    }
    if (!panel) {
      panel = document.createElement("div");
      panel.id = "plan-panel";
      panel.innerHTML = `
        <button class="plan-done-bar" type="button" aria-expanded="false">
          <i class="ph ph-check plan-done-check" aria-hidden="true"></i>
          <span class="plan-done-label"></span>
          <i class="ph ph-caret-right plan-done-chev" aria-hidden="true"></i>
          <span class="plan-done-now" aria-hidden="true"><span class="think-title"></span></span>
        </button>
        <div class="plan-head">
          <span class="plan-status" aria-hidden="true"><span class="plan-spin"></span><i class="ph-fill ph-check-circle"></i></span>
          <span class="plan-title">Plan</span>
          <span class="plan-count" aria-live="polite"><span class="plan-count-num"></span><span class="plan-count-tot"></span></span>
          <button class="plan-min" type="button" title="Collapse"><i class="ph ph-caret-up"></i></button>
          <button class="plan-close" type="button" title="Hide"><i class="ph ph-x"></i></button>
        </div>
        <div class="plan-body">
          <button class="plan-d-min" type="button" aria-expanded="true" title="Minimize plan to current step">
            <span class="plan-d-min-count"></span>
            <i class="ph ph-caret-up plan-d-min-chev" aria-hidden="true"></i>
          </button>
          <div class="plan-steps"></div>
          <div class="plan-tool-slot"></div>
        </div>`;
      (document.querySelector(".center") || document.body).appendChild(panel);
      panel.classList.add("plan-in-chat");

      panel.querySelector(".plan-min").addEventListener("click", () => panel.classList.toggle("collapsed"));
      panel.querySelector(".plan-d-min").addEventListener("click", (e) => {
        e.stopPropagation();
        const min = panel.classList.toggle("d-plan-minimized");
        const btn = panel.querySelector(".plan-d-min");
        btn?.setAttribute("aria-expanded", String(!min));
        btn?.setAttribute("title", min ? "Expand all plan steps" : "Minimize plan to current step");
        _syncPlanToolDock(panel, _inlinePlanHost());
      });
      panel.querySelector(".plan-done-bar").addEventListener("click", () => {
        const folded = panel.classList.toggle("d-plan-folded");
        panel.querySelector(".plan-done-bar")?.setAttribute("aria-expanded", String(!folded));
        _syncPlanToolDock(panel, _inlinePlanHost());
      });
      // Close hides (not removes) so the topbar Plan button can bring it back
      // within the same turn. Rescue any docked tool stack first.
      panel.querySelector(".plan-close").addEventListener("click", () => {
        panel.classList.add("plan-hidden");
        _undockPlanTools(panel);
        setPlanBtn(false);
      });
      setPlanBtn(true);   // auto-pop on first plan of the turn
    }
    const done = steps.filter(s => s.status === "done").length;
    // The last step done: the card folds into one line, and what it held goes with it.
    const settle = done === steps.length && !panel.dataset.desktopCompleted
      ? window.Acc.steady?.foldPlan(panel) : null;
    _setPlanCount(panel, done, steps.length);
    panel.classList.toggle("plan-complete", done === steps.length);
    // Rows are updated in place while the step list is the same, so a step
    // changing state animates (icon swap, strike drawn across) instead of the
    // whole list being replaced.
    const stepsWrap = panel.querySelector(".plan-steps") || panel.querySelector(".plan-body");
    const titles = steps.map(s => String(s.title || ""));
    const sameList = stepsWrap._titles && stepsWrap._titles.length === titles.length
      && stepsWrap._titles.every((t, i) => t === titles[i]);
    if (!sameList) {
      const note = stepsWrap.querySelector(":scope > .work-note");
      stepsWrap.innerHTML = titles.map(t =>
        `<div class="plan-step"><span class="plan-ico" aria-hidden="true">` +
        `<i class="ph ph-circle"></i><i class="ph ph-arrow-circle-right"></i><span class="plan-dots"><i></i><i></i><i></i><i></i></span><i class="ph ph-check"></i>` +
        `</span><span class="plan-text"><span class="plan-label">${esc(t)}</span></span><span class="plan-note"></span></div>`).join("");
      stepsWrap._titles = titles;
      if (note) stepsWrap._note = note;   // back under the step the new list is at
    }
    const rows = stepsWrap.querySelectorAll(":scope > .plan-step");
    let hasActive = false;
    steps.forEach((s, i) => {
      const st = s.status === "done" ? "done" : (s.status === "active" ? "active" : "pending");
      if (st === "active") hasActive = true;
      if (rows[i] && !rows[i].classList.contains(`is-${st}`)) rows[i].className = `plan-step is-${st}`;
    });
    // Fallback current marker when minimized if no step is explicitly marked active.
    if (!hasActive && rows.length) {
      const pick = [...rows].find(r => r.classList.contains("is-pending")) || rows[rows.length - 1];
      [...rows].forEach(r => r.classList.toggle("is-current-fallback", r === pick));
    } else {
      [...rows].forEach(r => r.classList.remove("is-current-fallback"));
    }
    if (stepsWrap._note) {
      [...rows].find(r => r.matches(".is-active, .is-current-fallback"))?.after(stepsWrap._note);
      stepsWrap._note = null;
    }
    _syncDesktopPlanMeta(panel, steps);
    // Ensure it's in the right container after an update (e.g. if preview was
    // toggled between plan events).
    _reparentPlan();
    syncPlanState();
    panel._noteRoom = isNew ? window.Acc.noteIntoPlan?.(panel) || 0 : 0;
    // The thinking folds away with the steps: while it goes on, the one line says so.
    const think = panel.parentElement?.querySelector(":scope > .think-line:not(.done)");
    if (think && state.liveTurn?.row?.contains(panel)) window.Acc.sayThinking?.(think);
    settle?.();
  }

  // The current step says when it waits for an answer, or where a task stopped.
  function syncPlanState() {
    const panel = document.getElementById("plan-panel");
    if (!panel) return;
    const chatId = state.liveTurn?.chatId;
    const stopped = !!panel.closest(".bubble-row")?.classList.contains("was-stopped");
    const waiting = !stopped && !!chatId
      && [...(state.approvals?.values() || [])].some(a => !a.chat_id || a.chat_id === chatId);
    const complete = panel.classList.contains("plan-complete");
    panel.dataset.state = complete ? "done" : stopped ? "stopped" : waiting ? "waiting" : "working";
    const rows = [...panel.querySelectorAll(".plan-step")];
    const current = rows.find(r => r.classList.contains("is-active")) || rows.find(r => r.classList.contains("is-current-fallback"));
    for (const row of rows) {
      const note = row.querySelector(".plan-note");
      const text = complete || row !== current ? "" : stopped ? "Stopped here" : waiting ? "Waiting for you" : "";
      if (note && note.textContent !== text) note.textContent = text;
    }
  }
  // Called when the turn ends: the folded line then says how long it took.
  function planTook(row, secs) {
    const panel = document.getElementById("plan-panel");
    if (!panel || !(secs > 0) || !row?.contains(panel)) return;
    panel.dataset.took = secs >= 60 ? ` in ${Math.floor(secs / 60)} min ${secs % 60} s` : ` in ${secs} s`;
    const label = panel.querySelector(".plan-done-label");
    const total = panel.querySelectorAll(".plan-step").length;
    if (label) label.textContent = `Completed ${total} step${total === 1 ? "" : "s"}${panel.dataset.took}`;
  }
  window.Acc.syncPlanState = syncPlanState;
  window.Acc.planTook = planTook;
  return { setPlanBtn, renderPlanPanel };
};
