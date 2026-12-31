/* SPDX-License-Identifier: AGPL-3.0-only */
/* send / stream: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["send-stream"] = ({
  $, AGENT_AVATAR_HTML, THINK_CLOSE_RE, adoptOwnTurn, api, appendAgentLog, attackRailFinalize,
  autoResize, captureIframePng, collapseWorkBlock, currentClientHint, enqueueMessage, esc,
  finalizeToolGroup, handleEvent, hideMentionMenu, hideToast, leaveWelcome, loadChats,
  noteOwnTurnEnded, notifyCompletion, notifyFailure, openSettings, osintCardFinalize,
  rebuildActiveChat, reconnectSSE, renderBubble, renderChatList, renderCtxGauge, renderImageTray,
  renderMarkdown, renderPlanPanel, renderStatus, renderTaskHandoff, scheduleMessageQueueDrain,
  scrollToBottom, secretRailFinalize, sendEditTurn, setAttachProgress, setComposerMode, state,
  streamPaceFinish, toast, uploadClientFiles, wbDecorateLiveRow, wbSyncAction, withMentionRefs,
}) => {
  function stoppedTurnMarkup() {
    return `<div class="turn-stopped" role="status">` +
      `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><rect x="8.5" y="8.5" width="7" height="7" rx="1.25"/></svg>` +
      `<strong>Stopped.</strong><small>Completed work has been saved.</small>` +
      `<span class="turn-stopped-acts"><button type="button" class="btn accent sm" data-stopped="go">Continue</button>` +
      `<button type="button" class="btn sm" data-stopped="undo">Undo changes</button></span>` +
    `</div>`;
  }

  function renderStoppedTurn(row) {
    if (!row) return;
    streamPaceFinish(row);   // show what arrived, then no more streaming paints
    row._notificationCancelled = true;
    row.classList.add("was-stopped");
    const col = row.querySelector(".bubble-col");
    const bubble = row.querySelector("#stream-bubble") || row.querySelector(".bubble.agent");
    if (!col || !bubble) return;
    const hasVisibleReply = !bubble.classList.contains("hidden") && !!bubble.textContent.trim();
    if (!hasVisibleReply) {
      bubble.innerHTML = "";
      bubble.classList.add("hidden");
    }
    col.querySelector(".turn-stopped")?.remove();
    const marker = document.createElement("div");
    marker.innerHTML = stoppedTurnMarkup();
    const meta = col.querySelector(".bubble-meta");
    col.insertBefore(marker.firstElementChild, meta || null);

    const think = row.querySelector(".think-container");
    const title = think?.querySelector(".think-title");
    const icon = think?.querySelector(".think-check-icon");
    const seconds = row._workStart ? Math.max(1, Math.round((Date.now() - row._workStart) / 1000)) : 0;
    if (title) settleThinking(think, seconds ? `Stopped after ${seconds} s` : "Stopped");
    if (icon) icon.className = "ph ph-stop-circle think-check-icon done";
    window.Acc.syncPlanState?.();
  }

  // Go on takes the stopped task up again; Undo is the changed files card's own.
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-stopped]");
    if (!button) return;
    if (button.dataset.stopped === "undo") {
      button.closest(".bubble-col")?.querySelector(".turn-changes .tc-undo")?.click();
      return;
    }
    button.disabled = true;
    Promise.resolve(send({ prompt: "Go on from where you stopped. Look at what is already done first and don't repeat it." }))
      .finally(() => { button.disabled = false; });
  });

  document.addEventListener('accuretta:resume-research', event => {
    const notebook = event.detail;
    if (!notebook || notebook.chat_id !== state.chatId) return;
    setComposerMode('research', { persist: true });
    send({ mode: 'research', researchId: notebook.id, researchBrief: notebook.brief,
           prompt: 'Continue the saved research and prepare the presentation from the collected evidence.' });
  });

  // The Access chip wears the icon of its level, taken from that level's row
  // in the Access menu; goal mode shows a flag.
  function setPermsChipIcon(level) {
    const icon = document.querySelector("#btn-perms > i.ph");
    if (!icon) return;
    const row = level === "goal" ? null
      : document.querySelector(`#perms-menu .perms-option[data-perm-mode="${level}"] > i.ph`);
    const glyph = row ? [...row.classList].find(c => c.startsWith("ph-")) : "ph-flag-checkered";
    if (glyph) icon.className = `ph ${glyph}`;
  }

  // /goal hands-free latch: reflect it on the Access chip ("Goal", pulsing) and
  // play a one-shot flourish on the composer. Turning off restores the
  // permission-mode label. The flourish only fires on the off->on transition,
  // unless `flourish` is forced.
  function setGoalModeUI(active, { flourish = false, goal } = {}) {
    const on = !!active;
    const was = !!state.goalMode;
    if (!on) state.goalText = "";
    else if (goal !== undefined) state.goalText = goal || "";
    document.body.classList.toggle("goal-mode-active", on);
    const permsBtn = document.querySelector("#btn-perms");
    if (permsBtn) {
      const lbl = permsBtn.querySelector(".perms-chip-label");
      if (on) {
        if (!permsBtn.dataset.goal && lbl) permsBtn._goalPrevLabel = lbl.textContent;
        permsBtn.dataset.goal = "1";
        if (lbl) lbl.textContent = "Goal";
        permsBtn.classList.add("on");
        permsBtn.title = "Goal mode is on. Actions run without approval, except deletions and destructive actions. Click to turn off.";
        setPermsChipIcon("goal");
      } else if (permsBtn.dataset.goal) {
        delete permsBtn.dataset.goal;
        if (lbl && permsBtn._goalPrevLabel != null) lbl.textContent = permsBtn._goalPrevLabel;
        const mode = (state.settings && state.settings.approval_mode) ||
          ((state.settings && state.settings.auto_approve_write) ? "medium" : "hard");
        permsBtn.classList.toggle("on", mode !== "hard");
        permsBtn.title = "Permissions · " + (mode.charAt(0).toUpperCase() + mode.slice(1));
        setPermsChipIcon(mode);
      }
    }
    if (on && (!was || flourish)) {
      const comp = document.querySelector(".composer");
      if (comp) {
        comp.classList.remove("goal-activating");
        void comp.offsetWidth;          // restart the keyframes
        comp.classList.add("goal-activating");
        setTimeout(() => comp.classList.remove("goal-activating"), 1200);
      }
    }
    state.goalMode = on;
    renderGoalRow();
  }

  // While /goal runs, its task sits as a row inside the composer box, above
  // the input, with a button that ends it.
  function renderGoalRow() {
    const row = $("#composer-goal");
    if (!row) return;
    const on = !!state.goalMode;
    row.classList.toggle("hidden", !on);
    if (!on) { row.innerHTML = ""; return; }
    const text = state.goalText || "Runs without approval until turned off";
    row.innerHTML = `<i class="ph ph-target" aria-hidden="true"></i><span class="composer-goal-label">Goal</span>`
      + `<span class="composer-goal-text" title="${esc(text)}">${esc(text)}</span>`
      + `<button type="button" class="composer-goal-off" title="End the goal" aria-label="End the goal"><i class="ph ph-x" aria-hidden="true"></i></button>`;
    row.querySelector(".composer-goal-off").addEventListener("click", turnGoalOff);
  }
  function turnGoalOff() {
    if (state.chatId) {
      fetch("/api/chat/goal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: state.chatId, active: false }),
      }).catch(() => {});
    }
    setGoalModeUI(false);
    toast("Goal mode is off. Your permission mode applies again.", "info", 3200, "goal-toggle");
  }

  async function send(opts = {}) {
    // The tray is already on its way up; a second Enter would upload it twice.
    if (state.uploadingFiles && opts.prompt === undefined && !opts.fromQueue) return false;
    // Edit & resend: only composer-originated sends become edits; queued messages
    // and suggestion-card prompts must not replace an edited turn.
    if (state.editingTurn && !opts.fromEdit && opts.prompt === undefined && !opts.fromQueue) {
      return sendEditTurn(opts);
    }
    if (opts.mission && !opts.mode) opts = { ...opts, mode: "agent" };
    if ((opts.mode || state.mode) === "research" && !opts.researchBrief) {
      const researchBrief = await window.AccurettaResearch.requestBrief(opts.prompt ?? $("#composer-input").value);
      if (!researchBrief) return false;
      opts = { ...opts, researchBrief };
    }
    if (state.streaming || (state.queueDispatching && !opts.fromQueue)) {
      if (opts.fromQueue) return false;
      return enqueueMessage(opts);
    }
    const ta = $("#composer-input");
    const fromComposer = opts.prompt === undefined;
    let text = fromComposer ? ta.value.trim() : String(opts.prompt || "").trim();
    if (opts.researchBrief && !opts.researchId) text = opts.researchBrief.topic;
    const images = Array.isArray(opts.images) ? opts.images.slice() : (fromComposer ? state.pendingImages.slice() : []);
    const files = Array.isArray(opts.files) ? opts.files.slice() : (fromComposer ? state.pendingFiles.slice() : []);

    // "review this UI" auto-captures the preview iframe and attaches it so the
    // vision model sees it, unless the user already attached something.
    if (text && /\breview this ui\b/i.test(text) && !images.length && state.currentHtml) {
      const canvas = await captureIframePng();
      if (canvas) {
        const dataUrl = canvas.toDataURL("image/png");
        images.push({ dataUrl, name: `ui-${Date.now()}.png` });
      }
    }

    if (!text && !images.length && !files.length) return false;
    // /goal: a bare "/goal" (or "/goal off|stop|end|done|cancel") toggles the
    // hands-free latch without starting a turn. "/goal <task>" runs the task and
    // the bridge latches goal mode on for the chat (non-destructive actions
    // auto-approve) until "/goal off".
    const goalMatch = /^\s*\/goal\b[ \t]*([\s\S]*)$/i.exec(text);
    if (goalMatch) {
      const rest = (goalMatch[1] || "").trim();
      const isOff = /^(off|stop|end|done|cancel)$/i.test(rest);
      const isBareOn = rest === "" || /^(on|start)$/i.test(rest);
      if ((isOff || isBareOn) && !images.length && !files.length) {
        if (!state.chatId) {
          if (isBareOn) toast("Start an unattended run with “/goal <task>” — e.g. “/goal build and test the parser”.", "info", 4800, "goal-hint");
          if (fromComposer) { ta.value = ""; autoResize(ta); }
          return false;
        }
        const active = !isOff;
        try {
          await fetch("/api/chat/goal", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ chat_id: state.chatId, active }),
          });
        } catch (e) {}
        setGoalModeUI(active, { flourish: active });
        toast(active
          ? "Goal mode is on. Deletions and destructive actions still require approval."
          : "Goal mode is off. Your permission mode applies again.",
          active ? "warn" : "info", 4200, "goal-toggle");
        if (fromComposer) {
          ta.value = "";
          autoResize(ta);
          if (state.chatId) localStorage.removeItem("accuretta:draft:" + state.chatId);
        }
        return false;
      }
      // "/goal <task>" continues as a normal turn below; the bridge latches it.
    }
    // A new request starts fresh: drop any prior turn's plan panel. The model
    // re-emits update_plan if this task is multi-step.
    renderPlanPanel([]);
    if (!state.settings.model) {
      toast("Select a model in Settings first.", "warn", 3200, "no-model");
      openSettings();
      return false;
    }
    let uploadedFiles = [];
    if (files.length) {
      // From the tray the tiles show the progress; other sends keep the toast.
      const onTray = fromComposer && files.length === state.pendingFiles.length
        && files.every((file, i) => file === state.pendingFiles[i]);
      // The tiles stay in place (re-rendering would replay their fade-in);
      // a failed upload redraws them without the half-drawn rings.
      state.uploadingFiles = true;
      if (onTray) $("#image-tray")?.classList.add("uploading");
      else toast(`Uploading ${files.length} file${files.length === 1 ? "" : "s"}…`, "info", 60000, "client-upload");
      try {
        uploadedFiles = await uploadClientFiles(files, onTray ? setAttachProgress : null);
      } catch (e) {
        toast(`File upload failed: ${e.message || e}`, "err", 4500);
        if (onTray) renderImageTray();
        return false;
      } finally {
        state.uploadingFiles = false;
        hideToast("client-upload");
        $("#image-tray")?.classList.remove("uploading");
      }
      const fileBlock = [
        "[Files uploaded from the active browser client into the inference PC workspace]",
        ...uploadedFiles.map(f => `- ${f.name}: ${f.path}`),
      ].join("\n");
      text = text ? `${text}\n\n${fileBlock}` : fileBlock;
    }
    // Kept so a message the bridge refuses (before anything is saved) can go
    // back into the composer as typed.
    const typedText = fromComposer ? ta.value : "";
    if (fromComposer) {
      ta.value = "";
      autoResize(ta);
      hideMentionMenu();
      if (state.chatId) localStorage.removeItem("accuretta:draft:" + state.chatId);
      state.pendingImages = [];
      state.pendingFiles = [];
      renderImageTray();
    }

    // Note the attachment counts in the user bubble as plain text (no emoji: this
    // is stored content).
    const notes = [];
    if (images.length) notes.push(`${images.length} image${images.length > 1 ? "s" : ""} attached`);
    if (uploadedFiles.length) notes.push(`${uploadedFiles.length} file${uploadedFiles.length > 1 ? "s" : ""} uploaded`);
    const bubbleText = notes.length ? `${text}\n\n${notes.join(" · ")}` : text;
    const userMsg = { role: "user", content: bubbleText, t: Math.floor(Date.now() / 1000) };
    if (opts.invisible) {
      userMsg.invisible = true;
    }
    state.messages.push(userMsg);

    // Clear welcome screen visually if we are about to append the agent stream bubble
    const welcome = document.querySelector("#chat-inner .welcome-screen");
    if (welcome) {
      // First message of the session: ripple the dot field out from the
      // composer and breathe a brief accent rim along its rounded edge.
      const comp = document.querySelector(".composer-wrap > .composer");
      window.AccDots?.field.pulse(comp);
      if (comp) {
        comp.classList.remove("is-launching");
        void comp.offsetWidth;
        comp.classList.add("is-launching");
        setTimeout(() => comp.classList.remove("is-launching"), 900);
      }
      leaveWelcome();
      $("#chat-inner").innerHTML = "";
    }

    let userRow = null;
    if (!opts.invisible) {
      userRow = renderBubble(userMsg);
      $("#chat-inner").appendChild(userRow);
    }
    renderCtxGauge();

    // placeholder agent bubble
    const agentRow = document.createElement("div");
    agentRow.className = "bubble-row";
    // Security presentation is opt-in per turn. Tool names alone are not
    // enough: ordinary code work can legitimately use overlapping tools.
    agentRow._attackRailEnabled = opts?.mission?.engagement === "pentest";
    agentRow._rtEngagement = opts?.mission?.engagement || "";
    agentRow.innerHTML = `
      ${AGENT_AVATAR_HTML}
      <div class="bubble-col">
        <div class="think-container think-line">
          <div class="think-header" style="cursor: pointer;">
            <i class="ph ph-caret-right think-caret"></i>
            <i class="ph ph-brain think-check-icon"></i>
            <span class="think-title">Thinking…</span>
          </div>
          <div class="think-content hidden"></div>
        </div>
        <div class="tool-stack" id="tool-stack"></div>
        <div class="bubble agent hidden" id="stream-bubble"></div>
        <div class="bubble-meta streaming"></div>
      </div>`;
    sayThinking(agentRow.querySelector(".think-line"));
    $("#chat-inner").appendChild(agentRow);
    window.AccurettaOrb?.setState(agentRow, "thinking");
    scrollToBottom(true, true);

    state.streaming = true;
    state.abortCtl = new AbortController();
    setStreamingUI(true);
    // The live agent row and its unpersisted prompt exist only in this closure and
    // the DOM until the turn completes. Track the DOM node so a chat switch can
    // re-attach it; deltas keep painting into it, so every partial token is
    // restored without replay.
    state.liveTurn = { chatId: state.chatId, row: agentRow, userMsg };

    try {
      await streamChat(opts.preparedPrompt ? text : withMentionRefs(text), agentRow, state.abortCtl.signal, images, opts);
    } catch (e) {
      if (e.beforeStream) {
        // The bridge refused the message before saving anything (a picture
        // for a model that can't see, say): it was never sent, so it leaves
        // the chat and goes back into the composer, picture and words both.
        agentRow._refused = true;
        agentRow.classList.add("was-refused");   // the reply above it keeps its suggestions
        if (userRow) userRow.remove();
        const at = state.messages.indexOf(userMsg);
        if (at >= 0) state.messages.splice(at, 1);
        if (fromComposer) {
          if (images.length) {
            state.pendingImages = [...images, ...state.pendingImages];
            renderImageTray();
          }
          if (typedText && !ta.value.trim()) {
            ta.value = typedText;
            autoResize(ta);
          }
        }
        agentRow.querySelector(".think-container")?.remove();
        agentRow.querySelector(".bubble-meta")?.remove();
        window.AccurettaOrb?.setState(agentRow, "idle");
      }
      const b = agentRow.querySelector("#stream-bubble") || agentRow.querySelector(".bubble");
      if (b) {
        if (e.name === "AbortError") {
          renderStoppedTurn(agentRow);
        } else {
          agentRow._notificationFailed = true;
          agentRow._notificationError = e.message;
          // The live bubble stays hidden until text arrives; an error is text.
          b.classList.remove("hidden");
          b.innerHTML = `<span class="reply-error">${esc(e.message)}</span>`;
        }
      }
    } finally {
      if (!agentRow._handedOffToSSE) {
        const finishedChatId = state.liveTurn?.chatId || state.chatId;
        streamPaceFinish(agentRow);
        noteOwnTurnEnded(finishedChatId);
        window.AccurettaResearch?.finish(agentRow);
        state.streaming = false;
        state.abortCtl = null;
        if (!agentRow._refused && !agentRow._recoveredCompleted) renderTaskHandoff(agentRow, finishedChatId);
        state.liveTurn = null;   // turn committed; partial no longer needs restoring
        setStreamingUI(false, agentRow._notificationCancelled ? "stopped" : agentRow._notificationFailed ? "failed" : "completed");
        await loadChats();
        const finishedChat = state.chats.chats[finishedChatId];
        if (finishedChat) {
          delete finishedChat.messages;
          finishedChat._summary = true;
        }
        renderChatList();
        if (agentRow._notificationFailed) notifyFailure(agentRow._notificationError, agentRow._workStart ? Date.now() - agentRow._workStart : 0);
        else if (!agentRow._notificationCancelled) notifyCompletion(agentRow._workStart ? Date.now() - agentRow._workStart : 0);
        scheduleMessageQueueDrain(state.chatId);
      }
    }
    return true;
  }

  function setStreamingUI(on, outcome = "completed") {
    if (on) state._lastTps = 0;   // the last reply's speed says nothing about this one
    renderChatList();
    $("#revealer-deck")?.classList.toggle("is-streaming", on);
    const sendButton = $("#btn-send");
    sendButton.classList.remove("hidden");
    sendButton.classList.remove("queue-mode");
    sendButton.title = on ? "Send a correction. The agent receives it between actions." : "Send (⌘⏎)";
    sendButton.setAttribute("aria-label", on ? "Update current task" : "Send message");
    const sendIcon = sendButton.querySelector("i");
    if (sendIcon) sendIcon.className = "ph-bold ph-arrow-up";
    $("#btn-stop").classList.toggle("hidden", !on);
    $("#composer-input").disabled = false; // always allow typing next message
    if (on) state.guideAsk = false;     // the incident guide has its answer (ui-incident-box.js)
    $("#composer-input").placeholder = on
      ? "Add a correction or more context…"
      : state.guideAsk ? "Describe what happened" : "Ask, build or instruct";
    const comp = document.querySelector(".composer");
    if (comp) comp.classList.toggle("status-thinking", on);
    renderStatus(0, on ? "streaming" : "idle");
    appendAgentLog(on ? "Agent streaming started." : `Agent streaming ${outcome}.`);
    wbSyncAction();
  }

  function stopStreaming() {
    // tell the bridge to force-close the llama-server socket first — otherwise
    // generation keeps running server-side until it hits its own limit.
    const cid = state.chatId;
    if (state.liveTurn?.row) state.liveTurn.row._stopRequested = true;
    if (cid) {
      try {
        fetch("/api/cancel", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chat_id: cid }),
          keepalive: true,
        }).catch(() => {});
      } catch {}
    }
    if (state.abortCtl) {
      try { state.abortCtl.abort(); } catch {}
    }
  }

  function waitForVisible(signal) {
    if (document.visibilityState === "visible") return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        document.removeEventListener("visibilitychange", onVis);
        signal?.removeEventListener?.("abort", done);
        resolve();
      };
      const onVis = () => { if (document.visibilityState === "visible") done(); };
      document.addEventListener("visibilitychange", onVis);
      signal?.addEventListener?.("abort", done, { once: true });
    });
  }

  function sleepAbortable(ms, signal) {
    if (ms <= 0 || signal?.aborted) return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        signal?.removeEventListener?.("abort", onAbort);
        resolve();
      }, ms);
      const onAbort = () => {
        clearTimeout(timer);
        resolve();
      };
      signal?.addEventListener?.("abort", onAbort, { once: true });
    });
  }

  // When iOS Safari backgrounds a tab or Tailscale briefly drops, the POST
  // /api/chat fetch rejects with "Load failed" (or ends early) even though the
  // PC keeps running the turn. Wait for visibility, probe /api/chats/<id>, and
  // either attach the live SSE mirror or hydrate the finished answer.
  async function recoverDisconnectedTurn(cid, agentRow, ctx, opts, prevAssistantCount, turnSentAt, sawChatStart, signal) {
    if (!cid || agentRow?._stopRequested || signal?.aborted) return null;
    updateThinkLine(agentRow, true, "Reconnecting…");
    await waitForVisible(signal);
    if (agentRow?._stopRequested || signal?.aborted) return null;
    reconnectSSE();

    const delays = [0, 600, 1200, 2000, 3000];
    let persistGraceLeft = sawChatStart ? 1 : 0;
    for (const delay of delays) {
      if (delay) await sleepAbortable(delay, signal);
      if (agentRow?._stopRequested || signal?.aborted) return null;
      let chat;
      try {
        chat = await api(`/api/chats/${encodeURIComponent(cid)}`);
      } catch {
        continue;
      }
      if (!chat) continue;
      const taskState = String(chat.task_state || "");
      if (taskState === "working" || taskState === "needs-you") {
        if (adoptOwnTurn(cid, agentRow, ctx, state.liveTurn?.userMsg || null)) {
          agentRow._handedOffToSSE = true;
          return "adopted";
        }
      }
      const msgs = Array.isArray(chat.messages) ? chat.messages : [];
      const visibleMsgs = msgs.filter(m => m && !m._internal && !m.tool_calls && (m.role === "user" || m.role === "assistant"));
      const lastVisible = visibleMsgs[visibleMsgs.length - 1];
      const assistantCount = visibleMsgs.filter(m => m.role === "assistant").length;
      const newReplySaved = lastVisible?.role === "assistant" && (
        assistantCount > prevAssistantCount
        || Number(lastVisible.t || 0) >= turnSentAt - 5
        || (sawChatStart && !!opts?.regenerate)
      );
      if (newReplySaved) {
        agentRow._recoveredCompleted = true;
        if (lastVisible._stopped) agentRow._notificationCancelled = true;
        if (lastVisible._failed) agentRow._notificationFailed = true;
        await rebuildActiveChat(cid);
        return "completed";
      }
      // Small grace retry in case run_chat_turn just released _chat_emitters
      // and http_handler is milliseconds away from saving chats.json.
      if (persistGraceLeft > 0) {
        persistGraceLeft -= 1;
        continue;
      }
      return null;
    }
    return null;
  }

  async function streamChat(text, agentRow, signal, images, opts) {
    const regenerate = !!(opts && opts.regenerate);
    const cid = state.chatId;
    const prevAssistantCount = (state.messages || []).filter(m => m && m.role === "assistant" && !m._internal).length;
    const turnSentAt = Math.floor(Date.now() / 1000);
    let sawChatStart = false;
    agentRow._workStart = Date.now();   // spans the whole turn for "Worked for Xs"
    wbDecorateLiveRow(agentRow);
    const bubble = agentRow.querySelector("#stream-bubble");
    const toolStack = agentRow.querySelector("#tool-stack");
    // Cleared each turn; the empty-reply branch sets it true so the retry
    // button pulses for attention until a real reply lands.
    state.attentionRetry = false;
    let buf = "";
    const toolCards = new Map();
    const ctx = { bubble, toolStack, toolCards, row: agentRow, getBuf: () => buf, setBuf: v => buf = v };

    // A quiet heartbeat proves the stream is alive without inventing claims
    // about what the model is doing internally.
    let lastActivity = Date.now();
    const started = lastActivity;
    const markActivity = () => { lastActivity = Date.now(); };
    const heartbeat = setInterval(() => {
      const line = agentRow.querySelector(".think-line");
      if (!line || line.classList.contains("done")) return;
      const idle = Math.floor((Date.now() - lastActivity) / 1000);
      const total = Math.floor((Date.now() - started) / 1000);
      if (idle < 3) return;
      const phase = line.dataset.progressLabel
        || (line.dataset.phase === "writing" ? "Still writing response" : "Still thinking");
      sayThinking(line, `${phase} · ${total}s`);
    }, 250);

    // Until the read loop below owns it, any way out must stop the heartbeat,
    // or a refused request keeps ticking "Still thinking" forever.
    let resp;
    try {
      resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: cid,
          message: text,
          mode: opts?.mode || state.mode,
          images: (images || []).map(x => x.dataUrl),
          regenerate,
          invisible: !!(opts && opts.invisible),
          suggested: !!(opts && opts.suggested),
          mission: (opts && opts.mission) || undefined,
          research_brief: opts?.researchBrief || undefined,
          research_id: opts?.researchId || undefined,
          reasoning_effort: opts?.reasoningEffort || state.reasoningEffort || "auto",
          client_context: opts?.clientContext || currentClientHint(),
        }),
        signal,
      });
      if (!resp.ok) {
        let detail = "";
        try {
          const payload = await resp.json();
          detail = payload && payload.error ? String(payload.error) : "";
        } catch (e) {}
        const error = new Error(detail || `request failed (${resp.status})`);
        error.beforeStream = true;
        throw error;
      }
      if (!resp.body) throw new Error("no response body");
    } catch (e) {
      clearInterval(heartbeat);
      if (!e.beforeStream && e.name !== "AbortError" && !agentRow?._stopRequested && !signal?.aborted) {
        const recovered = await recoverDisconnectedTurn(
          cid, agentRow, ctx, opts, prevAssistantCount, turnSentAt, false, signal
        );
        if (recovered) return;
      }
      throw e;
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let carry = "";
    let ended = false;
    let streamErr = null;

    try {
      try {
        while (!ended) {
          const { value, done } = await reader.read();
          if (done) break;
          carry += dec.decode(value, { stream: true });
          const chunks = carry.split(/\n\n/);
          carry = chunks.pop();
          for (const chunk of chunks) {
            const line = chunk.split("\n").find(l => l.startsWith("data: "));
            if (!line) continue;
            let evt;
            try { evt = JSON.parse(line.slice(6)); } catch { continue; }
            if (evt.type === "chat_start") sawChatStart = true;
            try {
              handleEvent(evt, ctx);
            } catch (err) {
              // One bad event must not tear down the read loop; later events carry stats
              // and the final message.
              console.error("handleEvent failed on", evt && evt.type, err);
            }
            markActivity();
            if (evt.type === "chat_end") { ended = true; break; }
          }
        }
      } catch (err) {
        streamErr = err;
      }

      if ((streamErr || !ended) && streamErr?.name !== "AbortError" && !agentRow?._stopRequested && !signal?.aborted) {
        clearInterval(heartbeat);
        try { await reader.cancel(); } catch {}
        const recovered = await recoverDisconnectedTurn(
          cid, agentRow, ctx, opts, prevAssistantCount, turnSentAt, sawChatStart, signal
        );
        if (recovered) return;
      }
      if (streamErr) throw streamErr;
    } finally {
      try { await reader.cancel(); } catch {}
      clearInterval(heartbeat);
      if (!agentRow?._handedOffToSSE && !agentRow?._recoveredCompleted) {
        if (agentRow) {
          updateThinkLine(agentRow, false);
          const meta = agentRow.querySelector(".bubble-meta");
          if (meta) meta.classList.remove("streaming");
          // Move tool strip below the bubble + apply faded "done-pill" styling
          // so it looks like a footnote, not part of the answer.
          finalizeToolGroup(agentRow);
          // Fold the whole work unit (thinking + tools) under one "Worked for Xs".
          collapseWorkBlock(agentRow);
          // Settle the OSINT recon card (stop the live pulse, show the summary).
          osintCardFinalize(agentRow);
          secretRailFinalize(agentRow);
          attackRailFinalize(agentRow);
          const revealerDeck = document.querySelector("#revealer-deck");
          if (revealerDeck) delete revealerDeck.dataset.rtEngagement;
        }
        // Safety net: the model ran tools or thought for a while but ended without a
        // visible answer. Show what we have, promoting the thinking tail if it is
        // substantive.
        if (!agentRow?._stopRequested && !signal?.aborted && bubble && bubble.classList.contains("hidden")) {
          const { thinking, content } = splitThinking(buf);
          const cascadeRes = splitCascade(content);
          const hasCascade = cascadeRes.cascade && cascadeRes.cascade.length > 0;
          const hadTools = toolStack && toolStack.children.length > 0;
          
          if (!hasCascade) {
            bubble.classList.remove("hidden");
            bubble.classList.add("quiet");
            // Reply came back empty/incomplete — flag so the retry button pulses.
            state.attentionRetry = true;
            // All empty-state branches render as an info icon + italic text (.bubble.quiet
            // in CSS). Two shapes need different handling:
            //   A) The buffer ends inside a closed think block: the model put its whole
            //      reply in the tags and closed them as its last tokens. The "thinking"
            //      is the answer, so promote all of it.
            //   B) No closing tag: a genuine runaway (budget cut or reasoning loop).
            //      Keep the "spent its budget" wall with the reasoning tail.
            if (!hadTools && thinking && thinking.length > 40) {
              if (THINK_CLOSE_RE.test((buf || "").replace(/\s+$/, "").slice(-200))) {
                bubble.classList.add("quiet");
                state.attentionRetry = false;   // there IS a readable reply — nothing to retry
                bubble.innerHTML =
                  `<i class="quiet-icon ph ph-info"></i>` +
                  `<div class="quiet-text">` +
                    renderMarkdown("> The model wrote its answer as **thinking**. The full text is below.\n\n" + thinking) +
                  `</div>`;
              } else {
                const tail = thinking.length > 900 ? "…" + thinking.slice(-900) : thinking;
                bubble.innerHTML =
                  `<i class="quiet-icon ph ph-info"></i>` +
                  `<div class="quiet-text">` +
                    `<div>The model reached its reply limit while thinking. Last thoughts:</div>` +
                    `<pre class="think-tail">${esc(tail)}</pre>` +
                  `</div>`;
              }
            } else {
              let msg = "No response — the model may have crashed or hit a context limit. Check the backend console for errors.";
              if (hadTools) {
                msg = "model ended turn without a reply — ask it what it found, or try again";
              } else if (state.settings.num_predict > 0 && state.settings.num_predict < 50) {
                msg = `No response — Max reply tokens is set very low (${state.settings.num_predict}). Try raising it in Settings.`;
              } else if (state.settings.num_predict === 0) {
                msg = "No response — Max reply tokens is set to 0. Try raising it in Settings.";
              }
              bubble.innerHTML =
                `<i class="quiet-icon ph ph-info"></i>` +
                `<span class="quiet-text">${esc(msg)}</span>`;
            }
          }
        }
      }
    }
  }


  // strip reasoning wrappers from several model families so the chat bubble
  // only shows the final answer. Accumulate thinking text into the think line.
  function splitThinking(buf) {
    // Tags seen: <think>, <thinking>, <reasoning>, <|thinking|>...<|/thinking|> and
    // bracketed [thought], [thinking], [reasoning], [scratchpad]. Many local models
    // (Qwen/DeepSeek/Nemotron) emit a bare </think> with no opener, sometimes
    // several times between tool rounds.
    //
    // Boundary rule: a closing tag followed by an answer always wins. Chats saved
    // by older bridge builds separate reasoning with a bare marker line instead,
    // the answer glued straight after, sometimes with a closing tag after it:
    //     <think>planning...\n responseHere is the answer...
    //     <think>planning...\n responseHere is the answer...</think>
    // The marker counts only after a reasoning opener and only when no answer
    // follows the last closing tag, so an answer line like `ResponseEntity<T>`
    // never splits the reply.
    //
    // Marker lookahead: the char after "response" must start the answer (a
    // letter, digit or tool-call block). A space or punctuation means ordinary
    // prose ("the response was..."), and a trailing "s" at a word boundary is the
    // plural; both are excluded.
    const firstOpen = buf.search(/<(?:think|thinking|reasoning)>|<\|thinking\|>|\[(?:thought|thinking|reasoning|scratchpad)\]/i);
    const markerRe = /(?:\n\s*|\s+)response(?=[A-Za-z0-9<])(?![sS](?:\b|$))/gi;
    let lastMarker = -1;
    let lastMarkerEnd = -1;
    let mm;
    while (firstOpen >= 0 && (mm = markerRe.exec(buf)) !== null) {
      if (mm.index < firstOpen) continue;
      lastMarker = mm.index;
      lastMarkerEnd = mm.index + mm[0].length;
    }

    // A template may stream the boundary as its own line and send the answer in
    // the next delta; recognize that pending state right away, or the scratchpad
    // flashes as answer markdown.
    if (lastMarker < 0 && firstOpen >= 0) {
      const pendingMarker = /(?:^|\n)[ \t]*response[ \t]*$/i.exec(buf);
      if (pendingMarker && pendingMarker.index > firstOpen) {
        lastMarker = pendingMarker.index;
        lastMarkerEnd = buf.length;
      }
    }

    const closeRe = /<\/(?:think|thinking|reasoning)>|<\|\/thinking\|>|\[\/(?:thought|thinking|reasoning|scratchpad)\]/gi;
    let lastClose = -1;
    let m;
    while ((m = closeRe.exec(buf)) !== null) lastClose = m.index + m[0].length;
    const answerAfterClose = lastClose >= 0 && buf.slice(lastClose).trim() !== "";

    let thinking = "";
    let content = "";
    if (lastMarker >= 0 && !answerAfterClose) {
      thinking = buf.slice(0, lastMarker);
      content = buf.slice(lastMarkerEnd);
    } else if (lastClose >= 0) {
      thinking = buf.slice(0, lastClose);
      content = buf.slice(lastClose);
    } else {
      // no closing tag yet — if an opening tag is present, everything from it is in-flight thinking
      const openIdx = buf.search(/<(?:think|thinking|reasoning)>|<\|thinking\|>|\[(?:thought|thinking|reasoning|scratchpad)\]/i);
      if (openIdx >= 0) {
        content = buf.slice(0, openIdx);
        thinking = buf.slice(openIdx);
        
        // Implicit close: if the model forgot to close the think tag but started a
        // native tool call, treat the tool call opener as the end of the thinking block.
        let implicitCloseIdx = thinking.search(/<\/?tool_call>|<\|tool_call>|<call:[a-zA-Z0-9_\-]+>|\[TOOL_CALLS\]|```tool_call/i);
        if (implicitCloseIdx > 0) {
          content += thinking.slice(implicitCloseIdx);
          thinking = thinking.slice(0, implicitCloseIdx);
        } else {
          // Some Qwen3.x builds drop the closing tag and glue the answer after the
          // " response" marker ("<think>...\n responsehey there"): treat the marker as
          // the end of thinking and drop it.
          const respM = thinking.match(/\n\s*response/);
          if (respM && respM.index > 0) {
            content += thinking.slice(respM.index + respM[0].length);
            thinking = thinking.slice(0, respM.index);
          }
        }
      } else {
        content = buf;
      }
    }
    const stripTags = /<\/?(?:think|thinking|reasoning)>|<\|\/?thinking\|>|\[\/?(?:thought|thinking|reasoning|scratchpad)\]/gi;
    thinking = thinking.replace(stripTags, "").trim();
    content = content.replace(stripTags, "");
    // strip model-specific content delimiters that leak into output:
    //   GLM 4.x: ◁begin_of_box▷ … ◁end_of_box▷  and the <|…|> variants
    //   Command-R: <|START_OF_TURN_TOKEN|> etc.
    //   generic: <|im_start|>assistant / <|im_end|>, <|eot_id|>, [INST] wrappers
    const junk = [
      /◁\|?begin_of_box\|?▷/gi,
      /◁\|?end_of_box\|?▷/gi,
      /<\|?begin_of_box\|?>/gi,
      /<\|?end_of_box\|?>/gi,
      /<\|im_start\|>(?:assistant|user|system)?/gi,
      /<\|im_end\|>/gi,
      /<\|eot_id\|>/gi,
      /<\|start_header_id\|>[\s\S]*?<\|end_header_id\|>/gi,
      /<\|(?:START|END)_OF_TURN_TOKEN\|>/gi,
      /<\|begin_of_text\|>/gi,
      /<\|end_of_text\|>/gi,
      /\[\/?INST\]/gi,
      /<s>|<\/s>/gi,
      // Orphan tool_call tags: the bridge only strips matched
      // <tool_call>...</tool_call> pairs, and Gemma and some tunes leave a lone
      // "</tool_call>" or "</" after their last real call.
      /<\/?tool_call>/gi,
      /<\/?function(?:=\w+)?>/gi,
      // Quote-token delimiters: Gemma 4's tool-call dialect uses <|"|> as a string
      // delimiter. The bridge parses valid <|tool_call> blocks before this filter,
      // so anything here is an orphan or partial emit.
      /<\|"\|>/g,
      /<\|'\|>/g,
      // <|tool_call> tags are not stripped here: the naked body (NAME{...}) would
      // leak because renderMarkdown could no longer find the block bounds.
      // renderMarkdown strips the whole block instead.
    ];
    for (const re of junk) { thinking = thinking.replace(re, ""); content = content.replace(re, ""); }
    // Trailing partial tag when the stream cuts mid-tag (`<`, `</`, `</to`,
    // `</tool_call`, `</think` ...) plus whitespace before it. Scoped to known tag
    // names so a legitimate trailing `<` in prose survives.
    content = content.replace(/\s*<\/?(?:tool_call|tool|call|think|thinking|reasoning|function|im_start|im_end)\w*\s*$/i, "");
    content = content.replace(/\s*\[\/?(?:thought|thinking|reasoning|scratchpad)\w*\s*$/i, "");
    content = content.replace(/\s*<\/\s*$/, "");  // bare "</" with nothing after
    content = content.replace(/\s*\[\/?\s*$/, ""); // bare "[" or "[/" with nothing after
    return { thinking: thinking.trim(), content };
  }

  // Some reasoning templates stream an untagged scratchpad and reveal the
  // boundary later with a standalone `response` marker, so keep obvious planning
  // prose in the thought surface while live. Presentation only: the final event
  // uses splitThinking alone, so a direct answer that happens to match is never
  // lost.
  function isLikelyLiveWorkingNotes(text) {
    const sample = String(text || "").trimStart().slice(0, 1800);
    if (sample.length < 24) return false;
    const startsLikePlanning = /^(?:hmm\b|okay\b|ok\b|we need\b|i need\b|let me\b|let's\b|now (?:i|we|let)\b|need to\b|the user\b|user wants\b|i should\b|i'll\b)/i.test(sample);
    const planningHits = sample.match(
      /\b(?:let me|we need|i need|need to|let's|i'll|i should|careful|plan(?:ning)?|first i|then i)\b/gi
    ) || [];
    return startsLikePlanning || planningHits.length >= 3;
  }

  function splitCascade(buf) {
    let cascade = null;
    let content = buf;
    
    // Match <cascade>, \<cascade\>, or &lt;cascade&gt;
    const cascadeRe = /(?:<|&lt;|\\<)cascade(?:>|&gt;|\\>)([\s\S]*?)(?:<|&lt;|\\<)\/cascade(?:>|&gt;|\\>)/i;
    const match = cascadeRe.exec(buf);
    
    if (match) {
      const list = match[1].trim().replace(/&quot;/g, '"');
      // As written first: an apostrophe in a suggestion ("Don't change it") is not a quote mark.
      for (const text of [list, list.replace(/['‘’]/g, '"')]) {
        try {
          const items = JSON.parse(text);
          cascade = Array.isArray(items) ? items.filter(item => typeof item === "string" && item.trim()) : null;
          break;
        } catch (e) {}
      }
      if (!cascade?.length) cascade = null;
      content = buf.replace(cascadeRe, "").trim();
    } else {
      // Hide partial tags while streaming (handles <, \<, and &lt;)
      content = content.replace(/(?:<|&lt;|\\<)cascade[\s\S]*$/i, "").trim();
      // Catch even smaller partials like `<cas` at the absolute end of the stream
      content = content.replace(/(?:<|&lt;|\\<)c(?:a(?:s(?:c(?:a(?:d(?:e)?)?)?)?)?)?$/i, "").trim();
    }
    
    return { cascade, content };
  }

  // The suggestions under a reply. design.css shows them under the newest reply only.
  function suggestionsHtml(list) {
    if (!list?.length) return "";
    return `<div class="suggestions" role="group" aria-label="Suggestions">${
      list.map(text => `<button type="button" class="btn">${esc(text.trim())}</button>`).join("")}</div>`;
  }

  // Status label for the pure-reasoning phase. Echoing the user message back
  // reads as parroting, so anchor on a named file ("Thinking about
  // BlogPost.tsx") or stay generic ("Thinking..."); the action phases carry the
  // detail.
  function thinkingLabel() {
    const msgs = state.messages || [];
    let req = "";
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === "user") {
        let t = msgs[i].content;
        if (Array.isArray(t)) t = t.map(p => (p && p.type === "text") ? p.text : "").join(" ");
        req = String(t || "");
        break;
      }
    }
    const file = req.match(/[\w./\\-]+\.(?:tsx?|jsx?|mjs|cjs|py|css|scss|html?|json|md|ya?ml|rs|go|java|rb|php|sql|sh|ps1|toml|cpp|cs)\b/i);
    if (file) return `Thinking about ${file[0].split(/[\\/]/).pop()}`;
    return "Thinking…";
  }

  function toolProgressLabel(evt) {
    const name = String(evt.name || "tool");
    const file = String(evt.path || "").split(/[\\/]/).pop();
    const verb = name.includes("edit") ? "Editing" : /write|save/.test(name) ? "Writing" : "Preparing";
    const lines = Number(evt.lines) || 0;
    return `${verb} ${file || name.replaceAll("_", " ")} · ${lines} line${lines === 1 ? "" : "s"}`;
  }

  // Which orb shape a tool call shows. Order matters: web_search is a search,
  // remote_read_file is a connection, git_diff is reading.
  function orbPhaseForTool(name) {
    name = String(name || "");
    if (name === "update_plan") return "planning";
    if (/search|find|grep|project_map/.test(name)) return "searching";
    if (/web|http|fetch|remote|mcp_|connect|recon_|tcp_send|cors_probe/.test(name)) return "connecting";
    if (/^(read_|list_directory|file_inspect|strings_dump|binary_inspect|disasm_at|ghidra_analyze|decompile_apk|load_skill|parse_|analyze_|git_(status|log|diff|show))/.test(name)) return "reading";
    if (/^(run_|sandbox_|session_|git_)|shell|check_syntax/.test(name)) return "running";
    return "working";
  }

  // While a model works, the arrow before "Thinking" draws itself and the word lights up
  // behind it, letter by letter; then both fade and it starts over. The lit word is a second
  // copy laid exactly over the quiet one, so nothing changes place. Every part starts at the
  // same moment of the page's clock: a new word or a redrawn row joins in, it never restarts.
  const THINK_BEAT = 2600;
  const thinkCalm = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const loopThink = (el, frames) => {
    el.animate(frames, { duration: THINK_BEAT, iterations: Infinity }).startTime = 0;
  };
  function drawThinkArrow(container) {
    const caret = container.querySelector(".think-caret");
    if (!caret || caret.querySelector(".think-draw:not(.leaving)")) return;
    caret.insertAdjacentHTML("beforeend",
      '<svg class="think-draw" viewBox="0 0 256 256" aria-hidden="true"><path pathLength="100" d="M96 48l80 80-80 80"/></svg>');
    loopThink(caret.lastElementChild.firstElementChild, [
      { strokeDashoffset: 110, easing: "cubic-bezier(.4,0,.2,1)" }, { strokeDashoffset: 0, offset: .26 },
      { strokeDashoffset: 0, offset: .62, easing: "cubic-bezier(.4,0,.2,1)" },
      { strokeDashoffset: -110, offset: .88 }, { strokeDashoffset: -110 }]);
  }
  /** What the line says while the model works; without a text, what it says already. */
  function sayThinking(container, text) {
    const title = container?.querySelector(".think-title");
    if (!title) return;
    text = String(text ?? title.textContent);
    container._said = text;
    if (container.classList.contains("think-line")) sayBeside(container, /^Writing\b/.test(text) ? "" : text);
    if (thinkCalm?.matches || !title.animate) {
      if (title.textContent !== text) title.textContent = text;
      return;
    }
    container.classList.add("think-live");
    drawThinkArrow(container);
    let lit = title.querySelector(".think-lit");
    if (!lit) {
      title.textContent = "";
      title._letters = [];
      lit = document.createElement("span");
      lit.className = "think-lit";
      lit.setAttribute("aria-hidden", "true");
      title.appendChild(lit);
    }
    // Only what changed is written again: "Still thinking · 12s" swaps its last digits.
    const letters = [...text], had = title._letters;
    let same = 0;
    while (same < had.length && had[same][0].textContent === letters[same]) same++;
    had.splice(same).forEach(pair => pair.forEach(el => el.remove()));
    for (let n = same; n < letters.length; n++) {
      const quiet = document.createElement("span"), bright = document.createElement("span");
      quiet.textContent = bright.dataset.c = letters[n];
      lit.before(quiet);
      lit.appendChild(bright);
      const at = Math.min(.55, (260 + n * 42) / THINK_BEAT);
      loopThink(bright, [{ opacity: 0 }, { opacity: 0, offset: at }, { opacity: 1, offset: at + .06 },
        { opacity: 1, offset: .64 }, { opacity: 0, offset: .86 }, { opacity: 0 }]);
      had.push([quiet, bright]);
    }
  }
  // A finished plan is one line, and the thinking is folded into it. Until the reply starts
  // that line goes on with what the model does, so it never looks finished too early.
  function sayBeside(container, text) {
    const now = container.parentElement?.querySelector(":scope > #plan-panel.plan-complete .plan-done-now");
    if (!now || text === (now._now || "")) return;
    now._now = text;
    now.classList.toggle("on", !!text);
    if (text) sayThinking(now, text);
    else setTimeout(() => {   // faded out: nothing goes on moving unseen
      if (now._now) return;
      now.firstElementChild.textContent = "";
      now.firstElementChild._letters = null;
    }, 200);
  }
  /** Done or stopped: the drawn arrow fades into the quiet one and the last words come in. */
  function settleThinking(container, text) {
    const title = container?.querySelector(".think-title");
    if (!title) return;
    sayBeside(container, "");
    title.textContent = text;
    title._letters = null;
    if (!container.classList.contains("think-live")) return;
    container.classList.remove("think-live");
    if (thinkCalm?.matches) { container.querySelectorAll(".think-draw").forEach(el => el.remove()); return; }
    title.animate([{ opacity: 0 }, { opacity: 1 }], 200);
    container.querySelectorAll(".think-draw").forEach(svg => {
      const path = svg.firstElementChild, reached = getComputedStyle(path).strokeDashoffset;
      path.getAnimations().forEach(a => a.cancel());
      path.style.strokeDashoffset = reached;
      svg.classList.add("leaving");
      svg.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 260, fill: "forwards" }).finished
        .catch(() => {}).then(() => svg.remove());
    });
  }
  window.Acc.sayThinking = sayThinking;
  window.Acc.settleThinking = settleThinking;

  // The words change when the work does, not at every short step in between ("Working…" for
  // a file read in 5 ms): a new word comes once something else has been true for a moment.
  const SAY_AFTER_MS = 450;
  function sayInTime(container, label) {
    const next = container._sayNext;
    if (!label || label === container._said || container.classList.contains("done")) {
      clearTimeout(next?.timer);
      container._sayNext = null;
      sayThinking(container, label || undefined);
    } else if (next) next.label = label;
    else {
      const wait = container._sayNext = { label };
      wait.timer = setTimeout(() => {
        container._sayNext = null;
        if (!container.classList.contains("done")) sayThinking(container, wait.label);
      }, SAY_AFTER_MS);
    }
  }

  function updateThinkLine(row, running, label) {
    const writing = /^Writing\b/.test(label || "");
    window.AccurettaOrb?.setState(row, running ? (writing ? "composing" : "thinking") : "idle");
    const container = row.querySelector(".think-container");
    if (!container) return;
    const icon = container.querySelector(".think-check-icon");
    // A tool_progress label stays until any other status replaces it.
    if (!running || label !== container.dataset.progressLabel) delete container.dataset.progressLabel;

    if (running) {
      if (!container._thinkStart) container._thinkStart = Date.now();
      if (!container._phaseStart) container._phaseStart = Date.now();
      container.dataset.phase = writing ? "writing" : "thinking";
      // Re-entering activity (a new thinking phase, or a tool after some answer
      // text): clear the finished look so the line comes alive again.
      if (writing) sayBeside(container, "");   // at once: the reply is here
      sayInTime(container, label);
      container.classList.remove("done");
      if (icon) icon.className = "ph ph-brain think-check-icon";
      return;
    }
    // Close the current phase and retain accumulated time if reasoning resumes
    // after a tool result.
    clearTimeout(container._sayNext?.timer);
    container._sayNext = null;
    container.classList.add("done");
    if (container._phaseStart) {
      container._thinkElapsed = (container._thinkElapsed || 0) + (Date.now() - container._phaseStart);
      container._phaseStart = 0;
    }
    delete container.dataset.phase;
    const elapsed = container._thinkElapsed ? Math.max(1, Math.round(container._thinkElapsed / 1000)) : 0;
    const fmt = elapsed >= 60
      ? `${Math.floor(elapsed / 60)}m ${elapsed % 60}s`
      : `${elapsed}s`;
    // With tools the line ends as "Worked for", at once: not one text and then another.
    const finalLabel = window.Acc.workedLabel?.(row) || (elapsed > 0
      ? `Thought for ${fmt}`
      : (label || "Thought for a moment"));
    settleThinking(container, finalLabel);
    if (icon) icon.className = "ph ph-check-circle think-check-icon done";
  }
  return {
    stoppedTurnMarkup, renderStoppedTurn, setPermsChipIcon, setGoalModeUI, turnGoalOff, send,
    setStreamingUI, stopStreaming, streamChat, splitThinking, isLikelyLiveWorkingNotes,
    splitCascade, suggestionsHtml, thinkingLabel, toolProgressLabel, orbPhaseForTool, updateThinkLine,
  };
};
