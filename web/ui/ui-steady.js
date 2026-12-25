/* SPDX-License-Identifier: AGPL-3.0-only */
/* A calm chat: whatever a running reply adds (the tool box, the plan, a file row, a
   question) opens from nothing and folds back to nothing, so what stands above and under
   it glides instead of jumping. Heights are animated, never a transform: letters stay
   sharp, and scrollToBottom keeps up with a moving box in the same frame. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["steady"] = ({ $, state }) => {
  // A row takes a quarter of a second, a whole plan a little longer: never a rush.
  const lasts = size => Math.round(Math.min(420, 220 + Math.abs(size) * .6));
  const EASE = "cubic-bezier(.4, 0, .1, 1)";
  const SIDES = ["marginTop", "marginBottom", "paddingTop", "paddingBottom", "borderTopWidth", "borderBottomWidth"];
  const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const inner = $("#chat-inner");
  const moving = new Map();   // element -> { anims, size, seen, end }
  let quietUntil = 0;         // a chat was just drawn: its parts are simply there
  let liveRow = null;

  const px = value => parseFloat(value) || 0;
  function boxOf(el) {
    const style = getComputedStyle(el), box = { height: style.height };
    for (const side of SIDES) box[side] = style[side];
    if (px(style.minHeight)) box.minHeight = style.minHeight;
    return box;
  }
  const outer = box => px(box.height) + px(box.marginTop) + px(box.marginBottom);
  function flat(box) {
    return Object.fromEntries(Object.keys(box).map(side => [side, "0px"]));
  }

  // A line between two messages takes away the space the second one keeps from the first
  // (".bubble-row + .bubble-row" in design.css): it starts and ends as that space.
  const SPACE = 16;
  const spaceOf = el => el.parentElement === inner && el.previousElementSibling?.matches(".bubble-row")
    && el.nextElementSibling?.matches(".bubble-row:not(.user)") ? SPACE : 0;

  // One movement. `size` is what it adds to the page, for grown() below.
  // What came into a box while it opened is taken up in a second, smaller movement.
  function run(el, parts, size, done) {
    stop(el);
    const over = el.style.overflow, ms = lasts(size);
    const entry = { size, seen: 0, anims: [], end: null };
    entry.anims = parts.map(([part, from, to]) =>
      part.animate([from, to], { duration: ms, easing: EASE, fill: "both" }));
    el.style.overflow = "clip";
    let ended = false;
    entry.end = (finished) => {
      if (ended) return;
      ended = true;
      if (finished) tally(el, entry, entry.size);
      clearTimeout(timer);
      moving.delete(el);
      el.style.overflow = over;
      const tall = finished && !done ? el.offsetHeight : 0;
      if (finished) done?.();
      entry.anims.forEach(anim => anim.cancel());
      if (tall && el.isConnected) {
        const now = boxOf(el);
        if (Math.abs(px(now.height) - tall) > 1.5) run(el, [[el, { height: `${tall}px` }, { height: now.height }]], px(now.height) - tall);
      }
    };
    moving.set(el, entry);
    entry.anims[0].onfinish = () => entry.end(true);
    // a window in the background draws no frames: the end must still come
    const timer = setTimeout(() => entry.end(true), ms + 400);
  }
  function stop(el) { moving.get(el)?.end(false); }

  const still = () => !!calm?.matches || document.hidden;

  /** `el` was just put in: it opens from nothing. */
  function open(el) {
    if (!el?.isConnected || still() || performance.now() < quietUntil) return;
    stop(el);
    if (!el.offsetHeight) return;
    const to = boxOf(el), space = spaceOf(el);
    run(el, [[el, { ...flat(to), marginTop: `${space}px`, opacity: 0 }, { ...to, opacity: 1 }]], outer(to) - space);
  }

  /** `el` folds to nothing, then `done` takes it out. */
  function close(el, done) {
    if (!el?.isConnected || still() || !el.offsetHeight) { stop(el); done?.(); return; }
    const from = boxOf(el), space = spaceOf(el);
    run(el, [[el, { ...from, opacity: 1 }, { ...flat(from), marginTop: `${space}px`, opacity: 0 }]], space - outer(from), done);
    moving.get(el).leaves = true;
  }

  /** `el` was just put in to take the place of `old`, which stands somewhere else: one opens
      while the other folds, in the same time, so what is under both hardly moves. */
  function swap(old, el) {
    if (!old.offsetHeight) { old.remove(); open(el); return; }
    if (still()) { old.remove(); return; }
    stop(old);
    const from = boxOf(old), to = boxOf(el);
    run(el, [[el, { ...flat(to), opacity: 0 }, { ...to, opacity: 1 }],
      [old, { ...from, opacity: 1 }, { ...flat(from), opacity: 0 }]], outer(to) - outer(from));
    const entry = moving.get(el), end = entry.end;
    entry.end = (finished) => { old.remove(); end(finished); };
  }

  /** `change` gives `el` other words: it goes from its old height to the new one. */
  function resize(el, change) {
    const from = el.isConnected && !still() ? boxOf(el).height : "";
    stop(el);
    change();
    if (!from || !el.isConnected) return;
    const to = boxOf(el).height;
    if (Math.abs(px(to) - px(from)) > 1) run(el, [[el, { height: from }, { height: to }]], px(to) - px(from));
  }

  // The plan comes in around the tool box that is already on screen: the box keeps its
  // place and the steps open over it.
  function openPlan(panel) {
    const stack = panel.querySelector(".plan-tool-slot > .tool-stack");
    const was = stack && moving.has(stack) ? boxOf(stack) : null;   // it may itself still be opening
    if (was) stop(stack);
    if (!stack?.offsetHeight) { open(panel); return; }
    if (still()) return;
    const body = panel.querySelector(".plan-body"), steps = panel.querySelector(".plan-steps");
    const slot = panel.querySelector(".plan-tool-slot"), fold = panel.querySelector(".plan-d-min");
    const box = getComputedStyle(panel), pad = getComputedStyle(body), gap = getComputedStyle(slot);
    const natural = boxOf(stack), start = was ? was.height : natural.height;
    const total = panel.offsetHeight + px(box.marginTop);
    const room = panel._noteRoom || 0;   // a note stood over the tools: the steps start from its height
    const none = "transparent", line = box.borderTopColor, rule = gap.borderTopColor, edge = px(box.borderTopWidth);
    // Sideways only the box moves, into the card: the steps stand where they stay.
    run(panel, [
      [panel, { marginTop: `${px(was ? was.marginTop : box.marginTop) - edge}px`, marginBottom: `${-edge}px`, borderColor: none },
        { marginTop: box.marginTop, marginBottom: box.marginBottom, borderColor: line }],
      [body, { paddingTop: "0px", paddingBottom: "0px" }, { paddingTop: pad.paddingTop, paddingBottom: pad.paddingBottom }],
      [steps, { height: `${room}px`, opacity: 0, overflow: "clip" }, { height: boxOf(steps).height, opacity: 1, overflow: "clip" }],
      [slot, { marginLeft: `${-px(pad.paddingLeft) - edge}px`, marginTop: "0px", paddingTop: "0px", borderTopWidth: "0px", borderTopColor: none },
        { marginLeft: gap.marginLeft, marginTop: gap.marginTop, paddingTop: gap.paddingTop, borderTopWidth: gap.borderTopWidth, borderTopColor: rule }],
      ...(was ? [[stack, { height: start, overflow: "clip" }, { height: natural.height, overflow: "clip" }]] : []),
      ...(fold ? [[fold, { opacity: 0 }, { opacity: 1 }]] : []),
    ], total - room - px(start) - px(was ? was.marginTop : box.marginTop));
  }

  /** The last step is done: the plan folds into its one line. Call it before the change;
      it gives back what to call after it. */
  function foldPlan(panel) {
    const col = panel?.parentElement, body = panel?.querySelector(":scope > .plan-body");
    if (!col || col !== liveRow?.querySelector(".bubble-col") || still() || performance.now() < quietUntil
      || !body?.offsetHeight) return () => {};
    stop(panel);
    const think = col.querySelector(":scope > .think-line"), bar = panel.querySelector(":scope > .plan-done-bar");
    const edge = getComputedStyle(panel), was = boxOf(body), thinkWas = think?.offsetHeight ? boxOf(think) : null;
    const rim = px(edge.borderTopWidth), room = px(edge.marginTop);
    const border = { borderWidth: `${rim}px`, borderStyle: "solid" };
    const before = panel.offsetHeight + (thinkWas ? outer(thinkWas) : 0);
    const line = edge.borderTopColor, sides = getComputedStyle(body), padding = { paddingLeft: sides.paddingLeft, paddingRight: sides.paddingRight };
    panel.classList.add("folding");   // steps and thinking stay laid out while they go
    return () => {
      const to = boxOf(bar);
      run(panel, [
        [panel, { ...border, borderColor: line, marginTop: `${room}px`, marginBottom: "0px" },
          { ...border, borderColor: "transparent", marginTop: `${room - rim}px`, marginBottom: `${-rim}px` }],
        [body, { ...was, ...padding, opacity: 1, overflow: "clip" }, { ...flat(was), ...padding, opacity: 0, overflow: "clip" }],
        [bar, { ...flat(to), marginLeft: `${-rim}px`, opacity: 0 }, { ...to, marginLeft: `${-rim}px`, opacity: 1 }],
        ...(thinkWas ? [[think, { ...thinkWas, opacity: 1, overflow: "clip" }, { ...flat(thinkWas), opacity: 0, overflow: "clip" }]] : []),
      ], outer(to) - before, () => panel.classList.remove("folding"));
      const entry = moving.get(panel), end = entry.end;
      entry.end = (finished) => { panel.classList.remove("folding"); end(finished); };
    };
  }

  /** How much the moving boxes added to the page since the last call, and how much of that
      came in over the running reply (a line between the messages). For what folds away also
      how much there is still to go, and which part of the rest of its way this call was. */
  function grown() {
    let rest = 0, part = 1;
    for (const [el, entry] of moving) {
      const at = entry.anims[0].effect?.getComputedTiming().progress ?? 1, was = entry.at || 0;
      tally(el, entry, at * entry.size);
      entry.at = at;
      if (entry.size < 0 && at < 1) {
        rest += entry.size * (1 - at);
        part = Math.min(part, (at - was) / (1 - was));
      }
    }
    const now = { ...sum, busy: moving.size > 0, rest, part };
    sum = { boxes: 0, above: 0 };
    return now;
  }
  let sum = { boxes: 0, above: 0 };
  function tally(el, entry, at) {
    const more = at - entry.seen, row = state.liveTurn?.row || liveRow;
    entry.seen = at;
    sum.boxes += more;
    if (el.parentElement === inner && row && el.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING) sum.above += more;
  }

  /** The chat was drawn anew: nothing in it is news. */
  function hush() {
    quietUntil = performance.now() + 300;
    [...moving.values()].forEach(entry => entry.end(!!entry.leaves));   // what was on its way out is out
  }

  // What stands in a reply from the start, or has its own way in.
  const SETTLED = ".tool-stack, .bubble, .bubble-meta, .bubble-actions, .think-line, .work-note";
  const PARTS = ".bubble-col > *, .tool-stack > *, .tflow-item";
  function added(node) {
    if (node.nodeType !== 1 || !node.matches(PARTS) || node.matches(SETTLED)) return;
    if (node._steadyIn === liveRow || !liveRow.contains(node)) return;
    node._steadyIn = liveRow;   // moved within its reply, it is not new
    if (node.id === "plan-panel") { openPlan(node); return; }
    let box = node;   // the first card shows its empty holder as well
    while (box.parentElement?.matches(".tool-stack, .plan-tool-slot") && box.parentElement.childElementCount === 1) box = box.parentElement;
    open(box);
  }

  if (inner && "MutationObserver" in window) {
    new MutationObserver(records => {
      if (state.liveTurn?.row) liveRow = state.liveTurn.row;
      if (!liveRow?.isConnected || performance.now() < quietUntil) return;
      for (const record of records) {
        if (record.addedNodes.length && !record.target.closest?.(".bubble.agent, .work-note")) record.addedNodes.forEach(added);
      }
    }).observe(inner, { childList: true, subtree: true });
  }

  window.Acc.steady = { open, close, swap, resize, stop, foldPlan, grown, hush };
  return {};
};
