/* SPDX-License-Identifier: AGPL-3.0-only */
/* The phone's four places: Sessions, Files, Security and Settings, on a bar at
   the bottom. A chat covers the bar; its back arrow returns to the list it came
   from. app.js calls this, passing in the names it uses. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["mobile-tabs"] = ({
  $, $$, app, closeSettings, openSecurityOverview, openSettings, sbSetView, state,
}) => {
  const LISTS = ["sessions", "files"];
  let lastList = "sessions";
  const isOpen = (id) => !!document.getElementById(id)?.classList.contains("open");
  const place = () => isOpen("settings-drawer") ? "settings"
    : isOpen("security-page") ? "security"
      : LISTS.includes(state.mobileTab) ? state.mobileTab : "chat";

  function syncPlace() {
    const now = place();
    if (document.body.dataset.place !== now) document.body.dataset.place = now;
    $$(".mobile-tab").forEach(tab => {
      const on = tab.dataset.mtab === now;
      tab.classList.toggle("active", on);
      if (on) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current");
    });
  }

  function applyMobileTab() {
    const list = LISTS.includes(state.mobileTab);
    if (list) {
      lastList = state.mobileTab;
      if ($("#sb-files-view")) sbSetView(lastList);
    }
    app.classList.toggle("m-tab-sessions", list);
    app.classList.toggle("m-tab-chat", !list);
    syncPlace();
  }

  function goTo(tab) {
    if (tab === "settings") { openSettings(); return; }
    if (tab === "security") { openSecurityOverview(); return; }
    window.Acc.closePages?.();
    closeSettings();
    state.mobileTab = tab;
    applyMobileTab();
  }

  $$(".mobile-tab").forEach(tab => tab.addEventListener("click", () => goTo(tab.dataset.mtab)));
  $("#m-back")?.addEventListener("click", () => goTo(lastList));
  // Settings and the Security overview open and close from many places.
  const watch = new MutationObserver(syncPlace);
  ["settings-drawer", "security-page"].forEach(id => {
    const el = document.getElementById(id);
    if (el) watch.observe(el, { attributes: true, attributeFilter: ["class"] });
  });
  syncPlace();
  return { applyMobileTab };
};
