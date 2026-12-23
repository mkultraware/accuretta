/* SPDX-License-Identifier: AGPL-3.0-only */
/* The moving pictures the dot display shows while a scan runs, one per thing that is
   checked. A scene plots dots on a grid of w columns and h rows: put(column, row, light).
   It is a loop, since a source can take a while; ui-dot-board.js turns one into the next. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["dot-scenes"] = () => {
  const noise = (a, b = 0) => { const v = Math.sin(a * 127.1 + b * 311.7) * 43758.5453; return v - Math.floor(v); };
  const clamp = v => Math.max(0, Math.min(1, v));
  const middle = (w, h) => [Math.round((w - 1) / 2), Math.round((h - 1) / 2)];

  function ring(put, cx, cy, radius, light, thick = 0.55) {
    const n = Math.ceil(radius + 1);
    for (let y = -n; y <= n; y++) for (let x = -n; x <= n; x++) {
      if (Math.abs(Math.hypot(x, y) - radius) < thick) put(cx + x, cy + y, light);
    }
  }
  function stroke(put, points, light, part = 1) {
    const total = points.slice(1).reduce((sum, p, i) => sum + Math.max(Math.abs(p[0] - points[i][0]), Math.abs(p[1] - points[i][1])), 0);
    let left = Math.round(total * part) + 1;
    for (let i = 1; i < points.length && left > 0; i++) {
      const [ax, ay] = points[i - 1], [bx, by] = points[i], n = Math.max(Math.abs(bx - ax), Math.abs(by - ay));
      for (let k = i > 1 ? 1 : 0; k <= n && left-- > 0; k++) put(Math.round(ax + (bx - ax) * k / n), Math.round(ay + (by - ay) * k / n), light);
    }
  }
  // made-up words, two dots high, from column x up to `end`
  function words(put, seed, x, row, end, light) {
    for (let i = 0; x < end; i++) {
      const n = 3 + Math.floor(noise(seed, i) * 9);
      for (let c = x; c < Math.min(end, x + n); c++) { put(c, row, light); put(c, row + 1, light); }
      x += n + 2;
    }
  }

  return {
    // virus protection and firewall: a shield, checked from top to bottom, waves rolling off it
    PROTECTION(put, t, w, h) {
      const [cx, cy] = middle(w, h), scan = (t / 24) % 40 - 16;
      const half = y => (y <= 1 ? 11 : 11 * Math.sqrt(Math.max(0, 1 - ((y - 1) / 13) ** 2)));
      const inside = (x, y) => y >= -12 + Math.abs(x) * 0.2 && y <= 13 && Math.abs(x) <= half(y);
      for (let y = -13; y <= 14; y++) for (let x = -12; x <= 12; x++) {
        if (!inside(x, y)) continue;
        const edge = !inside(x - 1, y) || !inside(x + 1, y) || !inside(x, y - 1) || !inside(x, y + 1);
        const d = scan - y;
        put(cx + x, cy + y, edge ? 1 : d >= 0 && d < 7 ? 0.5 * (1 - d / 7) : 0);
      }
      stroke(put, [[cx - 5, cy], [cx - 2, cy + 3], [cx + 5, cy - 4]], 1);
      stroke(put, [[cx - 5, cy + 1], [cx - 2, cy + 4], [cx + 5, cy - 3]], 1);
      for (let k = 0; k < 3; k++) {
        const reach = w / 2 - 14, gone = ((t / 22 + k * reach / 3) % reach);
        for (const side of [-1, 1]) for (let y = -8; y <= 8; y++) {
          put(Math.round(cx + side * (15 + gone + Math.sqrt(196 - y * y) - 14)), cy + y, 0.75 * (1 - gone / reach));
        }
      }
    },
    // programs that accept connections: racks with their lamps going
    SERVERS(put, t, w, h) {
      const unit = 17, gap = 5, n = Math.floor((w + gap) / (unit + gap)), x0 = Math.round((w - n * (unit + gap) + gap) / 2), y0 = Math.round((h - 29) / 2);
      for (let k = 0; k < n; k++) for (let u = 0; u < 4; u++) {
        const x = x0 + k * (unit + gap), y = y0 + u * 7 + 1, id = k * 7 + u;
        for (let c = 0; c < unit; c++) { put(x + c, y, 0.42); put(x + c, y + 5, 0.42); }
        for (let r = 1; r < 5; r++) { put(x, y + r, 0.42); put(x + unit - 1, y + r, 0.42); }
        for (let d = 0; d < 2; d++) if (noise(id * 3 + d, Math.floor(t / 190 + d * 0.5)) > 0.35) { put(x + 2 + d * 3, y + 2, 1); put(x + 2 + d * 3, y + 3, 1); put(x + 3 + d * 3, y + 2, 1); put(x + 3 + d * 3, y + 3, 1); }
        const load = 1 + Math.floor(noise(id, Math.floor(t / 260 + id * 0.3)) * 6);
        for (let c = 0; c < load; c++) { put(x + 9 + c, y + 2, 0.85); put(x + 9 + c, y + 3, 0.85); }
      }
    },
    // network connections: a turning globe, traffic coming and going
    NETWORK(put, t, w, h) {
      const [cx, cy] = middle(w, h), R = 14, turn = t / 900;
      ring(put, cx, cy, R, 1);
      for (let y = -R + 1; y < R; y++) {
        const wide = Math.sqrt(R * R - y * y);
        if (y === 0 || Math.abs(y) === 7) for (let x = -Math.floor(wide); x <= wide; x++) put(cx + x, cy + y, 0.5);
        for (let k = 0; k < 8; k++) {
          const lon = turn + k * Math.PI / 4, front = Math.cos(lon);
          if (front > 0) put(cx + Math.round(wide * Math.sin(lon)), cy + y, 0.4 + 0.6 * front);
        }
      }
      const reach = w / 2 - R - 2;
      for (let k = 0; k < 12; k++) {
        const out = k % 2, side = k % 4 < 2 ? -1 : 1, row = cy - 11 + Math.round(noise(k, 2) * 22);
        const at = (t / 15 + noise(k) * (reach + 12)) % (reach + 12);
        for (let d = 0; d < 9; d++) {
          const x = out ? at - d : reach - at + d;
          if (x >= 0 && x <= reach) put(Math.round(cx + side * (R + 3 + x)), row, 0.95 * (1 - d / 9));
        }
      }
    },
    // Windows events: the day as a moving bar chart
    EVENTS(put, t, w, h) {
      const moved = Math.floor(t / 38);
      for (let c = 0; c < w; c++) {
        const k = Math.floor((c + moved) / 3);
        if ((c + moved) % 3 === 2) continue;
        const tall = 2 + Math.round((h - 6) * noise(k, 5) ** 2.4 * (0.75 + 0.25 * Math.sin(k / 5)));
        for (let r = 0; r < tall; r++) put(c, h - 2 - r, r >= tall - 2 ? 1 : 0.38);
      }
    },
    // crashes: a pulse, its light running along
    CRASHES(put, t, w, h) {
      const beat = 40, shape = { 13: -2, 14: -3, 15: -2, 18: 3, 19: -6, 20: -13, 21: -4, 22: 8, 23: 11, 24: 4, 28: -3, 29: -4, 30: -4, 31: -2 };
      const cy = Math.round(h / 2), head = (t / 11 + w * 0.7) % (w + 24), off = Math.round((w % beat) / 2);
      let last = 0;
      for (let c = 0; c < w; c++) {
        const y = shape[(c - off + beat) % beat] || 0, behind = head - c, light = behind >= 0 ? Math.max(0.36, 1 - behind / (w * 0.75)) : 0.36;
        for (let r = Math.min(y, last); r <= Math.max(y, last); r++) put(c, cy + r, light);
        put(c, cy + y + 1, Math.max(0.34, light * 0.8));
        last = y;
      }
      for (let y = -2; y <= 2; y++) for (let x = -2; x <= 2; x++) if (Math.hypot(x, y) < 2.4 && head < w) put(Math.round(head) + x, cy + (shape[(Math.round(head) - off + beat) % beat] || 0) + y, 1);
    },
    // sign-ins: a padlock that closes, over and over
    "SIGN-INS"(put, t, w, h) {
      const [cx, cy] = middle(w, h), at = t % 2600, open = at < 140 ? 4 : at < 240 ? 4 * (1 - (at - 140) / 100) : at > 2300 ? 4 * ((at - 2300) / 300) : 0, lift = Math.round(open);
      for (let y = 0; y < 15; y++) for (let x = -10; x <= 10; x++) {
        const hole = Math.hypot(x, y - 5) < 2.4 || (Math.abs(x) < 1 && y > 5 && y < 11);
        if (!hole && !(Math.abs(x) === 10 && (y === 0 || y === 14))) put(cx + x, cy + y - 1, 0.9);
      }
      for (let y = -8; y <= 0; y++) for (let x = -7; x <= 7; x++) {
        const d = Math.hypot(x, y);
        if (d > 5 && d < 7.6) put(cx + x, cy + y - 5 - lift, 1);
      }
      for (let y = 0; y <= 3 + lift; y++) for (const x of [-7, -6, 6, 7]) if (x < 0 || y <= 3) put(cx + x, cy + y - 5 - lift, 1);
      for (let k = 0; k < 3; k++) { const since = at - 240 - k * 170; if (since > 0 && since < 900) ring(put, cx, cy + 2, 15 + since / 14, 0.7 * (1 - since / 900)); }
    },
    // what starts with Windows: a power button with light going round
    STARTUP(put, t, w, h) {
      const [cx, cy] = middle(w, h), hand = t / 230;
      for (let y = -14; y <= 14; y++) for (let x = -14; x <= 14; x++) {
        const d = Math.hypot(x, y), angle = Math.atan2(x, -y);
        if (d < 11 || d > 13.6 || Math.abs(angle) < 0.5) continue;
        const behind = (((hand - angle) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
        put(cx + x, cy + y, 0.45 + 0.55 * clamp(1 - behind / 3.4));
      }
      for (let y = -15; y <= -3; y++) for (let x = -1; x <= 1; x++) put(cx + x, cy + y, 1);
      for (let k = 0; k < 2; k++) { const gone = (t / 1500 + k / 2) % 1; ring(put, cx, cy, 16 + gone * (w / 2 - 16), 0.5 * (1 - gone)); }
    },
    // running programs: windows, looked at one after the other
    PROGRAMS(put, t, w, h) {
      const ww = 17, wh = 13, gap = 4, n = Math.floor((w + gap) / (ww + gap)), x0 = Math.round((w - n * (ww + gap) + gap) / 2), y0 = Math.round((h - 2 * wh - 3) / 2);
      const looked = Math.floor(t / 150) % (n * 2);
      for (let k = 0; k < n * 2; k++) {
        const x = x0 + (k % n) * (ww + gap), y = y0 + Math.floor(k / n) * (wh + 3), behind = (looked - k + n * 2) % (n * 2), hot = clamp(1 - behind / 4);
        for (let c = 0; c < ww; c++) {
          for (let r = 0; r < 3; r++) if (!(r === 1 && (c === ww - 3 || c === ww - 5))) put(x + c, y + r, 0.5 + 0.5 * hot);
          put(x + c, y + wh - 1, 0.4 + 0.6 * hot);
        }
        for (let r = 3; r < wh; r++) { put(x, y + r, 0.4 + 0.6 * hot); put(x + ww - 1, y + r, 0.4 + 0.6 * hot); }
        for (let r = 0; r < 3; r++) for (let c = 0; c < 4 + Math.floor(noise(k, r) * 9); c++) put(x + 2 + c, y + 5 + r * 2, 0.22 + 0.5 * hot);
      }
    },
    // what models ran: commands being typed
    COMMANDS(put, t, w, h) {
      const lines = 5, high = 6, left = 3, typed = t / 7.5 + w * 2.4, one = Math.round(w * 0.62) + 14, now = Math.floor(typed / one);
      for (let k = Math.max(0, now - lines + 1); k <= now; k++) {
        const row = Math.round((h - lines * high) / 2) + (k - Math.max(0, now - lines + 1)) * high + 1, light = k === now ? 1 : 0.5;
        stroke(put, [[left, row - 1], [left + 2, row + 1], [left, row + 3]], light);
        const long = Math.round(one * (0.45 + 0.5 * noise(k, 9))), end = left + 6 + (k === now ? Math.min(long, Math.floor(typed - now * one)) : long);
        words(put, k + 3, left + 6, row, end, light);
        if (k === now && Math.floor(t / 260) % 2 === 0) for (let r = -1; r < 4; r++) for (let c = 0; c < 3; c++) put(end + 2 + c, row + r, 1);
      }
    },
    // Accuretta's own log: lines read by a passing light
    LOG(put, t, w, h) {
      const pass = (t / 26) % (h + 14), left = Math.round(w * 0.06);
      for (let k = 0; k * 4 + 2 < h - 1; k++) {
        const row = k * 4 + 2, behind = pass - row, light = behind >= 0 ? Math.max(0.35, 1 - behind / 18) : 0.35;
        words(put, k + 40, left + (k % 4 === 0 ? 0 : 6), row, Math.round(w * (0.55 + 0.38 * noise(k, 7))), light);
      }
      if (pass < h) for (let c = 0; c < w; c++) put(c, Math.floor(pass), 0.75);
    },
  };
};
