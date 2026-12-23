/* SPDX-License-Identifier: AGPL-3.0-only */
/* The part of Accuretta a phone keeps running while the app is closed: it shows the
   notifications this PC sends (accuretta/server/phone_push.py) and opens the right chat
   when one is tapped. It has no fetch handler on purpose, so it never sits between the
   page and the PC and can't serve an old copy of the app. */
"use strict";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

self.addEventListener("push", event => {
  let m = {};
  try { m = event.data?.json() || {}; } catch (_) {}
  // Safari takes the permission back from an app that receives one and shows nothing.
  event.waitUntil(Promise.all([
    self.registration.showNotification(String(m.title || "Accuretta"), {
      body: String(m.body || ""),
      tag: String(m.tag || "accuretta"),
      renotify: true,
      icon: "/assets/icons/app-icon-192.png",
      data: { chat: String(m.chat || "") },
    }),
    m.badge ? self.navigator.setAppBadge?.(m.badge).catch(() => {}) : null,
  ]));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const chat = event.notification.data?.chat || "";
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const page = pages.find(p => p.visibilityState === "visible") || pages[0];
    if (!page) return self.clients.openWindow(chat ? "/?chat=" + encodeURIComponent(chat) : "/");
    page.postMessage({ type: "accuretta:open-chat", chat });
    return page.focus().catch(() => {});
  })());
});
