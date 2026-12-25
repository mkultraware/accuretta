/* SPDX-License-Identifier: AGPL-3.0-only */
(() => {
  "use strict";
  const valid = value => typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value);
  const ink = color => {
    const rgb = color.slice(1).match(/../g).map(x => parseInt(x, 16) / 255)
      .map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
    return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722 > 0.179 ? "#202024" : "#faf9f6";
  };
  const mix = (a, b, weight) => "#" + [1, 3, 5].map(i =>
    Math.round(parseInt(a.slice(i, i + 2), 16) * (1 - weight) + parseInt(b.slice(i, i + 2), 16) * weight)
      .toString(16).padStart(2, "0")).join("");
  const lum = color => color.slice(1).match(/../g).map(x => parseInt(x, 16) / 255)
    .map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4)
    .reduce((sum, x, i) => sum + x * [0.2126, 0.7152, 0.0722][i], 0);
  const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };
  // Move a color toward the text color until it can be read on this ground.
  const until = (color, ground, need, start = 0) => {
    for (let w = start; w < 1; w += 0.04) {
      const next = mix(color, ink(ground), w);
      if (contrast(next, ground) >= need) return next;
    }
    return ink(ground);
  };
  // Text, lines and marks for one ground. The rest of the app never picks its own.
  const onGround = (ground, accent) => {
    const fg = ink(ground);
    const dark = fg !== "#202024";
    const read = color => until(color, ground, 4.5);
    const mark = color => until(color, ground, 3);
    return {
      ink: fg, quiet: until(ground, ground, 4.6, 0.6), line: mix(ground, fg, 0.14), edge: until(ground, ground, 3.05, 0.3),
      hover: mix(ground, fg, 0.06), on: mix(ground, fg, 0.12), "accent-ink": read(accent),
      good: read(dark ? "#62cc92" : "#1c6b3f"), warn: read(dark ? "#e6b655" : "#7a5200"), bad: read(dark ? "#ff8f86" : "#b3261e"),
      "m-run": mark(accent), "m-ask": mark("#d99a2b"), "m-good": mark("#4fb57c"), "m-bad": mark("#e8695f"),
    };
  };
  function tokens(colors) {
    if (!colors || ![colors.background, colors.surface, colors.accent].every(valid)) return {};
    const { background: bg, surface, accent } = colors;
    const main = onGround(bg, accent), side = onGround(surface, accent), fg = main.ink;
    const named = (set, prefix) => Object.fromEntries(Object.entries(set).map(([key, value]) => [prefix + key, value]));
    return {
      "--ground": bg, "--side": surface, "--float": surface, ...named(main, "--"), ...named(side, "--surface-"),
      "--accent": accent, "--accent-hover": mix(accent, ink(accent), 0.12), "--on-accent": ink(accent),
      "--mine": main.on, "--mine-ink": fg,
      // the older names, for the parts that still read them
      "--bg": bg, "--bg-raised": surface, "--bg-sunken": mix(bg, fg, 0.04), "--bg-inset": surface,
      "--fg": fg, "--fg-muted": main.quiet, "--fg-subtle": main.quiet, "--fg-faint": main.quiet, "--fg-invert": bg,
      "--surface-fg": side.ink, "--surface-muted": side.quiet,
      "--border": main.line, "--border-strong": main.edge, "--border-subtle": main.line,
      "--accent-subtle": mix(bg, accent, 0.14), "--accent-fg": ink(accent),
    };
  }
  let applied = [];
  function apply(theme, palettes) {
    const root = document.documentElement;
    applied.forEach(key => root.style.removeProperty(key));
    const palette = tokens(palettes?.[theme]);
    applied = Object.keys(palette);
    applied.forEach(key => root.style.setProperty(key, palette[key]));
    root.toggleAttribute("data-custom-colors", applied.length > 0);
    if (applied.length) {
      root.dataset.customInk = ink(palettes[theme].background) === "#202024" ? "dark" : "light";
      root.style.colorScheme = root.dataset.customInk === "dark" ? "light" : "dark";
    } else {
      delete root.dataset.customInk;
      root.style.removeProperty("color-scheme");
    }
    try { localStorage.setItem("accuretta:palettes", JSON.stringify(palettes || {})); } catch {}
  }
  window.AccurettaAppearance = { tokens, apply, ink };
  try { apply(document.documentElement.dataset.theme, JSON.parse(localStorage.getItem("accuretta:palettes") || "{}")); } catch {}
})();
