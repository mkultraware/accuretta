/* SPDX-License-Identifier: AGPL-3.0-only */
/* task-progress panel: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["task-progress"] = ({ esc, isMobile, state }) => {
  // A checklist driven by the `plan` event that the update_plan tool emits.
  const phoneQuery = window.matchMedia("(max-width: 600px)");
  const isPhone = () => phoneQuery.matches;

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

  // Dock the active turn's .tool-stack inside the expanded desktop plan box
  // (under the steps, borderless). Only when the plan is minimized, folded,
  // hidden, or on phones does the tool box live outside the plan box.
  function _syncPlanToolDock(panel, host) {
    if (!panel) return;
    const wantInside = !isPhone()
      && !!host && host.classList?.contains("bubble-col")
      && panel.parentElement === host
      && !panel.classList.contains("d-plan-minimized")
      && !panel.classList.contains("plan-hidden")
      && !(panel.classList.contains("plan-complete") && panel.classList.contains("d-plan-folded"));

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

  /** Keep #plan-panel inline inside the active turn on both phones and desktop.
   *  Phones place it before .think-line (.plan-inline-mobile, untouched);
   *  desktop places it right after .think-line (.plan-inline-desktop) with
   *  minimize toggle and nested .tool-stack when expanded. */
  function _reparentPlan() {
    const panel = document.getElementById("plan-panel");
    if (!panel) return;
    const host = _inlinePlanHost();
    if (isPhone()) {
      _undockPlanTools(panel);
      if (host) {
        panel.style.left = "";
        panel.style.top = "";
        panel.style.right = "";
        const anchor = host.querySelector(":scope > .think-line") || host.firstChild;
        if (panel.parentElement !== host) {
          if (anchor) host.insertBefore(panel, anchor);
          else host.appendChild(panel);
        }
      }
      panel.classList.remove("plan-in-chat", "plan-inline-desktop", "d-plan-folded", "d-plan-minimized", "collapsed");
      panel.classList.add("plan-inline-mobile");
      return;
    }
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
    panel.classList.remove("plan-in-chat", "plan-inline-mobile", "m-plan-expanded", "collapsed");
    panel.classList.add("plan-inline-desktop");
    _syncPlanToolDock(panel, host);
  }
  phoneQuery.addEventListener?.("change", _reparentPlan);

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

  function makePanelDraggable(panel) {
    const head = panel.querySelector(".plan-head");
    if (!head) return;
    head.style.cursor = "grab";
    
    let isDragging = false;
    let startX, startY;
    let initialLeft, initialTop;
    
    head.addEventListener("mousedown", (e) => {
      if (isPhone() || e.target.closest("button") || e.target.closest("i")) return;
      isDragging = true;
      head.style.cursor = "grabbing";
      
      startX = e.clientX;
      startY = e.clientY;
      initialLeft = panel.offsetLeft;
      initialTop = panel.offsetTop;
      
      e.preventDefault();
      
      const onMouseMove = (moveEvent) => {
        if (!isDragging) return;
        const dx = moveEvent.clientX - startX;
        const dy = moveEvent.clientY - startY;
        panel.style.left = `${initialLeft + dx}px`;
        panel.style.top = `${initialTop + dy}px`;
        panel.style.right = "auto";
      };
      
      const onMouseUp = () => {
        isDragging = false;
        head.style.cursor = "grab";
        document.removeEventListener("mousemove", onMouseMove);
        document.removeEventListener("mouseup", onMouseUp);
      };
      
      document.addEventListener("mousemove", onMouseMove);
      document.addEventListener("mouseup", onMouseUp);
    });
    
    head.addEventListener("touchstart", (e) => {
      if (isPhone() || e.target.closest("button") || e.target.closest("i")) return;
      const touch = e.touches[0];
      isDragging = true;
      
      startX = touch.clientX;
      startY = touch.clientY;
      initialLeft = panel.offsetLeft;
      initialTop = panel.offsetTop;
      
      const onTouchMove = (moveEvent) => {
        if (!isDragging) return;
        const touchMove = moveEvent.touches[0];
        const dx = touchMove.clientX - startX;
        const dy = touchMove.clientY - startY;
        panel.style.left = `${initialLeft + dx}px`;
        panel.style.top = `${initialTop + dy}px`;
        panel.style.right = "auto";
      };
      
      const onTouchEnd = () => {
        isDragging = false;
        document.removeEventListener("touchmove", onTouchMove);
        document.removeEventListener("touchend", onTouchEnd);
      };
      
      document.addEventListener("touchmove", onTouchMove, { passive: false });
      document.addEventListener("touchend", onTouchEnd);
    });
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
    if (doneLabel) doneLabel.textContent = `Completed ${total} step${total === 1 ? "" : "s"}`;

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
    if (!steps || !steps.length) {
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
      panel.addEventListener("click", (e) => {
        if (!isPhone() || e.target.closest("button")) return;
        panel.classList.toggle("m-plan-expanded");
      });
      makePanelDraggable(panel);
      if (!isPhone() && typeof isMobile === "function" && isMobile()) panel.classList.add("collapsed");
      setPlanBtn(true);   // auto-pop on first plan of the turn
    }
    const done = steps.filter(s => s.status === "done").length;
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
      stepsWrap.innerHTML = titles.map(t =>
        `<div class="plan-step"><span class="plan-ico" aria-hidden="true">` +
        `<i class="ph ph-circle"></i><i class="ph ph-arrow-circle-right"></i><span class="plan-dots"><i></i><i></i><i></i><i></i></span><i class="ph-fill ph-check-circle"></i>` +
        `</span><span class="plan-text"><span class="plan-label">${esc(t)}</span></span></div>`).join("");
      stepsWrap._titles = titles;
    }
    const rows = stepsWrap.children;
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
    _syncDesktopPlanMeta(panel, steps);
    // Ensure it's in the right container after an update (e.g. if preview was
    // toggled between plan events).
    _reparentPlan();
  }
  return { setPlanBtn, renderPlanPanel };
};
