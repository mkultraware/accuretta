/* SPDX-License-Identifier: AGPL-3.0-only */
/* bootstrap: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["bootstrap"] = ({
  $, api, applyTheme, checkModelAdvisor, initAppUpdateCheck, initCostWidget, initLockNotes,
  initWorkbench, initWorkflowUI, isMobile, loadChats, loadClientContext, loadModels, loadSettings,
  loadWorkspace, newChat, openRequestedChat, renderChatList, renderLockNotes, renderModelPill,
  renderStatus, renderWorkspace, selectChat, startApprovalSync, state,
  subscribeSSE, syncCompactShell, wireEvents,
}) => {
  async function boot() {
    // on-device hint
    if (isMobile()) document.body.classList.add("is-mobile");
    syncCompactShell();

    await Promise.all([
      loadSettings(),
      loadWorkspace(),
      loadChats(),
      loadModels(),
    ]);

    // Pick or create the current chat. A ?chat= deep link (the notch's "Open in
    // main app") wins over the most recent chat when that chat exists.
    const deepChatId = new URLSearchParams(location.search).get("chat");
    // A phone starts on its list of sessions, unless a link names a chat.
    state.startingUp = isMobile() && !deepChatId;
    if (state.startingUp) state.mobileTab = "sessions";
    if (deepChatId && state.chats.order.includes(deepChatId)) {
      await selectChat(deepChatId);
    } else if (state.chats.order.length) {
      await selectChat(state.chats.order[0]);
    } else {
      await newChat();
    }
    state.startingUp = false;

    applyTheme(state.settings.theme || "light");
    renderStatus();
    renderModelPill();
    renderChatList();
    renderWorkspace();
    reflectIdeToggles();

    wireEvents();
    initWorkflowUI();
    initWorkbench();
    subscribeSSE();
    startApprovalSync();
    initCostWidget();
    initAppUpdateCheck();
    initLockNotes();
    loadClientContext().catch(() => {}).then(renderLockNotes);   // it knows the secure address
    setTimeout(() => checkModelAdvisor({ notify: true }).catch(() => {}), 1200);

    // Belt-and-braces chat sync: an SSE reconnect or missed chat_start could hide
    // notch-born sessions until reload, so refresh the rail on any focus or
    // visibility return (the 10s poll can't fire while backgrounded).
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && !state.streaming) {
        loadChats().then(renderChatList).catch(() => {});
      }
    });
    window.addEventListener("focus", () => {
      if (!state.streaming) loadChats().then(renderChatList).catch(() => {});
      openRequestedChat();
    });

    // No re-tune on boot (2026-12-11): it applied a grown context and restarted
    // the model on its own. A context grown while the model was loaded did not
    // fit llama.cpp's own check, so part of Qwen4 ran on the CPU (138 -> 3.6
    // tok/s writing). Tunes now change only when the user asks (Suggest values,
    // an advisor suggestion they apply, or loading a model with no saved setup).
  }

  function reflectIdeToggles() {
    const tw = $("#toggle-tailwind");
    if (tw) tw.classList.toggle("on", !!state.settings.use_tailwind_cdn);
    const mf = $("#toggle-multifile");
    if (mf) mf.classList.toggle("on", !!state.settings.ide_multifile);
  }
  return { boot, reflectIdeToggles };
};
