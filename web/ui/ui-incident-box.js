/* SPDX-License-Identifier: AGPL-3.0-only */
/* The message box while the incident response guide is loaded. When it loads, dots spell its
   name where the message is typed and leave again (1.8 s, once). After that the box keeps the
   stronger edge, and an empty box asks what happened. The letters are those of the dot display
   in the Security overview (ui-dot-board.js). */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["incident-box"] = ({ columns, state }) => {
  const NAME = "incident-response", USUAL = "Ask, build or instruct", ASK = "Describe what happened";
  const LEAVE = 1180, END = 1760, IN = 420, OUT = 380, DOT = 160, ROWS = 7, EDGE = 8;   // milliseconds, dots, px
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let playing = null;                                    // { chat, stop } while the dots are on

  const find = selector => document.querySelector(selector);
  // Kept in state.guideAsk too: setComposerMode and setStreamingUI write the grey text as
  // well, and the next message ends it.
  function hint(ask) {
    state.guideAsk = ask;
    const input = find("#composer-input");
    if (!input) return;
    if (ask && input.placeholder === USUAL) input.placeholder = ASK;
    else if (!ask && input.placeholder === ASK) input.placeholder = USUAL;
  }
  function rest(ask) {
    find(".composer")?.classList.add("guide-on");
    hint(ask);
  }

  function play(ask) {
    const box = find(".composer"), wrap = box?.querySelector(".composer-input-wrap"), input = find("#composer-input");
    const width = wrap?.clientWidth || 0, height = Math.min(wrap?.clientHeight || 0, 48), word = columns("incident response");
    const step = Math.min(4, Math.floor((width - 2 * EDGE) / word.length * 2) / 2);
    if (step < 2 || height < ROWS * step) return rest(ask);
    const canvas = document.createElement("canvas"), sharp = Math.min(3, window.devicePixelRatio || 1), pen = canvas.getContext("2d");
    canvas.className = "guide-dots";
    canvas.setAttribute("aria-hidden", "true");
    canvas.width = width * sharp; canvas.height = height * sharp;
    canvas.style.height = `${height}px`;
    pen.scale(sharp, sharp);
    pen.fillStyle = getComputedStyle(input).color;
    box.classList.remove("guide-on");
    box.classList.add("guide-coming");
    wrap.append(canvas);
    const cols = Math.floor((width - 2 * EDGE) / step), top = Math.round((height - ROWS * step) / 2), size = step * .72;
    const begun = performance.now();
    let frame = 0, timer = 0;
    const stop = () => {
      cancelAnimationFrame(frame); clearTimeout(timer);
      input.removeEventListener("input", stop);
      canvas.remove();
      box.classList.remove("guide-coming");
      playing = null;
      rest(ask);
    };
    const near = (x, at, wide) => Math.max(0, 1 - Math.abs(x - at) * wide);
    function draw(now) {
      const t = now - begun;
      pen.clearRect(0, 0, width, height);
      for (let c = 0; c < cols; c++) {
        const come = (t - c / cols * IN) / DOT, go = (t - LEAVE - c / cols * OUT) / DOT;
        if (come < 0 || go > 1) continue;
        const front = Math.max(near(come, .8, 1), go > 0 ? near(go, .4, 1.6) : 0) * .55;
        const letter = Math.min(1, come) * (go > 0 ? 1 - go : 1);
        for (let r = 0; r < ROWS; r++) {
          const light = Math.max((word[c] >> r) & 1 ? letter : 0, front);
          if (light < .02) continue;
          pen.globalAlpha = Math.min(1, light);
          pen.fillRect(EDGE + c * step, top + r * step, size, size);
        }
      }
      if (t > LEAVE) rest(ask);
      frame = requestAnimationFrame(draw);
    }
    playing = { chat: state.chatId, stop };
    input.addEventListener("input", stop);               // typing comes first
    timer = setTimeout(stop, END);
    frame = requestAnimationFrame(draw);
  }

  // Called with every redraw of the skill label. justLoaded: the guide was loaded a moment ago.
  return function incidentBox(justLoaded) {
    const loaded = state.activeSkill?.name === NAME && !!state.chatId;
    if (playing && loaded && !justLoaded && playing.chat === state.chatId) return;
    playing?.stop();
    if (!loaded) {
      find(".composer")?.classList.remove("guide-on");
      hint(false);
      return;
    }
    const said = state.chats?.chats?.[state.chatId]?.messages?.some(m => m.role === "user");
    const ask = !state.streaming && (justLoaded || !said);
    if (!ask) hint(false);
    if (justLoaded && !reduced.matches && !document.hidden) play(ask); else rest(ask);
  };
};
