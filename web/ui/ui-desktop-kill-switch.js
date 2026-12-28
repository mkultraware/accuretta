/* SPDX-License-Identifier: AGPL-3.0-only */
/* session-scoped desktop kill switch: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["desktop-kill-switch"] = ({
  $, esc, loadChats, newChat, renderChatList, selectChat, state, toast,
}) => {
  async function refreshSessionDesktopState() {
    const btn = $("#btn-session-desktop");
    if (!btn) return;
    if (!state.chatId || !state.settings.desktop_enabled) {
      btn.hidden = true;
      return;
    }
    btn.hidden = false;
    try {
      const r = await fetch(`/api/desktop/chat-state/${state.chatId}`).then(x => x.json());
      state.sessionDesktopDisabled = !!r.disabled;
    } catch { state.sessionDesktopDisabled = false; }
    // `is-disabled` matches the `#btn-session-desktop.is-disabled` rule in app.css
    // (red border / tint while off).
    btn.classList.toggle("is-disabled", state.sessionDesktopDisabled);
    btn.title = state.sessionDesktopDisabled
      ? "Desktop automation OFF for this chat — click to re-enable"
      : "Desktop automation ON for this chat — click to disable";
  }

  async function toggleSessionDesktop() {
    if (!state.chatId) return;
    const next = !state.sessionDesktopDisabled;
    try {
      await fetch("/api/desktop/chat-toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: state.chatId, disabled: next }),
      });
      state.sessionDesktopDisabled = next;
      refreshSessionDesktopState();
      toast(next ? "Desktop off for this chat" : "Desktop on for this chat", "info", 2200, "sess-desk");
    } catch (e) {
      toast("Toggle failed: " + e.message, "err", 2800);
    }
  }

  // Promise-based replacement for window.confirm() in the app's modal style.
  // Resolves true on confirm, false on cancel / Escape / scrim click.
  function confirmModal(opts = {}) {
    const {
      title = "Are you sure?",
      message = "",
      confirmText = "Confirm",
      cancelText = "Cancel",
      danger = false,
      icon = danger ? "ph-warning-circle" : "ph-question",
    } = opts;
    return new Promise((resolve) => {
      const scrim = document.createElement("div");
      scrim.className = "modal-scrim";
      const modal = document.createElement("aside");
      modal.className = "modal confirm-modal";
      modal.setAttribute("role", "dialog");
      modal.setAttribute("aria-modal", "true");
      modal.innerHTML = `
        <div class="modal-head">
          <i class="ph ${icon}"></i>
          <h3>${esc(title)}</h3>
          <button class="iconbtn" data-act="cancel" aria-label="Cancel"><i class="ph ph-x"></i></button>
        </div>
        <div class="modal-body">
          ${message ? `<p>${esc(message)}</p>` : ""}
          <div class="confirm-actions">
            <button class="btn" data-act="cancel">${esc(cancelText)}</button>
            <button class="btn ${danger ? "danger" : "accent"}" data-act="confirm">${esc(confirmText)}</button>
          </div>
        </div>`;
      document.body.appendChild(scrim);
      document.body.appendChild(modal);
      // Next frame so the .open transition animates in rather than snapping.
      requestAnimationFrame(() => { scrim.classList.add("open"); modal.classList.add("open"); });

      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        document.removeEventListener("keydown", onKey);
        scrim.classList.remove("open");
        modal.classList.remove("open");
        setTimeout(() => { scrim.remove(); modal.remove(); }, 220);
        resolve(result);
      };
      const onKey = (e) => {
        if (e.key === "Escape") { e.preventDefault(); finish(false); }
        else if (e.key === "Enter") { e.preventDefault(); finish(true); }
      };
      modal.querySelectorAll('[data-act="cancel"]').forEach(b => b.addEventListener("click", () => finish(false)));
      modal.querySelector('[data-act="confirm"]').addEventListener("click", () => finish(true));
      scrim.addEventListener("click", () => finish(false));
      document.addEventListener("keydown", onKey);
      // A keyboard goes on from the button that answers. On a touch screen that would only
      // draw a ring around it, so the dialog itself takes the focus.
      const touch = matchMedia("(pointer: coarse)").matches;
      if (touch) { modal.tabIndex = -1; modal.style.outline = "none"; }
      requestAnimationFrame(() => (touch ? modal : modal.querySelector('[data-act="confirm"]')).focus());
    });
  }

  async function deleteChat(id) {
    const chat = state.chats?.chats?.[id];
    const folder = String(chat?.github_worktree?.repo || chat?.project_workspace?.name || "").trim();
    const ok = await confirmModal({
      title: `Delete “${chat?.title && chat.title !== "new session" ? chat.title : "New session"}”?`,
      message: `The chat, its previews and its undo steps are removed from this PC. ${folder ? `Files in ${folder} stay. ` : ""}This can’t be undone.`,
      confirmText: "Delete session",
      cancelText: "Cancel",
      danger: true,
    });
    if (!ok) return;
    for (;;) {
      const reply = await fetch(`/api/chats/${id}`, { method: "DELETE", signal: AbortSignal.timeout?.(10000) }).catch(() => null);
      if (reply?.ok || reply?.status === 404) break;       // 404: deleted already, in another window
      // A dialog, because a phone showing its list has no place for a notice.
      if (!await confirmModal({
        title: "Couldn’t delete the session",
        message: "The app didn’t respond. Check the connection and try again.",
        confirmText: "Try again",
      })) return;
    }
    await forgetChat(id);
  }

  // A deleted session leaves this window, whichever window or phone deleted it. One left open
  // would take messages the bridge no longer saves.
  const forgotten = new Set();
  async function forgetChat(id) {
    if (forgotten.has(id)) return;
    forgotten.add(id);
    state.messageQueues.delete(id);
    await loadChats().catch(() => {                         // no connection: at least gone from here
      delete state.chats.chats[id];
      state.chats.order = state.chats.order.filter(other => other !== id);
    });
    if (state.chatId === id) {
      state.queueEditId = null;
      state.stayOnList = state.mobileTab !== "chat";       // a phone keeps showing its list
      try {
        if (state.chats.order.length) await selectChat(state.chats.order[0]);
        else await newChat();
      } finally { state.stayOnList = false; }
    } else {
      renderChatList();
    }
    localStorage.removeItem("accuretta:draft:" + id);      // last: leaving a session saves its draft
  }
  return { refreshSessionDesktopState, toggleSessionDesktop, confirmModal, deleteChat, forgetChat };
};
