/* SPDX-License-Identifier: AGPL-3.0-only */
/* Lock screen notifications (phones): the switch in Settings, the steps an iPhone needs
   before it allows one, and opening the chat a tapped notification is about. The PC's side
   is accuretta/server/phone_push.py, what shows them is web/js/push-worker.js. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["lock-notes"] = ({ $, api, loadClientContext, openRequestedChat, openSettingsAt, state }) => {
  const WORKER = "/web/js/push-worker.js";
  const KEY = "accuretta:lock-notes";      // this phone asked for them
  const apple = /iPhone|iPad|iPod/.test(navigator.userAgent);
  const isOn = () => localStorage.getItem(KEY) === "1";
  const onIcon = () => navigator.standalone || matchMedia("(display-mode: standalone)").matches;
  let busy = false, said = "";

  // A phone shows nobody its errors, so the PC writes down how far it got.
  const note = (step, detail = "", failed = false) => post("step", { step, detail, failed }).catch(() => ({}));
  const phoneName = () => (/(?:iPhone|CPU) OS [\d_]+|Android [\d.]+/.exec(navigator.userAgent)?.[0] || "")
    + " " + (/Version\/[\d.]+/.exec(navigator.userAgent)?.[0] || "");

  // Nothing on the way may wait forever or fail in the browser's own words: `what` is what
  // the person reads, the browser's reason goes along to the PC.
  function within(seconds, job, what) {
    let timer;
    const late = new Promise((_, stop) => { timer = setTimeout(() => stop(new Error("no answer")), seconds * 1000); });
    return Promise.race([job, late]).catch(err => { throw Object.assign(new Error(what), { why: `${err?.name || ""} ${err?.message || err}` }); })
      .finally(() => clearTimeout(timer));
  }

  // What still stands between this phone and a notification, first things first.
  function missing() {
    if (!window.isSecureContext) return "address";
    if (apple && !onIcon()) return "icon";
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) return "old";
    if (Notification.permission === "denied") return "denied";
    return "";
  }

  const WHY_NOT = {
    offline: "Offline mode is on, so nothing can be sent to this phone.",
    package: "The PC is missing a Python package. Run there: pip install cryptography",
  };

  function render() {
    const sw = $("#sw-lock-notes"), text = $("#lock-notes-text"), step = $("#btn-lock-notes");
    if (!sw || !text || !step) return;
    const need = missing(), on = !need && isOn();
    const first = apple ? "Step 1 of 2. " : "";
    const secure = state.remoteAccess?.serve?.url || "";
    sw.hidden = !!need;
    sw.classList.toggle("on", on);
    sw.setAttribute("aria-checked", String(on));
    text.textContent = said || {
      address: apple && onIcon()
        ? `This icon opens Accuretta's old address, and iPhones don't allow notifications there. Open ${secure || "the secure address"} in Safari and add that one to the Home Screen.`
        : secure
        ? first + "Phones only allow this at Accuretta's secure address."
        : first + "Phones only allow this at a secure address. Turn it on here; only your own Tailscale devices can open it.",
      icon: "Step 2 of 2. In Safari, tap Share (on newer iPhones it's behind the three dots next to the address), then Add to Home Screen. "
        + "Leave Open as Web App on. Then open Accuretta from the new icon: it brings you back here to turn this on.",
      old: apple ? "This needs iOS 16.4 or newer." : "This browser can't show notifications.",
      denied: `Notifications are blocked for Accuretta. Allow them in the ${apple ? "iPhone's Settings, under Notifications" : "phone's settings"}.`,
    }[need] || "Tells you when the agent needs your OK, and when a task longer than 40 seconds ends. Quiet while Accuretta is open in front of you, and while you're at the PC for tasks you started there. "
      + `Sent through ${apple ? "Apple" : "your phone's maker"}, encrypted so only this phone can read it.`;
    step.hidden = !(need === "address" || on);
    step.disabled = busy;
    step.textContent = need !== "address" ? "Send a test" : secure ? "Open the secure address" : "Turn on the secure address";
  }

  const say = message => { said = message; render(); };
  const keyBytes = key => Uint8Array.from(atob(key.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
  const post = (what, body) => api(`/api/phone-push/${what}`, { method: "POST", body: JSON.stringify(body) });

  // The PC's key and the part that shows the messages. Started while the phone asks its question.
  async function prepare() {
    const info = await within(15, api("/api/phone-push"), "The PC didn't answer. Check that Tailscale is on, then try again.");
    if (!info.ready) throw new Error(WHY_NOT[info.why] || "The PC can't send notifications.");
    await within(15, navigator.serviceWorker.register(WORKER, { scope: "/" }), "The phone couldn't load the notification part. Try again.");
    const worker = await within(15, navigator.serviceWorker.ready, "The notification part didn't start. Close Accuretta on the phone, open it again and retry.");
    return { worker, key: keyBytes(info.key) };
  }

  async function signUp(ready = prepare()) {
    const { worker, key } = await ready;
    let sub = await worker.pushManager.getSubscription();
    const had = sub?.options?.applicationServerKey;
    if (had && String(new Uint8Array(had)) !== String(key)) { await sub.unsubscribe(); sub = null; }   // another PC's
    sub = sub || await within(30, worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }),
      `${apple ? "Apple" : "The phone's notification service"} didn't accept the sign-up. Check the phone's internet connection and try again.`);
    const saved = await post("on", { subscription: sub.toJSON() });
    if (!saved.ok) throw new Error(WHY_NOT[saved.error] || saved.error || "The PC couldn't save this phone.");
    localStorage.setItem(KEY, "1");
  }

  async function signOff() {
    localStorage.removeItem(KEY);
    const worker = await navigator.serviceWorker.getRegistration("/");
    const sub = await worker?.pushManager.getSubscription();
    if (!sub) return;
    await post("off", { endpoint: sub.endpoint }).catch(() => {});
    await sub.unsubscribe();
  }

  async function run(job) {
    if (busy) return;
    busy = true;
    say("");
    try { await job(); }
    catch (err) {
      said = String(err?.message || err).slice(0, 220);
      note("stopped", `${said} (${err?.why || err?.name || ""}) ${phoneName()}`, true);
    }
    busy = false;
    render();
  }

  const flip = () => run(async () => {
    if (isOn()) return signOff();
    // Asked first, straight from the tap: iPhones ignore the question otherwise.
    const asked = Notification.requestPermission(), ready = prepare();
    ready.catch(() => {});      // told below, or not at all when the answer is no
    const answer = await asked;
    note("asked", `${answer} ${phoneName()}`);
    if (answer === "granted") return signUp(ready);
    if (answer === "default") said = "The phone didn't get an answer. Tap the switch again and choose Allow.";
  });

  const step = () => run(async () => {
    if (missing() === "address") {
      const url = state.remoteAccess?.serve?.url;
      if (url) { await within(2, note("open the secure address", phoneName()), "").catch(() => {}); location.href = url + "/?open=notifications"; return; }
      const done = await api("/api/remote/serve/enable", { method: "POST", body: "{}" });
      if (done.consent_url) { location.href = done.consent_url; return; }
      if (!done.url) throw new Error(done.error || "Tailscale couldn't turn it on.");
      await loadClientContext().catch(() => {});
      return;
    }
    const { worker } = await prepare();
    const sub = await worker.pushManager.getSubscription();
    if (!sub) await signUp();
    say("Lock the phone now. It arrives in 5 seconds.");
    const sent = await post("test", { endpoint: (sub || await worker.pushManager.getSubscription()).endpoint });
    said = sent.ok ? "Sent." : sent.error;
  });

  // Someone is looking at the app: what was on the lock screen has done its job.
  async function clearShown() {
    if (document.visibilityState !== "visible" || !isOn() || missing()) return;
    navigator.clearAppBadge?.().catch(() => {});
    const worker = await navigator.serviceWorker.getRegistration("/");
    (await worker?.getNotifications?.() || []).forEach(note => note.close());
  }

  function initLockNotes() {
    $("#sw-lock-notes")?.addEventListener("click", flip);
    $("#btn-lock-notes")?.addEventListener("click", step);
    navigator.serviceWorker?.addEventListener("message", event => {
      if (event.data?.type !== "accuretta:open-chat" || !event.data.chat) return;
      state._pendingOpenChat = event.data.chat;
      openRequestedChat();
    });
    document.addEventListener("visibilitychange", () => { clearShown().catch(() => {}); if (document.visibilityState === "visible") render(); });
    clearShown().catch(() => {});
    // Phones drop a sign-up now and then, and the PC may have lost it: renew it quietly.
    if (isOn() && !missing() && Notification.permission === "granted") signUp().catch(err => note("renewal stopped", err?.message || err));
    if (new URLSearchParams(location.search).get("open") === "notifications") {
      history.replaceState(null, "", "/");
      if (missing() === "icon") note("add the icon", phoneName());
      showSetting();
    } else if (onIcon() && !missing() && !isOn()) {
      // The new icon knows nothing of the page that asked for it; the PC does.
      note("opened from the icon", phoneName()).then(reply => { if (reply?.setting_up) showSetting(); });
    }
    render();
  }

  function showSetting() {
    openSettingsAt("general");
    setTimeout(() => $("#lock-notes-text")?.closest(".form-row")?.scrollIntoView({ block: "center" }), 350);
  }

  return { initLockNotes, renderLockNotes: render };
};
