/* SPDX-License-Identifier: AGPL-3.0-only */
/* utilities: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["utilities"] = ({
  $, api, isMobile, refreshContextStats, renderStatus, shortenModelName, state, wbLiveModel,
}) => {
  // Composer notification tabs. Keyed notices replace an older copy.
  const _toasts = new Map();

  // A notice is one line above the message box: a mark, one of four words, and the message.
  const NOTICE_WORDS = { run: "Working", ok: "Done", ask: "Approval required", info: "Notice", warn: "Notice", err: "Notice" };
  const NOTICE_MS = 5000;

  function showDeckToast(msg, kind, ms = NOTICE_MS, key = null, html = false, acts = null, onClose = null) {
    const deck = $("#revealer-deck");
    if (!deck) return null;

    const previous = key ? _toasts.get(key) : null;
    const row = previous?.isConnected ? previous : document.createElement("div");
    clearTimeout(row._dismissTimer);
    clearTimeout(row._removeTimer);
    // A notice updated in place keeps its spot in the strip (strip-* classes),
    // so progress text doesn't replay the line's entrance on every update.
    const stripClasses = [...row.classList].filter(c => c.startsWith("strip-"));
    row.className = `revealer-card notifications ${kind}`;
    row.classList.add(...stripClasses);
    row.dataset.cardType = "notifications";

    const cleanMsg = html ? String(msg) : esc(String(msg));
    row.innerHTML = `
      <div class="status-tab-primary">
        <div class="status-tab-left">
          <span class="status-dot ${kind}"></span>
          <span class="status-env-badge">${NOTICE_WORDS[kind] || "Notice"}</span>
          <span class="status-task-title" title="${cleanMsg.replace(/<[^>]*>/g, '')}">${cleanMsg}</span>
        </div>
        <div class="status-tab-right">
          ${(acts || []).map((act, n) => `<button type="button" class="notice-act" data-n="${n}">${esc(act.label)}</button>`).join("")}
          <button type="button" class="strip-dismiss" data-act="dismiss" title="Dismiss" aria-label="Dismiss"><i class="ph ph-x" aria-hidden="true"></i></button>
        </div>
      </div>
    `;

    const removeRow = () => {
      row.remove();
      if (key && _toasts.get(key) === row) _toasts.delete(key);
      _syncDeckStack();
      if (deck.children.length === 0) deck.innerHTML = "";
    };
    // Fade the notice out of the strip, then take it out.
    const closeRow = () => {
      if (!row.isConnected || row.classList.contains("fade-out")) return;
      row.classList.add("fade-out");
      row._removeTimer = setTimeout(removeRow, 180);
    };
    const dismissBtn = row.querySelector('[data-act="dismiss"]');
    if (dismissBtn) {
      dismissBtn.onclick = (e) => {
        e.stopPropagation();
        closeRow();
        onClose?.();
      };
    }
    row.querySelectorAll(".notice-act").forEach(button => {
      button.onclick = (e) => {
        e.stopPropagation();
        closeRow();
        acts[Number(button.dataset.n)].run?.();
      };
    });

    // Insert into deck
    const firstDeckCard = [...deck.children].find((child) => !child.classList.contains("notifications"));
    if (firstDeckCard) deck.insertBefore(row, firstDeckCard);
    else deck.appendChild(row);
    _syncDeckStack();

    // Work in progress stays until it ends; a line with a button stays until it is answered.
    if (ms) row._dismissTimer = setTimeout(closeRow, ms);

    if (key) _toasts.set(key, row);
    return row;
  }

  // In the unified docked tab, avoid stacked floating card depth layers
  function _syncDeckStack() {
    const deck = $("#revealer-deck");
    if (!deck) return;
    const notes = [...deck.querySelectorAll(".revealer-card.notifications:not(.fade-out)")];
    // Keep only the front notice visible if multiple arrive; older ones hide without depth stacking
    notes.forEach((el, i) => {
      if (i === 0) {
        el.style.display = "";
      } else {
        el.style.display = "none";
      }
    });
  }

  // Settings is a window over the composer, so while it is open the newest
  // notice also shows in its bottom bar, left of Save. The composer keeps its
  // own copy for after the window closes.
  function showSettingsNotice(msg, kind, ms, key, html) {
    const drawer = document.getElementById("settings-drawer");
    const bar = drawer?.querySelector(".settings-savebar");
    if (!bar || !drawer.classList.contains("open")) return;
    let line = bar.querySelector(".settings-notice");
    if (!line) {
      line = document.createElement("div");
      line.className = "settings-notice";
      line.setAttribute("role", "status");
      line.setAttribute("aria-live", "polite");
      line.innerHTML = '<span class="status-dot"></span><b class="settings-notice-word"></b><span class="settings-notice-text"></span>';
      bar.prepend(line);
    }
    const tone = NOTICE_WORDS[kind] ? kind : "info";
    const text = line.querySelector(".settings-notice-text");
    if (html) text.innerHTML = msg; else text.textContent = msg;
    text.title = text.textContent;
    line.querySelector(".status-dot").className = `status-dot ${tone}`;
    line.querySelector(".settings-notice-word").textContent = NOTICE_WORDS[tone];
    line.dataset.kind = tone;
    line.dataset.key = key || "";
    line.classList.add("is-shown");
    clearTimeout(line._timer);
    line._timer = setTimeout(() => line.classList.remove("is-shown"), ms);
  }

  function hideSettingsNotice(key) {
    const line = document.querySelector("#settings-drawer .settings-notice");
    if (!line || !key || line.dataset.key !== key) return;
    clearTimeout(line._timer);
    line.classList.remove("is-shown");
  }

  // A notice with buttons: { text, kind, key, acts: [{ label, run }], onClose }.
  function notice({ text, kind = "info", key = null, acts = null, onClose = null }) {
    showSettingsNotice(text, kind, NOTICE_MS, key, false);
    return showDeckToast(text, kind, acts ? 0 : NOTICE_MS, key, false, acts, onClose);
  }
  window.Acc.notice = notice;

  function toast(msg, kind = "info", ms = NOTICE_MS, key = null, html = false) {
    msg = String(msg ?? "");
    ms = Math.max(ms, NOTICE_MS);
    // "Loading…" and the like is work going on, not a message that is done.
    if (kind === "info" && (ms > 60000 || /(…|\.\.\.)\s*$/.test(msg.replace(/<[^>]*>/g, "")))) kind = "run";
    // Only `.toast.err` has an error style; `"error"` was passed at ~12 call
    // sites and silently rendered with the neutral accent dot. Normalize it.
    if (kind === "error") kind = "err";
    showSettingsNotice(msg, kind, ms, key, html);
    if (kind === "err") {
      triggerComposerStatus("error");
    } else if (msg.includes("auto-tuned") || msg.includes("auto-tune")) {
      triggerComposerStatus("autotuned");
    } else if (msg.includes("loaded") || msg.includes("ready")) {
      triggerComposerStatus("loaded");
    }

    // Route ordinary status messages into the narrow tab above the composer.
    const deck = $("#revealer-deck");
    if (deck) {
      const deckRow = showDeckToast(msg, kind, ms, key, html);
      if (deckRow) return deckRow;
    }

    let host = document.getElementById("toast-host");
    if (!host) {
      host = document.createElement("div");
      host.id = "toast-host";
      // Anchor toasts on the composer-wrap so they pop up from behind the prompt
      // box; pages without a composer fall back to body.
      const anchor = document.querySelector(".composer-wrap") || document.body;
      anchor.appendChild(host);
    }
    if (key && _toasts.has(key)) {
      try { _toasts.get(key).remove(); } catch {}
      _toasts.delete(key);
    }
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    
    const iconMap = {
      info: '<i class="ph ph-info toast-ico"></i>',
      ok: '<i class="ph ph-check-circle toast-ico" style="color:var(--good)"></i>',
      warn: '<i class="ph ph-warning toast-ico" style="color:var(--warn)"></i>',
      err: '<i class="ph ph-x-circle toast-ico" style="color:var(--bad)"></i>'
    };
    const iconHtml = iconMap[kind] != null ? iconMap[kind] : iconMap.info;
    const cleanMsg = html ? msg : esc(msg);
    el.innerHTML = `${iconHtml}<span class="toast-text">${cleanMsg}</span>`;

    host.appendChild(el);
    if (key) _toasts.set(key, el);
    setTimeout(() => {
      el.classList.add("leaving");
      setTimeout(() => { try { el.remove(); } catch {} if (key && _toasts.get(key) === el) _toasts.delete(key); }, 250);
    }, ms);
    return el;
  }

  function triggerComposerStatus(status) {
    const comp = document.querySelector(".composer");
    if (!comp) return;
    comp.classList.remove("status-loaded", "status-autotuned", "status-error");
    if (status === "loaded") {
      comp.classList.add("status-loaded");
      setTimeout(() => comp.classList.remove("status-loaded"), 2200);
    } else if (status === "autotuned") {
      comp.classList.add("status-autotuned");
      setTimeout(() => comp.classList.remove("status-autotuned"), 2200);
    } else if (status === "error") {
      comp.classList.add("status-error");
      setTimeout(() => comp.classList.remove("status-error"), 5000);
    }
  }

  // A big model takes minutes to load. A phone drops a request that long, or one its
  // screen locked on, while the PC carries on: ask the PC how the load went instead.
  async function followModelLoad(modelPath) {
    const error = new Error("No response from the PC. Check the connection and try again.");
    for (let unanswered = 0; unanswered < 20;) {
      await new Promise(done => setTimeout(done, 1500));
      let load;
      try { load = await api("/api/models/load"); unanswered = 0; } catch { unanswered += 1; continue; }
      if (load?.path !== modelPath) throw error;   // it never reached the PC
      state.modelLoad = load;
      if (load.state !== "loading") return { ok: load.state === "ready", ready: load.state === "ready", error: load.error };
    }
    throw error;
  }

  async function requestModelLoad(modelPath) {
    const result = await api("/api/models/load", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: modelPath }),
    }).catch(() => followModelLoad(modelPath));
    if (!result?.ok || !result?.ready) {
      throw new Error(result?.error || "llama-server did not report the model ready");
    }
    // The context ring caches the server's context size, so drop it and re-read
    // from the freshly started server.
    state._ctxCapacity = 0;
    await refreshContextStats();
    renderStatus();
    return result;
  }

  const UPDATE_DISMISS_KEY = "accuretta:dismissed-update";
  let updateCheckTimer = null;

  function showAppUpdateCard(status) {
    const release = status?.release;
    const version = String(release?.version || "").trim();
    if (!status?.available || !version || !release?.url) return;
    try {
      if (localStorage.getItem(UPDATE_DISMISS_KEY) === version) return;
    } catch {}
    // An installer build updates by running the new installer; a git checkout
    // follows the release page's steps.
    const url = (status.install_type === "installer" && release.installer_url) || release.url;
    const seen = () => { try { localStorage.setItem(UPDATE_DISMISS_KEY, version); } catch {} };
    notice({
      text: `Accuretta ${version} is available.`, key: "app-update",
      acts: [{ label: "Download", run: () => window.open(url, "_blank", "noopener,noreferrer") }], onClose: seen,
    });
  }

  async function checkForAppUpdate() {
    try {
      showAppUpdateCard(await api("/api/app-update"));
    } catch (error) {
      console.debug("update check skipped:", error);
    }
  }

  function initAppUpdateCheck() {
    setTimeout(checkForAppUpdate, 1400);
    if (updateCheckTimer) clearInterval(updateCheckTimer);
    updateCheckTimer = setInterval(checkForAppUpdate, 12 * 60 * 60 * 1000);
  }

  function compactionRowFor(chatId) {
    const row = state.compactionRows.get(chatId);
    if (row?.isConnected) return row;
    state.compactionRows.delete(chatId);
    return null;
  }

  function removeCompactionRow(chatId, row) {
    if (!row) return;
    clearTimeout(row._safetyTimer);
    clearTimeout(row._removeTimer);
    if (state.compactionRows.get(chatId) === row) state.compactionRows.delete(chatId);
    closeChatLine(row);
  }

  // A line between the messages (memory made room, a skill is saved) opens and closes
  // softly. The reply that is running stays where it is: scrollToBottom sees to that.
  function openChatLine(row) {
    window.Acc.steady?.open(row);
    scrollToBottom();
  }
  function closeChatLine(row) {
    row.classList.add("is-leaving");
    if (window.Acc.steady) window.Acc.steady.close(row, () => row.remove());
    else row.remove();
  }

  function compactStatsLabel(stats) {
    if (!stats) return "history condensed into the session summary";
    const msgs = Number(stats.folded) || 0;
    let tok = "";
    if (Number.isFinite(stats.folded_tokens) && stats.folded_tokens > 0) {
      const t = stats.folded_tokens;
      tok = ` · ~${t >= 1000 ? (t / 1000).toFixed(1) + "K" : t} tokens`;
    }
    return `compacted · ${msgs} msgs${tok}`;
  }

  function buildFoldDivider(stats, opts) {
    const el = opts && opts.el || document.createElement("div");
    el.className = "compaction-inline-row is-divider";
    if (opts && opts.chatId) el.dataset.chatId = opts.chatId;
    if (opts && opts.persistent !== false) el.dataset.foldDivider = "1";
    el.setAttribute("role", "note");
    el.innerHTML = `<span class="fold-line" aria-hidden="true"></span>` +
      `<span class="fold-label">${esc(compactStatsLabel(stats))}</span>` +
      `<span class="fold-line" aria-hidden="true"></span>`;
    return el;
  }

  // Model-switch divider: same faint line · label · line as the fold divider.
  // Each reply records the model that wrote it (msg.model, the GGUF stem), so
  // the break is derived on render: it goes just before the turn whose reply
  // came from a different model than the reply before it.
  function modelSwitchLabel(model) {
    const short = shortenModelName(model);
    return `switched model · ${short || model}`;
  }

  function buildModelSwitchDivider(model) {
    const el = document.createElement("div");
    el.className = "compaction-inline-row is-divider is-model-switch";
    el.setAttribute("role", "note");
    el.innerHTML = `<span class="fold-line" aria-hidden="true"></span>` +
      `<span class="fold-label"><i class="ph ph-shuffle" aria-hidden="true"></i>${esc(modelSwitchLabel(model))}</span>` +
      `<span class="fold-line" aria-hidden="true"></span>`;
    return el;
  }

  // Map of visible-message index -> new model, for each place a reply's model
  // differs from the previous reply's. The index is the first message after
  // the previous reply (the user turn the new model answered).
  function modelSwitchPoints(messages) {
    const points = new Map();
    let prevModel = "";
    let lastReplyIdx = -1;
    (messages || []).forEach((m, i) => {
      if (m.role !== "assistant") return;
      if (m.model) {
        if (prevModel && m.model !== prevModel) points.set(lastReplyIdx + 1, m.model);
        prevModel = m.model;
      }
      lastReplyIdx = i;
    });
    return points;
  }

  // Stem of the model now loaded, in the same form replies record.
  function liveModelStem() {
    const path = String(state.settings?.model_path || "");
    if (path) return path.split(/[\\/]/).pop().replace(/\.gguf$/i, "").slice(0, 80);
    return wbLiveModel();
  }

  // Right after a model load, show the break at the end of the open chat
  // (before the next message) if its last reply came from another model.
  // Switching back to that model takes it away again. Once the new model
  // replies, the rendered history carries the same divider at the same place.
  function syncLiveModelSwitchDivider() {
    const inner = $("#chat-inner");
    if (!inner) return;
    inner.querySelectorAll(":scope > .is-model-switch.is-live").forEach(el => el.remove());
    if (!state.messages?.length) return;
    let last = "";
    for (let i = state.messages.length - 1; i >= 0; i--) {
      const m = state.messages[i];
      if (m.role === "assistant" && m.model) { last = m.model; break; }
    }
    const now = liveModelStem();
    if (!last || !now || last === now) return;
    const rows = inner.querySelectorAll(":scope > .bubble-row");
    const lastRow = rows[rows.length - 1];
    if (!lastRow) return;
    const divider = buildModelSwitchDivider(now);
    divider.classList.add("is-live");
    lastRow.after(divider);
  }

  // The chat record also stores intermediate assistant turns and tool results
  // for the bridge's replay; only these render. A reply that a mid-answer update
  // cut short (_steer_partial) is internal for the bridge but shown, since the
  // user watched it being written.
  function isRenderedMessage(m) {
    return !!m && (m.role === "user" || m.role === "assistant"
      || (m.role === "system" && m._note)) && (!m._internal || !!m._steer_partial);
  }

  // Visible-message index of the fold boundary for a raw chat record.
  // summary_through points into the raw message list (internal assistants and
  // tool results included), but only visible user/assistant messages render, so
  // the divider goes after the last visible message before the boundary.
  function foldBoundaryVisibleIdx(chat) {
    if (!chat || !chat.messages) return { idx: -1, stats: null };
    const mark = chat.fold_mark || null;
    const through = mark ? Number(mark.through) : (Number(chat.summary_through) || 0);
    if (!through) return { idx: -1, stats: null };
    let idx = 0;
    for (let i = 0; i < Math.min(through, chat.messages.length); i++) {
      const m = chat.messages[i];
      if ((m.role === "user" || m.role === "assistant") && isRenderedMessage(m)) idx++;
    }
    return { idx, stats: mark };
  }

  // Insert the durable fold divider straight from stored state when there is no
  // live working row to settle (the start event was missed on a reconnect, or
  // the page loaded mid-fold). Mirrors the anchor logic in renderMessages so
  // the divider lands at the same visible boundary.
  function insertFoldDivider(chatId, stats) {
    if (!chatId || chatId !== state.chatId) return null;
    const inner = $("#chat-inner");
    if (!inner || !(state.foldBoundaryIdx > 0)) return null;
    const escId = String(chatId).replace(/["\\]/g, "\\$&");
    if (inner.querySelector(`.compaction-inline-row.is-divider[data-chat-id="${escId}"]`)) return null;
    const start = Math.max(0, Math.min(state.messageWindowStart || 0, state.messages.length));
    if (!(state.foldBoundaryIdx > start && state.foldBoundaryIdx <= state.messages.length)) return null;
    const bubbles = Array.from(inner.querySelectorAll("#chat-inner > .bubble-row"));
    const at = Math.max(0, state.foldBoundaryIdx - start);
    const divider = buildFoldDivider(stats || state.foldMark, { chatId });
    divider.classList.add("is-done");
    if (bubbles[at]) inner.insertBefore(divider, bubbles[at]);
    else inner.appendChild(divider);
    openChatLine(divider);
    return divider;
  }

  function ensureCompactionRow(chatId) {
    if (!chatId || chatId !== state.chatId) return null;
    const inner = $("#chat-inner");
    if (!inner) return null;
    let row = compactionRowFor(chatId);
    if (!row) {
      row = document.createElement("div");
      row.className = "compaction-inline-row is-working";
      row.dataset.chatId = chatId;
      row.setAttribute("role", "status");
      row.setAttribute("aria-live", "polite");
      const dots = Array.from({ length: 9 }, () => "<span></span>").join("");
      row.innerHTML = `<span class="compaction-dot-matrix" aria-hidden="true">${dots}</span><span class="compaction-inline-label shimmer">Compacting..</span>`;

      const liveRow = state.liveTurn?.chatId === chatId
        && state.liveTurn.row?.parentNode === inner
        ? state.liveTurn.row
        : Array.from(inner.querySelectorAll(".bubble-row"))
            .find(candidate => candidate.querySelector(".bubble-meta.streaming"));
      // Under the reply that is streaming, where the reader is looking: above
      // a long reply it sat off screen and the run looked stuck. The finished
      // divider is placed at the real fold point (finishCompactionRow).
      if (liveRow) inner.insertBefore(row, liveRow.nextSibling);
      else inner.appendChild(row);
      row._liveAnchor = liveRow || null;
      state.compactionRows.set(chatId, row);
      openChatLine(row);
    }
    clearTimeout(row._safetyTimer);
    row._safetyTimer = setTimeout(() => {
      state.compactingChats.delete(chatId);
      removeCompactionRow(chatId, row);
    }, 310000);
    return row;
  }

  function finishCompactionRow(chatId, outcome = "done", stats) {
    state.compactingChats.delete(chatId);
    const row = compactionRowFor(chatId);
    if (!row) {
      // No live working row: the start event was missed (reconnect, late load,
      // or a backgrounded client). Still leave the durable divider so history
      // records that compaction happened here.
      if (outcome === "done") insertFoldDivider(chatId, stats);
      return;
    }
    clearTimeout(row._safetyTimer);
    if (outcome === "done") {
      // Settle into a persistent divider at the fold point (dot matrix hidden);
      // re-renders recreate it from the stored fold_mark.
      const _after = state.chats?.chats?.[chatId];
      if (_after && stats) {
        _after.fold_mark = {
          through: Number(stats.through) || _after.summary_through || 0,
          folded: Number(stats.folded) || 0,
          folded_tokens: stats.folded_tokens,
          summary_chars: stats.summary_chars,
          t: undefined,
        };
      }
      // The working row sat under the live reply so it stayed in view; the
      // settled divider marks the fold, which is just before the reply being
      // written. Move the row there as it turns into the divider.
      state.compactionRows.delete(chatId);
      const liveRow = row._liveAnchor;
      row._liveAnchor = null;
      const old = Array.from(row.parentNode.querySelectorAll(":scope > .compaction-inline-row.is-divider:not(.is-model-switch, .is-leaving)"))
        .find(line => line !== row && line.dataset.chatId === String(chatId));
      followLiveAt = performance.now();   // also just after the reply: the room under it stays
      if (old && liveRow && old.nextElementSibling === liveRow) {
        // the line of the last time stands in that place already: it gets the new words
        window.Acc.steady?.stop(row);
        row.remove();
        buildFoldDivider(stats, { el: old, chatId }).classList.add("is-done");
        scrollToBottom();
        return;
      }
      if (old) closeChatLine(old);
      const moves = liveRow?.isConnected && liveRow.parentNode === row.parentNode;
      if (moves) {
        window.Acc.steady?.stop(row);
        liveRow.before(row);
      }
      const div = buildFoldDivider(stats, { el: row, chatId });
      div.classList.add("is-done");
      if (moves) openChatLine(div);
      return;
    }
    clearTimeout(row._removeTimer);
    if (outcome === "clear") {
      removeCompactionRow(chatId, row);
      return;
    }
    row.classList.remove("is-working");
    row.classList.add(outcome === "failed" ? "is-failed" : "is-done");
    const label = row.querySelector(".compaction-inline-label");
    if (label) {
      label.classList.remove("shimmer");
      label.textContent = outcome === "failed" ? "Compaction failed" : "Compacted";
    }
    row._removeTimer = setTimeout(
      () => removeCompactionRow(chatId, row), outcome === "failed" ? 3600 : 900);
  }

  const SKILL_SAVE_MIN_FEEDBACK_MS = 650;

  function skillSaveRowKey(chatId, callId = "") {
    return `${chatId}:${callId || "pending"}`;
  }

  function skillSaveRowFor(chatId, callId = "") {
    if (callId) {
      const key = skillSaveRowKey(chatId, callId);
      const exact = state.skillSaveRows.get(key);
      if (exact?.isConnected) return exact;
      state.skillSaveRows.delete(key);
      return null;
    }
    const rows = Array.from(state.skillSaveRows.values())
      .filter(row => row?.isConnected && row.dataset.chatId === chatId);
    return rows[rows.length - 1] || null;
  }

  function removeSkillSaveRow(chatId, row) {
    if (!row) return;
    clearTimeout(row._safetyTimer);
    clearTimeout(row._finishTimer);
    clearTimeout(row._removeTimer);
    const key = row._skillSaveKey || skillSaveRowKey(chatId, row.dataset.callId || "");
    if (state.skillSaveRows.get(key) === row) state.skillSaveRows.delete(key);
    closeChatLine(row);
  }

  function ensureSkillSaveRow(chatId, skill, callId = "") {
    if (!chatId || chatId !== state.chatId) return null;
    const inner = $("#chat-inner");
    if (!inner) return null;
    const labelText = `Saving skill${skill ? ` · ${skill}` : ""}..`;
    let row = skillSaveRowFor(chatId, callId);
    if (!row) {
      row = document.createElement("div");
      row.dataset.chatId = chatId;
      row.dataset.callId = callId;
      row._skillSaveKey = skillSaveRowKey(chatId, callId);
      row._startedAt = Date.now();
      row.setAttribute("role", "status");
      row.setAttribute("aria-live", "polite");
      const dots = Array.from({ length: 9 }, () => "<span></span>").join("");
      row.innerHTML = `<span class="compaction-dot-matrix" aria-hidden="true">${dots}</span>` +
        `<span class="compaction-inline-label shimmer">${esc(labelText)}</span>`;

      const liveRow = state.liveTurn?.chatId === chatId
        && state.liveTurn.row?.parentNode === inner
        ? state.liveTurn.row
        : Array.from(inner.querySelectorAll(".bubble-row"))
            .find(candidate => candidate.querySelector(".bubble-meta.streaming"));
      if (liveRow) inner.insertBefore(row, liveRow);
      else inner.appendChild(row);
      state.skillSaveRows.set(row._skillSaveKey, row);
    }
    const isNew = !row.className;

    if (skill) row.dataset.skill = skill;
    clearTimeout(row._removeTimer);
    row.className = "compaction-inline-row skill-save-inline-row is-working";
    if (isNew) openChatLine(row);
    const label = row.querySelector(".compaction-inline-label");
    if (label && !row._finishPending) {
      label.textContent = labelText;
      label.classList.add("shimmer");
    }
    clearTimeout(row._safetyTimer);
    row._safetyTimer = setTimeout(() => removeSkillSaveRow(chatId, row), 310000);
    return row;
  }

  function finishSkillSaveRow(chatId, outcome = "saved", skill = "", callId = "") {
    const row = skillSaveRowFor(chatId, callId);
    if (!row) return;
    if (row._finishPending) return;
    row._finishPending = true;
    if (skill) row.dataset.skill = skill;
    clearTimeout(row._safetyTimer);
    const label = row.querySelector(".compaction-inline-label");
    const savedSkill = skill || row.dataset.skill || "";
    const suffix = savedSkill ? ` · ${savedSkill}` : "";
    const finalLabel = outcome === "failed"
      ? `Skill save failed${suffix}`
      : outcome === "cancelled" ? `Skill save cancelled${suffix}` : `Skill saved${suffix}`;
    if (label) label.textContent = finalLabel;

    const settle = () => {
      row.classList.remove("is-working");
      row.classList.add(outcome === "failed" ? "is-failed" : "is-done");
      if (label) {
        label.classList.remove("shimmer");
        label.textContent = finalLabel;
      }
      row._removeTimer = setTimeout(
        () => removeSkillSaveRow(chatId, row), outcome === "failed" ? 3600 : 1100);
    };

    const elapsed = Date.now() - (row._startedAt || Date.now());
    const remaining = outcome === "saved"
      ? Math.max(0, SKILL_SAVE_MIN_FEEDBACK_MS - elapsed)
      : 0;
    if (remaining) row._finishTimer = setTimeout(settle, remaining);
    else settle();
  }

  function hideToast(key) {
    hideSettingsNotice(key);
    if (!key || !_toasts.has(key)) return;
    const el = _toasts.get(key);
    _toasts.delete(key);
    try { el.remove(); } catch {}
  }

  const esc = (s) => String(s || "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));

  function isNearBottom() {
    const s = $("#chat-scroll");
    return s.scrollHeight - s.scrollTop - s.clientHeight < 120;
  }
  let chatFollowBottom = true;
  // Code in a ui-*.js file gets a copy of a let, so it sets this one through here.
  function setChatFollowBottom(on) { chatFollowBottom = on; }
  // Following a reply down. A box that opens or folds (ui-steady.js) is kept up with in the
  // same frame, so nothing under it moves; new text is caught up with in one glide, that
  // starts and stops softly and only goes on when the next line comes. Long enough that
  // the lines of a fast model run into one even movement instead of a pulse per line.
  const GLIDE_MS = 90;
  const followCalm = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  let followLag = 0, followSpeed = 0;      // how far above the end the glide still is, in px and px/ms
  let followFrame = 0, followAt = 0, followHeight = 0, followInner = 0, followLiveAt = 0;
  let followView = 0, followWindow = 0, followTop = 0;
  const windowHeight = () => window.visualViewport?.height || window.innerHeight;
  // A notice over the message box, or a second line in it, takes a little of the chat's
  // height and gives it back. The words stay where they are if there is room under them,
  // and glide up if not. Another window size or the phone's keyboard is a new page.
  function followRoom(s, inner) {
    const taller = s.clientHeight - followView;
    if (!taller || !followView || followWindow !== windowHeight() || Math.abs(taller) > 120) return;
    if (taller > 0) {
      const free = Math.min(taller, followLag), drop = Math.min(taller - free, followTop);
      followLag -= free;
      if (drop > 0) { inner.style.minHeight = `${followInner + drop}px`; followHeight += drop; }
      return;
    }
    inner.style.minHeight = "";
    const words = inner.offsetHeight, room = Math.min(-taller, Math.max(0, followInner - words));
    if (followInner - room > words) inner.style.minHeight = `${followInner - room}px`;
    followHeight -= room;
    if (!followCalm?.matches) followLag += -taller - room;
  }
  // How far the page must come back so the message and its reply can be seen, or half a
  // window of them. `rest`: what is still folding, so the page comes back along with it.
  function outOfSight(s, inner, rest) {
    const last = inner.lastElementChild;
    if (!last) return 0;
    const asked = [...inner.querySelectorAll(":scope > .bubble-row.user")].pop() || last;
    const bottom = last.getBoundingClientRect().bottom + rest;
    const end = bottom - s.getBoundingClientRect().top + s.scrollTop;
    const seen = Math.min(bottom - asked.getBoundingClientRect().top + 24, s.clientHeight / 2);
    return Math.max(0, followHeight - s.clientHeight - (end - seen));
  }
  function glideOn(now) {
    followFrame = 0;
    if (!chatFollowBottom) { followLag = followSpeed = 0; return; }
    const dt = Math.min(50, Math.max(1, now - followAt)), pull = (followSpeed + followLag / GLIDE_MS) * dt;
    const fade = Math.exp(-dt / GLIDE_MS);
    followSpeed = (followSpeed - pull / GLIDE_MS) * fade;
    // the last pixels don't crawl: never slower than 50 px a second
    followLag = Math.max(0, Math.min((followLag + pull) * fade, followLag - dt * .05));
    if (followLag < .5 && followSpeed > -.02) followLag = followSpeed = 0;
    followAt = now;
    scrollToBottom();
  }
  // glide: from where the chat stands now (a message was sent), not at once (it was opened).
  function scrollToBottom(force = false, glide = false) {
    const s = $("#chat-scroll"), inner = $("#chat-inner");
    if (force) chatFollowBottom = true;
    // A new chat starts at its logo, unless a question waits under it.
    if (inner.lastElementChild?.classList.contains("welcome-screen")) { inner.style.minHeight = ""; return; }
    const { boxes, above, busy, rest = 0, part = 1 } = window.Acc.steady?.grown() || { boxes: 0, above: 0 };
    if (force && !glide) { inner.style.minHeight = ""; window.Acc.steady?.hush(); }
    if (!chatFollowBottom) { followLag = followSpeed = followHeight = 0; return; }
    const now = performance.now();
    if (state.liveTurn) followLiveAt = now;
    const live = now - followLiveAt < 1500;
    if (!force && followHeight) followRoom(s, inner);
    if (live && above && followHeight) {   // the reply under it stands still
      followHeight += above;
      followInner += above;
      if (inner.style.minHeight) inner.style.minHeight = `${followInner}px`;
    }
    let height = s.scrollHeight;
    // What folds away while a reply runs leaves its room to the words that follow: the page
    // doesn't get shorter, or everything above would drop down. Only as far as the reply
    // stays in sight: a plan taller than the window folds to one line.
    const kept = live && !force && followHeight && (height < followHeight || inner.style.minHeight || rest);
    const hidden = kept ? outOfSight(s, inner, rest) * part : 0;
    if (kept && (hidden || height < followHeight)) {
      inner.style.minHeight = `${followInner - hidden}px`;
      height = s.scrollHeight;
    }
    const end = height - s.clientHeight;
    if (force) { followSpeed = 0; followLag = glide && !followCalm?.matches ? Math.max(0, end - s.scrollTop) : 0; }
    else if (live && followHeight && !followCalm?.matches) {
      const grew = height - followHeight;
      if (grew > 0) followLag += Math.max(0, grew - Math.max(0, boxes - above));
      else followLag = Math.max(0, followLag + grew);
    } else if (height !== followHeight) followLag = followSpeed = 0;
    followHeight = height;
    followInner = inner.offsetHeight;
    followView = s.clientHeight;
    followWindow = windowHeight();
    s.scrollTop = followTop = Math.max(0, end - followLag);
    if ((followLag || busy) && !followFrame) {
      followAt = now;
      followFrame = requestAnimationFrame(glideOn);
    }
  }

  function initChatJumpButton() {
    const scroller = $("#chat-scroll");
    const button = $("#chat-jump-bottom");
    if (!scroller || !button) return;

    let updateFrame = 0;
    const update = () => {
      if (updateFrame) return;
      updateFrame = requestAnimationFrame(() => {
        updateFrame = 0;
        const distance = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
        // not while the page is on its way down by itself
        const visible = distance > 140 && !(chatFollowBottom && followLag);
        button.classList.toggle("is-visible", visible);
        button.setAttribute("aria-hidden", visible ? "false" : "true");
        button.tabIndex = visible ? 0 : -1;
      });
    };

    let lastHeight = scroller.scrollHeight;
    let lastViewport = scroller.clientHeight;
    let lastTop = scroller.scrollTop;
    scroller.addEventListener("wheel", event => {
      if (event.deltaY < 0) chatFollowBottom = false;
    }, { passive: true });
    let touchY = null;
    scroller.addEventListener("touchstart", event => { touchY = event.touches[0]?.clientY; }, { passive: true });
    scroller.addEventListener("touchmove", event => {
      const y = event.touches[0]?.clientY;
      if (touchY != null && y > touchY) chatFollowBottom = false;
      touchY = y;
    }, { passive: true });
    scroller.addEventListener("keydown", event => {
      if (event.target.closest("input, textarea, [contenteditable=true]")) return;
      if (["ArrowUp", "PageUp", "Home"].includes(event.key)) chatFollowBottom = false;
    });
    scroller.addEventListener("scroll", () => {
      const resized = lastHeight !== scroller.scrollHeight || lastViewport !== scroller.clientHeight;
      // Going up is the reader's doing, also a little: the reply doesn't pull them back. A
      // glide on its way down passes places far from the end, and must not stop the following.
      if (!resized && scroller.scrollTop < lastTop - 1) chatFollowBottom = false;
      else if (isNearBottom() && scroller.scrollTop >= lastTop) chatFollowBottom = true;
      lastTop = scroller.scrollTop;
      lastHeight = scroller.scrollHeight;
      lastViewport = scroller.clientHeight;
      update();
    }, { passive: true });
    button.addEventListener("click", () => {
      chatFollowBottom = true;
      scroller.scrollTo({
        top: scroller.scrollHeight,
        behavior: "instant",
      });
    });

    if ("ResizeObserver" in window) {
      scroller._jumpButtonObserver?.disconnect();
      scroller._jumpButtonObserver = new ResizeObserver(() => {
        scrollToBottom();
        update();
      });
      scroller._jumpButtonObserver.observe(scroller);
      scroller._jumpButtonObserver.observe($("#chat-inner"));
    }
    update();
  }

  function relTime(t) {
    const d = Math.floor(Date.now() / 1000) - (t || 0);
    if (d < 60) return "just now";
    if (d < 3600) return Math.floor(d / 60) + "m ago";
    if (d < 86400) return Math.floor(d / 3600) + "h ago";
    return Math.floor(d / 86400) + "d ago";
  }

  function humanBytes(n) {
    if (n == null) return "—";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / 1024 / 1024).toFixed(2) + " MB";
  }

  function detectClientOs() {
    const ua = navigator.userAgent || "";
    const platform = navigator.userAgentData?.platform || navigator.platform || "";
    if (/iPhone|iPad|iPod/i.test(ua) || (platform === "MacIntel" && navigator.maxTouchPoints > 1)) return "iOS";
    if (/Mac/i.test(platform) || /Macintosh/i.test(ua)) return "macOS";
    if (/Win/i.test(platform) || /Windows/i.test(ua)) return "Windows";
    if (/Android/i.test(ua)) return "Android";
    if (/Linux/i.test(platform) || /Linux/i.test(ua)) return "Linux";
    return "unknown";
  }

  function currentClientHint() {
    return {
      os: detectClientOs(),
      mobile: isMobile(),
      secure_context: !!window.isSecureContext,
      execution_target: state.executionTarget || "host",
    };
  }

  async function copyText(text) {
    const value = String(text ?? "");
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(value);
        return "clipboard";
      } catch (_) {}
    }
    const area = document.createElement("textarea");
    area.value = value;
    area.readOnly = true;
    area.setAttribute("aria-hidden", "true");
    Object.assign(area.style, {
      position: "fixed", left: "-9999px", top: "0", opacity: "0",
    });
    document.body.appendChild(area);
    area.focus();
    area.select();
    area.setSelectionRange(0, value.length);
    try {
      if (document.execCommand("copy")) return "legacy";
    } catch (_) {
    } finally {
      area.remove();
    }
    try {
      window.prompt("Browser clipboard access is blocked. Copy the text below:", value);
      return "manual";
    } catch (_) {
      throw new Error("Clipboard unavailable");
    }
  }
  return {
    _toasts, _syncDeckStack, toast,
    requestModelLoad, initAppUpdateCheck, buildFoldDivider,
    buildModelSwitchDivider, modelSwitchPoints, syncLiveModelSwitchDivider, isRenderedMessage,
    foldBoundaryVisibleIdx, ensureCompactionRow, finishCompactionRow, ensureSkillSaveRow,
    finishSkillSaveRow, hideToast, esc, setChatFollowBottom, scrollToBottom, initChatJumpButton,
    relTime, humanBytes, detectClientOs, currentClientHint, copyText,
  };
};
