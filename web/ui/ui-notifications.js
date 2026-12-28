/* SPDX-License-Identifier: AGPL-3.0-only */
/* notifications & audio: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["notifications"] = ({ isMobile, state }) => {
  // One set of sounds across Accuretta: the notch's cues (sound-cues.js) for a
  // request arriving and a long turn finishing or failing.
  let _lastSound = 0;
  function soundOn() { return state.settings ? state.settings.sound_notifications !== false : true; }
  function reserveSoundSlot() {
    const now = performance.now();
    if (now - _lastSound < 1200) return false;
    _lastSound = now;
    return true;
  }
  // So the settings toggle can preview a chime right away (it lives in another file).
  function resetSoundSlot() { _lastSound = 0; }
  function playCue(name) {
    if (!soundOn() || !reserveSoundSlot()) return;
    window.AccurettaSound?.play(name);
  }
  // The notch already sounds every request on this PC, so the main window
  // stays quiet then: one sound, not two. A phone or another PC still sounds.
  function notchSoundsApprovals() {
    return !!state.settings?.notch_enabled && !state.clientContext?.remote;
  }
  function playApprovalSound() { if (!notchSoundsApprovals()) playCue("gate"); }
  function playCompletionSound() { playCue("done"); }
  function playFailureSound() { playCue("error"); }
  // A phone gives the sound system back when it's minimized, so it is unlocked at the next tap
  // again. The microphone's own tap opens the microphone instead.
  document.addEventListener("pointerdown", (e) => {
    if (soundOn() && !e.target?.closest?.("#btn-mic")) window.AccurettaSound?.unlock();
  }, { capture: true });
  document.addEventListener("visibilitychange", () => { if (document.hidden && isMobile()) window.AccurettaSound?.release(); });

  // The browser's own pop-up, for a page in the background. A phone has no such pop-up
  // (Safari doesn't even have the name): there it's the switch in ui-lock-notes.js.
  function popUp(title, body) {
    if (document.visibilityState === "visible" || typeof Notification === "undefined" || isMobile()) return;
    if (Notification.permission === "granted") {
      const n = new Notification(title, { body, icon: "/assets/brand/logo-mark-dark.png" });
      n.onclick = () => { window.focus(); n.close(); };
    } else if (Notification.permission === "default") {
      Notification.requestPermission();
    }
  }

  const chatName = (id) => state.chats?.chats?.[id || state.liveTurn?.chatId || state.chatId]?.title || "Accuretta";

  function notifyApproval(approval) {
    playApprovalSound();   // always audible (when enabled) — approvals are the point
    popUp(`Approval required: ${chatName(approval?.chat_id)}`, approval?.title || "An action is waiting for your approval.");
  }

  const COMPLETION_SOUND_MIN_MS = 40000;

  // End-of-task notifications stay quiet for quick replies. Approval alerts
  // remain immediate because the agent is blocked waiting for the user.
  function notifyCompletion(durMs) {
    if ((durMs || 0) < COMPLETION_SOUND_MIN_MS) return;
    playCompletionSound();
    popUp(`Finished: ${chatName()}`, "The reply is ready.");
  }

  function notifyFailure(message, durMs) {
    if ((durMs || 0) < COMPLETION_SOUND_MIN_MS) return;
    playFailureSound();
    popUp(`Stopped with an error: ${chatName()}`, message || "Completed work has been saved.");
  }
  return { resetSoundSlot, playCue, notifyApproval, notifyCompletion, notifyFailure };
};
