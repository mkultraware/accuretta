/* SPDX-License-Identifier: AGPL-3.0-only */
/* The dot display: a wide board of small squares that spells a word on the left and a
   number on the right, with things flying in between. open() makes it taller, with room for
   the pictures in ui-dot-scenes.js: the dots of one swarm into the next, and finish() sends
   them up into the result. Only moves when something happens, plus a quiet sweep now and
   then. The page says the same in words, so the canvas is hidden from screen readers. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["dot-board"] = ({ scenes }) => {
  // 5 x 7 letters, one byte per column, top dot = lowest bit
  const FONT = {
    0: "3E5149453E", 1: "00427F4000", 2: "4261514946", 3: "2141454B31", 4: "1814127F10", 5: "2745454539", 6: "3C4A494930",
    7: "0171090503", 8: "3649494936", 9: "064949291E", A: "7E1111117E", B: "7F49494936", C: "3E41414122", D: "7F4141221C",
    E: "7F49494941", F: "7F09090901", G: "3E4149497A", H: "7F0808087F", I: "00417F4100", J: "2040413F01", K: "7F08142241",
    L: "7F40404040", M: "7F020C027F", N: "7F0408107F", O: "3E4141413E", P: "7F09090906", Q: "3E4151215E", R: "7F09192946",
    S: "4649494931", T: "01017F0101", U: "3F4040403F", V: "1F2040201F", W: "3F4038403F", X: "6314081463", Y: "0708700807",
    Z: "6151494543", "-": "0808080808", "/": "2010080402",
  };
  const ROWS = 11, TOP = 2, STEP = 9;          // letters sit on rows 2 to 8; a change runs 9 ms per column
  const FIELD = 33, SWARM = 520;               // rows for the pictures, and how long one takes to become the next
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");

  function columns(text) {
    const out = [];
    for (const ch of String(text).toUpperCase()) {
      if (ch === " ") { out.push(0, 0, 0); continue; }
      const cols = (FONT[ch] || "").match(/../g)?.map(h => parseInt(h, 16)) || [];
      while (cols.length && !cols[0]) cols.shift();
      while (cols.length && !cols[cols.length - 1]) cols.pop();
      if (cols.length) out.push(...cols, 0);
    }
    out.pop();
    return out;
  }
  const noise = (a, b = 0) => { const v = Math.sin(a * 127.1 + b * 311.7) * 43758.5453; return v - Math.floor(v); };

  function createDotBoard(canvas) {
    const ctx = canvas.getContext("2d");
    let width = 0, dpr = 0, pitch = 4, cols = 0, palette = null, frame = 0, until = 0, sweepTimer = 0;
    let word = { text: "", now: [], was: [], at: -1e9, tone: "fg", wasTone: "fg" };
    let number = { text: "", now: [], was: [], at: -1e9, tone: "fg" };
    let flying = [], waiting = false, wave = null, sweep = -1e9;
    const frameBox = canvas.parentNode;        // its height is what shows of the canvas
    let isOpen = false, rows = ROWS, scene = null, swarm = null, light = new Float32Array(0);

    // the theme's own colours, read off the canvas's custom properties
    function readPalette() {
      const probe = document.createElement("i"), pen = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
      canvas.parentNode.append(probe);
      const read = name => {
        probe.style.color = `var(${name})`;
        pen.clearRect(0, 0, 1, 1); pen.fillStyle = getComputedStyle(probe).color; pen.fillRect(0, 0, 1, 1);
        return [...pen.getImageData(0, 0, 1, 1).data].slice(0, 3).join(",");
      };
      palette = { fg: read("--dot-fg"), red: read("--dot-red"), amber: read("--dot-amber") };
      probe.remove();
    }
    const run = ms => {
      until = Math.max(until, performance.now() + ms);
      if (!frame) frame = requestAnimationFrame(tick);
    };
    function tick(now) {
      draw(now);
      frame = waiting || scene || now < until ? requestAnimationFrame(tick) : 0;
      if (!frame) draw(now + 1e6);              // land exactly on the resting picture
    }
    function measure() {
      const w = canvas.clientWidth, d = Math.min(3, window.devicePixelRatio || 1);
      if (!w || (w === width && d === dpr)) return !!w;
      width = w; dpr = d; pitch = w >= 600 ? 6 : 4;
      if (w / pitch < word.now.length + number.now.length + 6) pitch = 3;
      const high = (ROWS + FIELD) * pitch;
      canvas.style.height = `${high}px`;
      canvas.width = w * dpr; canvas.height = high * dpr;
      cols = Math.floor((w + 1) / pitch);
      light = new Float32Array(cols * (ROWS + FIELD));
      fit();
      return true;
    }
    const fit = () => { frameBox.style.height = `${(isOpen ? ROWS + FIELD : ROWS) * pitch}px`; };

    // where a picture's dots are, as [column, row] on the whole board, left to right
    function cellsOf(name, t) {
      const seen = new Map();
      scenes[name]((c, r, v) => {
        if (v > 0.32 && c >= 0 && c < cols && r >= 0 && r < FIELD) seen.set(r * cols + c, [c, r + ROWS]);
      }, t, cols, FIELD);
      return [...seen.values()].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    }
    function wordCells(text) {
      const out = [];
      columns(text).forEach((bits, c) => { for (let r = 0; r < 7; r++) if ((bits >> r) & 1) out.push([c, r + TOP]); });
      return out;
    }
    // every dot of one picture sets off for a place in the next, a little apart from each other
    function setSwarm(from, to, ms, tone = "fg") {
      const n = Math.min(900, Math.max(from.length, to.length));
      if (!from.length) from = Array.from({ length: n }, (_, i) => [Math.floor(noise(i, 3) * cols), ROWS + Math.floor(noise(i, 4) * FIELD)]);
      swarm = { at: performance.now(), ms, tone, dots: Array.from({ length: n }, (_, i) => {
        const [ax, ay] = from[Math.floor(i * from.length / n)], [bx, by] = to[Math.floor(i * to.length / n)];
        return { ax, ay, bx, by, wait: noise(i, 1) * 0.34, bend: (noise(i, 2) - 0.5) * 16 };
      }) };
      run(ms + 100);
    }
    // what the pictures add to the board right now
    function paintField(now) {
      light.fill(0);
      const put = (c, r, v) => {
        if (c >= 0 && c < cols && r >= 0 && r < ROWS + FIELD && v > light[r * cols + c]) light[r * cols + c] = v;
      };
      const part = swarm ? (now - swarm.at) / swarm.ms : 1;
      if (swarm && part < 1) {
        for (const d of swarm.dots) {
          const k = Math.max(0, Math.min(1, (part - d.wait) / (1 - 0.34))), e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
          put(Math.round(d.ax + (d.bx - d.ax) * e), Math.round(d.ay + (d.by - d.ay) * e + d.bend * Math.sin(Math.PI * e)), k > 0 && k < 1 ? 0.8 : 1);
        }
      } else if (scene) {
        swarm = null;
        // the picture's faint parts come up once its dots have landed
        const t = Math.max(0, now - scene.at - SWARM), up = Math.min(1, t / 220);
        scenes[scene.name]((c, r, v) => { if (r >= 0 && r < FIELD) put(c, r + ROWS, v > 0.32 ? v : v * up); }, t, cols, FIELD);
      } else swarm = null;
    }
    const lit = (glyph, column, row) => row >= TOP && row < TOP + 7 && ((glyph[column] || 0) >> (row - TOP)) & 1;

    function draw(now) {
      if (!measure()) return;
      if (!palette) readPalette();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, (ROWS + FIELD) * pitch);
      const field = !!(scene || swarm);
      if (field) paintField(now);
      if (!isOpen && !field && now > until) rows = ROWS;
      const size = pitch > 4 ? pitch - 2 : pitch - 1;
      const numberWidth = Math.max(number.now.length, now - number.at < 500 ? number.was.length : 0);
      const wordWidth = Math.max(word.now.length, now - word.at < 900 ? word.was.length : 0);
      const x0 = wordWidth + 4, x1 = cols - (numberWidth ? numberWidth + 4 : 0), span = Math.max(1, x1 - x0);
      flying = flying.filter(p => now - p.at < 1500);
      if (wave && now - wave.at > (cols + 26) * STEP) wave = null;
      for (let c = 0; c < cols; c++) {
        for (let r = 0; r < rows; r++) {
          let v = 0, tone = "fg";
          if (r >= ROWS) {
            // rows below the word: only the pictures
          } else if (c < wordWidth) {
            const k = now - word.at - c * STEP, on = lit(k > 0 ? word.now : word.was, c, r);
            v = on ? 1 : 0; tone = k > 0 ? word.tone : word.wasTone;
            if (k > 0 && k < 160 && r >= TOP - 1 && r < TOP + 8) v = Math.max(v, noise(c, r + 1) > 0.45 ? 1 - k / 160 : 0);
          } else if (numberWidth && c >= cols - numberWidth) {
            const k = now - number.at - (c - cols + numberWidth) * 14, glyph = k > 0 ? number.now : number.was;
            v = lit(glyph, c - (cols - glyph.length), r) ? 1 : 0; tone = number.tone;
          } else if (c >= x0 && c < x1) {
            for (const p of flying) {
              const a = (now - p.at) / p.ms; if (a < 0) continue;
              const eased = 1 - Math.pow(1 - Math.min(1, a), 2.2);
              const head = p.dir > 0 ? x0 + eased * (span + p.len) : x1 - eased * (span + p.len), d = (head - c) * p.dir;
              if (p.row === r && d >= 0 && d < p.len && 1 - d / p.len > v) { v = 1 - d / p.len; tone = p.tone; }
            }
            if (waiting && c >= x1 - 3 && r >= TOP && r < TOP + 7) {
              v = Math.max(v, 0.7 * (0.5 + 0.5 * Math.sin(now / 170 - r * 0.9 - (x1 - c))));
            }
          }
          if (field && light[r * cols + c] > v) { v = light[r * cols + c]; tone = swarm ? swarm.tone : "fg"; }
          if (wave) {
            const d = (now - wave.at) / STEP - c - Math.abs(r - 5) * 0.8;
            if (d >= 0 && d < 20 && v < 1) { const u = 0.85 * Math.pow(1 - d / 20, 1.6); if (u > v) { v = u; tone = wave.tone; } }
          }
          const s = (now - sweep) / 11 - c - r * 0.9;
          if (s >= 0 && s < 16) v = Math.max(v, 0.2 * Math.sin((s / 16) * Math.PI));
          ctx.fillStyle = `rgba(${palette[v > 0.02 ? tone : "fg"]},${(v > 0.02 ? 0.1 + 0.9 * v : 0.07).toFixed(3)})`;
          ctx.fillRect(c * pitch, r * pitch, size, size);
        }
      }
    }

    const board = {
      say(text, tone = "fg") {
        if (word.text === text && word.tone === tone) return;
        word = { text, now: columns(text), was: word.now, at: performance.now(), tone, wasTone: word.tone };
        width = 0;                              // a longer word may need smaller dots
        run(columns(text).length * STEP + 1000);
      },
      count(value, tone = "fg") {
        const text = value ? String(value) : "";
        if (number.text === text && number.tone === tone) return;
        number = { text, now: columns(text), was: number.now, at: performance.now(), tone };
        run(700);
      },
      // room for the pictures
      open() {
        if (reduced.matches || !measure()) return;
        isOpen = true; rows = ROWS + FIELD; scene = swarm = null;
        fit(); run(700);
      },
      // the dots leave the picture they are in and become this one
      show(name) {
        if (!isOpen) return;
        if (!scenes[name]) name = "LOG";
        if (scene?.name === name) return;
        const now = performance.now(), from = scene ? cellsOf(scene.name, Math.max(0, now - scene.at - SWARM)) : [];
        scene = { name, at: now };
        setSwarm(from, cellsOf(name, 0), SWARM);
        run(700);
      },
      // they fly up, spell the result, and the display closes
      finish(text, tone = "fg") {
        waiting = false; flying = [];
        if (!isOpen) { board.count(0); board.wave(tone); board.say(text, tone); return; }
        const from = scene ? cellsOf(scene.name, Math.max(0, performance.now() - scene.at - SWARM)) : [];
        board.count(0); board.say("");
        scene = null;
        setSwarm(from, wordCells(text), 900, tone);
        setTimeout(() => {
          if (scene) return;                    // another scan began
          word = { text, now: columns(text), was: columns(text), at: -1e9, tone, wasTone: tone };
          isOpen = false; fit(); board.wave(tone);
        }, 880);
      },
      // a question goes out: one streak to the right, then the edge waits
      ask() {
        waiting = !reduced.matches;
        if (waiting) { flying.push({ dir: 1, at: performance.now(), row: 5, len: 18, ms: 560, tone: "fg" }); run(600); }
      },
      // the answer comes back, one streak for every thing it brought (14 at most)
      answer(count, tone = "fg") {
        waiting = false;
        if (reduced.matches) return board.settle();
        const n = Math.max(1, Math.min(14, count || 0)), now = performance.now();
        for (let i = 0; i < n; i++) {
          flying.push({ dir: -1, at: now + i * 40, row: n === 1 ? 5 : TOP + Math.floor(noise(i, n) * 7), len: n === 1 ? 16 : 9, ms: 560, tone });
        }
        run(700 + n * 40);
      },
      wave(tone = "fg") {
        waiting = false;
        if (reduced.matches) return board.settle();
        wave = { at: performance.now(), tone };
        run((cols + 26) * STEP + 100);
      },
      // everything where it ends up, at once
      settle() {
        waiting = false; flying = []; wave = null; until = 0;
        isOpen = false; scene = swarm = null; rows = ROWS; fit();
        word.at = number.at = sweep = -1e9;
        draw(performance.now());
      },
      // while the page is open: a faint light passes now and then
      start() {
        board.stop();
        width = 0; draw(performance.now());
        if (reduced.matches) return;
        sweepTimer = setInterval(() => {
          if (document.hidden || waiting || frame || isOpen) return;
          sweep = performance.now(); run((cols + 30) * 11);
        }, 7000);
      },
      stop() { clearInterval(sweepTimer); sweepTimer = 0; board.settle(); },
      repaint() { palette = null; width = 0; draw(performance.now()); },
    };
    new MutationObserver(board.repaint).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    new MutationObserver(board.repaint).observe(document.body, { attributes: true, attributeFilter: ["data-theme"] });
    new ResizeObserver(() => { if (canvas.clientWidth !== width) draw(performance.now()); }).observe(canvas);
    return board;
  }
  return { createDotBoard, columns };
};
