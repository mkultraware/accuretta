/* SPDX-License-Identifier: AGPL-3.0-only */
/* Your message is as wide as its longest line. Once words wrap, a browser keeps the box
   at its full width, and what the lines leave over stands empty on the right: 23 px on a
   phone and 59 on a desktop, with 16 on the left (2026-12-28). CSS has no word for
   "as wide as the text", so it is measured. Only the width changes, never the height:
   nothing in the chat moves. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["bubble-fit"] = () => {
  const inner = document.querySelector("#chat-inner");
  if (!inner || !("ResizeObserver" in window)) return {};
  const px = value => parseFloat(value) || 0;
  const range = document.createRange();

  // How far right the words reach. NaN: something in it needs the whole width (code, a table).
  function reach(node) {
    let right = -Infinity;
    for (const child of node.childNodes) {
      if (child.nodeType === 3) {
        range.selectNodeContents(child);
        for (const box of range.getClientRects()) if (box.width) right = Math.max(right, box.right);
      } else if (child.nodeType === 1) {
        const style = getComputedStyle(child), kind = style.display;
        if (kind === "none") continue;
        if (kind.startsWith("inline")) {
          for (const box of child.getClientRects()) if (box.width) right = Math.max(right, box.right + px(style.marginRight));
        } else if ((/^(block|list-item)$/.test(kind) || child.matches("ul, ol")) && style.overflowX === "visible") {
          right = Math.max(right, reach(child));
        } else return NaN;
      }
    }
    return right;
  }

  // Empty space between the longest line and where the text may end.
  function spare(bubble) {
    const style = getComputedStyle(bubble);
    return bubble.getBoundingClientRect().right - px(style.paddingRight) - px(style.borderRightWidth) - reach(bubble);
  }

  // All are read together and written together: one layout for a whole chat.
  function fit(bubbles) {
    const drawn = [...bubbles].filter(bubble => bubble.isConnected && bubble.offsetWidth);
    for (const bubble of drawn) bubble.style.width = "";
    const plans = drawn.map(bubble => {
      const box = bubble.getBoundingClientRect(), left = spare(bubble);
      return { bubble, left, height: box.height, width: Math.ceil(box.width - left) };
    }).filter(({ left, width }) => left >= 3 && width > 0);
    for (const { bubble, width } of plans) bubble.style.width = `${width}px`;
    // A line that breaks somewhere else now is worse than some space beside it.
    const worse = plans.filter(({ bubble, left, height }) =>
      Math.abs(bubble.getBoundingClientRect().height - height) > 1 || spare(bubble) > left);
    for (const { bubble } of worse) bubble.style.width = "";
    // Measured in a stand-in typeface: again once the real one is here. Safari has no loadingdone for it.
    if (drawn.length && !waiting && document.fonts?.status === "loading") {
      waiting = true;
      document.fonts.ready.then(() => { waiting = false; all(); });
    }
  }
  let waiting = false;
  const all = () => fit(inner.querySelectorAll(".bubble.user"));

  // A new message, or one whose text was changed after it was drawn (a file name made into a link).
  const texts = new MutationObserver(records =>
    fit(new Set(records.map(record => (record.target.closest ? record.target : record.target.parentElement)?.closest(".bubble.user")).filter(Boolean))));
  const watch = rows => {
    const bubbles = rows.flatMap(row => row.matches?.(".bubble-row.user") ? [...row.querySelectorAll(".bubble.user")] : []);
    if (!bubbles.length) return;
    fit(bubbles);
    for (const bubble of bubbles) texts.observe(bubble, { childList: true, subtree: true, characterData: true });
  };
  new MutationObserver(records => watch(records.flatMap(record => [...record.addedNodes]))).observe(inner, { childList: true });
  watch([...inner.children]);

  // The chat got wider or narrower, or shows again after another view.
  let width = inner.clientWidth;
  new ResizeObserver(() => { if (inner.clientWidth !== width) { width = inner.clientWidth; all(); } }).observe(inner);
  // Another typeface, a typeface that has just loaded, or a picture that didn't.
  new MutationObserver(all).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  document.fonts?.addEventListener?.("loadingdone", all);
  inner.addEventListener("error", event => { const bubble = event.target.closest?.(".bubble.user"); if (bubble) fit([bubble]); }, true);
  // A browser that doesn't measure rows it hasn't drawn yet gets them when it draws them.
  inner.addEventListener("contentvisibilityautostatechange", event => {
    if (!event.skipped && event.target.matches?.(".bubble-row.user")) fit(event.target.querySelectorAll(".bubble.user"));
  }, true);
  return {};
};
