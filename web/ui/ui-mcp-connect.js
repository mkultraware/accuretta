/* SPDX-License-Identifier: AGPL-3.0-only */
/* MCP connection card: what the chat shows when the agent adds an MCP server
   ("save Stripe's MCP to my settings", a pasted npx line). One card per server,
   under the reply, following the bridge's "mcp:connect" events: reading the setup,
   saved, starting, browser sign-in, asking for tools, then connected (with its
   tools), needs a key (a field that saves it straight to settings), or couldn't
   start. Each theme draws the connection in its own way; the emblem markup comes
   from here and the motion from app.css. The reply keeps the list (msg._mcp), so
   reopening the chat shows the cards again, settled and refreshed from the bridge. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["mcp-connect"] = ({ $, esc, state, toast, wbMcpOpen, wbMcpLoad, scrollToBottom }) => {
  const isNearBottom = () => {
    const s = $("#chat-scroll");
    return !!s && s.scrollHeight - s.scrollTop - s.clientHeight < 120;
  };
  const WORKING = new Set(["reading", "saved", "launching", "signin", "tools", "waiting"]);
  const LABELS = {
    reading: "Reading the setup",
    saved: "Saved to your settings",
    launching: "Starting",
    signin: "Finish signing in, in your browser",
    tools: "Asking for its tools",
    waiting: "Still starting · it connects on its own",
    ready: "Connected",
    needs_key: "Needs a key to start",
    failed: "Couldn't start",
    cancelled: "Not added",
    removed: "Removed from settings",
  };

  // Which drawing each theme uses. Two themes share one only where they are the
  // same design in another colour (Dark/Light, the two Apertures).
  const THEME_EMBLEM = {
    dark: "matrix", light: "matrix", dim: "beads", retro: "sun", opal: "ring",
    showcase: "corner", neumorphic: "socket", amaranth: "marker", aperture: "iris",
    "aperture-dark": "iris", atelier: "thread", soft: "stitch", pastel: "bubbles",
    cartograph: "route", folio: "ribbon",
  };
  const theme = () => document.documentElement.dataset.theme || "light";

  function emblemHtml(kind, server) {
    const svg = (body, vb = "0 0 40 40") =>
      `<svg viewBox="${vb}" width="40" height="40" focusable="false">${body}</svg>`;
    switch (kind) {
      case "matrix": {
        // 7 columns x 3 rows; a wave runs left to right while it works, and the
        // middle row plus both end columns stay lit once it's connected.
        let dots = "";
        for (let r = 0; r < 3; r++) for (let c = 0; c < 7; c++)
          dots += `<i class="r${r} c${c}" style="--c:${c};--r:${r}"></i>`;
        return `<span class="mx">${dots}</span>`;
      }
      case "beads":
        return `<span class="bd-line"></span>` + Array.from({ length: 5 }, (_, i) => `<i style="--i:${i}"></i>`).join("");
      case "sun":
        return `<span class="sn-sky"><span class="sn-sun"><i></i><i></i><i></i></span></span><span class="sn-horizon"></span>`;
      case "ring":
        return `<span class="rg-ring"></span><span class="rg-stone"></span>`;
      case "corner":
        return `<span class="cn-v"></span><span class="cn-h"></span><span class="cn-p cn-pv"></span><span class="cn-p cn-ph"></span><span class="cn-mark"></span>`;
      case "socket":
        return `<span class="sk-track"><span class="sk-knob"></span></span>`;
      case "marker":
        return `<span class="mk-tile">${esc((server || "m").replace(/[^A-Za-z0-9]/g, "").charAt(0).toUpperCase() || "M")}</span>`;
      case "iris": {
        let blades = "";
        for (let i = 0; i < 6; i++)
          blades += `<g transform="rotate(${i * 60})"><path class="ir-blade" d="M0 -15 L11 -4"/></g>`;
        return svg(`<circle class="ir-rim" r="15"/><g class="ir-spin">${blades}</g><circle class="ir-core" r="3.2"/>`, "-20 -20 40 40");
      }
      case "thread":
        return svg(`<path class="th-guide" d="M4 27 C 12 27, 13 13, 20 20 S 29 13, 36 13"/>`
          + `<path class="th-ink" pathLength="100" d="M4 27 C 12 27, 13 13, 20 20 S 29 13, 36 13"/>`
          + `<circle class="th-nib" cx="36" cy="13" r="2.1"/>`);
      case "stitch":
        return `<span class="st-row"></span><span class="st-knot st-k1"></span><span class="st-knot st-k2"></span>`;
      case "bubbles":
        return `<i class="bb bb1"></i><i class="bb bb2"></i><i class="bb bb3"></i>`
          + svg(`<path class="bb-check" pathLength="10" d="M14.5 20.5 l3.6 3.4 l7.4 -8"/>`);
      case "route":
        return svg(`<path class="rt-path" d="M7 31 C 17 31, 17 13, 32 11"/>`
          + `<path class="rt-done" pathLength="100" d="M7 31 C 17 31, 17 13, 32 11"/>`
          + `<circle class="rt-from" cx="7" cy="31" r="2.4"/>`
          + `<g class="rt-pin"><path d="M32 12.5 c-3.2 -3.6 -4.6 -5.6 -4.6 -7.6 a4.6 4.6 0 0 1 9.2 0 c0 2 -1.4 4 -4.6 7.6z"/><circle cx="32" cy="4.9" r="1.5"/></g>`)
          + `<span class="rt-car"></span>`;
      case "ribbon":
        return `<span class="rb-ribbon"></span><span class="rb-seal">✓</span>`;
      default:
        return "";
    }
  }

  function setEmblem(card) {
    const kind = THEME_EMBLEM[theme()] || "matrix";
    const emb = card.querySelector(".mcpx-emb");
    if (!emb || emb.dataset.kind === kind) return;
    emb.dataset.kind = kind;
    emb.innerHTML = emblemHtml(kind, card.dataset.server);
  }

  // A theme switch redraws every emblem in its own style.
  new MutationObserver(() => document.querySelectorAll(".mcpx").forEach(setEmblem))
    .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

  function cardShell(server, opts = {}) {
    const card = document.createElement("div");
    card.className = "mcpx" + (opts.static ? " is-static" : "");
    card.dataset.server = server || "";
    if (opts.callId) card.dataset.callId = opts.callId;
    card.innerHTML =
      `<span class="mcpx-emb" aria-hidden="true"></span>` +
      `<div class="mcpx-main">` +
        `<div class="mcpx-head"><span class="mcpx-kicker">MCP server</span>` +
          `<span class="mcpx-name"></span></div>` +
        `<div class="mcpx-status" role="status" aria-live="polite"><span class="mcpx-status-text"></span></div>` +
        `<div class="mcpx-route" aria-hidden="true"></div>` +
        `<div class="mcpx-cmd" hidden></div>` +
        `<ul class="mcpx-tools" hidden></ul>` +
        `<form class="mcpx-key" hidden autocomplete="off"></form>` +
        `<p class="mcpx-error" hidden></p>` +
      `</div>` +
      `<button type="button" class="mcpx-open" title="Open in Settings" aria-label="Open ${esc(server || "this server")} in Settings">` +
        `<i class="ph ph-sliders-horizontal" aria-hidden="true"></i><span>Settings</span></button>`;
    setEmblem(card);
    return card;
  }

  function stackFor(row) {
    const col = row?.querySelector(".bubble-col");
    if (!col) return null;
    let stack = col.querySelector(":scope > .mcpx-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.className = "mcpx-stack";
      const after = col.querySelector(":scope > .shown-images") || col.querySelector(":scope > .bubble");
      if (after) after.after(stack);
      else col.prepend(stack);
    }
    return stack;
  }

  function liveRow(chatId) {
    if (state.liveTurn?.row?.isConnected && (!chatId || state.liveTurn.chatId === chatId)) return state.liveTurn.row;
    if (chatId && chatId !== state.chatId) return null;
    const rows = [...document.querySelectorAll("#chat-inner .bubble-row")];
    return rows.reverse().find(r => r.querySelector(".bubble.agent")) || null;
  }

  function findCard(callId, server) {
    const all = [...document.querySelectorAll(".mcpx:not(.is-static)")];
    return all.find(c => c.dataset.callId === callId && c.dataset.server === server)
      // the placeholder made at tool start, before the bridge named the server
      || all.find(c => c.dataset.callId === callId && !c.dataset.named)
      || null;
  }

  function maskSecrets(text) {
    return String(text || "")
      .replace(/(--?(?:[\w-]*(?:key|token|secret|password|pat))[= ])(?!\$\{)\S+/gi, "$1••••")
      .replace(/\b(?:sk|rk|pk)_(?:live|test)_\w+|\bsk-[\w-]{12,}|\bgh[pousr]_\w{12,}|\bgithub_pat_\w+|\bxox[abpr]-[\w-]+|\bglpat-[\w-]+/g, "••••");
  }

  // The service's own logo before its name (the bridge picks it: "<set>/<file>"
  // under assets/vendor, the MCP mark when the service has none). The theme's
  // emblem beside the card stays as it is. Checked before it reaches a style.
  function setLogo(card) {
    const logo = card.dataset.logo || "";
    let el = card.querySelector(".mcpx-head .mcp-logo");
    if (!/^(?:simple-icons|lobe-icons)\/[\w-]+$/.test(logo)) { el?.remove(); return; }
    if (!el) {
      el = document.createElement("span");
      el.className = "mcp-logo";
      el.setAttribute("aria-hidden", "true");
      card.querySelector(".mcpx-name").before(el);
    }
    el.style.setProperty("--mcp-logo", `url('/assets/vendor/${logo}.svg')`);
  }

  function setPhase(card, phase, data = {}) {
    if (!card) return;
    const prev = card.dataset.phase || "";
    card.dataset.phase = phase;
    card.classList.toggle("is-working", WORKING.has(phase));
    if (data.server && data.server !== card.dataset.server) {
      card.dataset.server = data.server;
      const emb = card.querySelector(".mcpx-emb");
      if (emb?.dataset.kind === "marker") emb.innerHTML = emblemHtml("marker", data.server);
    }
    if (data.server) card.dataset.named = "1";
    card.querySelector(".mcpx-name").textContent = card.dataset.server || "New server";
    if (data.logo !== undefined) card.dataset.logo = data.logo || "";
    setLogo(card);
    const open = card.querySelector(".mcpx-open");
    open.hidden = !card.dataset.named || phase === "reading" || phase === "cancelled";
    open.setAttribute("aria-label", `Open ${card.dataset.server || "this server"} in Settings`);

    // The status line: phase words, with counts for a connected server.
    let label = LABELS[phase] || phase;
    if (phase === "ready") {
      const n = Number(data.tool_count ?? data.tools?.length ?? card._toolCount ?? 0);
      card._toolCount = n;
      label = `Connected · ${n} tool${n === 1 ? "" : "s"}`;
    }
    if (phase === "launching" && /\bnpx|uvx|bunx|docker\b/.test(card._command || "") && !card.classList.contains("is-static"))
      label = "Downloading and starting";
    const status = card.querySelector(".mcpx-status-text");
    status.textContent = label;

    // Where it connects: this PC to the server (the remote host when there is one).
    if (data.command !== undefined) card._command = maskSecrets(data.command);
    if (data.remote !== undefined) card._remote = data.remote;
    const cmd = card.querySelector(".mcpx-cmd");
    if (card._command && phase !== "ready") { cmd.hidden = false; cmd.textContent = card._command; cmd.title = card._command; }
    else cmd.hidden = true;
    const route = card.querySelector(".mcpx-route");
    let host = "";
    try { host = card._remote ? new URL(card._remote).host : ""; } catch {}
    route.textContent = `This PC → ${host || card.dataset.server || "server"}`;

    // Tools, once connected: names in a quiet run, a few at a time.
    const tools = card.querySelector(".mcpx-tools");
    if (phase === "ready" && (data.tools?.length || card._tools?.length)) {
      card._tools = data.tools?.length ? data.tools : card._tools;
      const total = Math.max(card._toolCount || 0, card._tools.length);
      const shown = card._tools.slice(0, 8);
      tools.innerHTML = shown.map((t, i) => `<li style="--i:${i}">${esc(t)}</li>`).join("")
        + (total > shown.length ? `<li class="more" style="--i:${shown.length}">+${total - shown.length} more</li>` : "");
      tools.hidden = false;
    } else if (phase !== "ready") {
      tools.hidden = true;
    }

    // Keys: required ones block the start; optional ones sit behind a quiet link.
    const missing = data.missing?.length ? data.missing : (phase === "needs_key" ? card._missing || [] : []);
    if (phase === "needs_key") card._missing = missing;
    const optional = phase === "ready" ? (data.optional_missing || card._optional || []) : [];
    if (phase === "ready") card._optional = optional;
    renderKeyForm(card, phase === "needs_key" ? missing : [], optional);

    const err = card.querySelector(".mcpx-error");
    const errText = phase === "failed" || phase === "needs_key" ? (data.error || "") : "";
    if (errText && !(phase === "needs_key" && /^needs a value for/i.test(errText))) {
      // The server's own last words usually say why (a missing file, a bad key).
      const tail = (data.stderr || []).map(s => String(s).trim()).filter(Boolean).slice(-2).join("\n");
      err.hidden = false;
      err.innerHTML = esc(maskSecrets(tail ? errText.replace(/\s*Its output below usually says why\.?/i, "") : errText))
        + (tail ? `<code>${esc(maskSecrets(tail))}</code>` : "");
    } else if (phase !== "failed") {
      err.hidden = true;
    }

    if (prev !== phase && !card.classList.contains("is-static")) {
      // one-shot class for the settle motion of the new phase
      card.classList.remove("just-changed");
      void card.offsetWidth;
      card.classList.add("just-changed");
    }
  }

  function renderKeyForm(card, required, optional) {
    const form = card.querySelector(".mcpx-key");
    const keys = required.length ? required : [];
    if (!keys.length && !optional.length) { form.hidden = true; form.innerHTML = ""; return; }
    const sig = JSON.stringify([keys, optional]);
    if (form.dataset.sig === sig && !form.hidden) return;   // keep what the user is typing
    form.dataset.sig = sig;
    form.hidden = false;
    if (!keys.length) {
      form.innerHTML = `<button type="button" class="mcpx-optional" data-keys="${esc(optional.join(","))}">`
        + `${esc(optional.join(", "))} not set · add</button>`;
      return;
    }
    form.innerHTML = keys.map((k, i) =>
      `<label class="mcpx-key-row"><span class="mcpx-key-name">${esc(k)}</span>`
      + `<input type="password" name="${esc(k)}" spellcheck="false" autocomplete="new-password" placeholder="Paste it here"${i === 0 ? " data-first" : ""} aria-label="${esc(k)}"></label>`
    ).join("")
      + `<div class="mcpx-key-foot"><small>Saved on this PC only. It never goes into the chat.</small>`
      + `<button type="submit" class="mcpx-connect">Connect</button></div>`;
  }

  // ---- live updates -------------------------------------------------------

  function ensureCard(chatId, callId, server) {
    let card = findCard(callId, server);
    if (card) return card;
    const row = liveRow(chatId);
    const stack = stackFor(row);
    if (!stack) return null;
    const follow = isNearBottom();
    card = cardShell(server, { callId });
    stack.appendChild(card);
    if (follow) requestAnimationFrame(() => scrollToBottom(true));
    return card;
  }

  function mcpConnectToolStart(row, args, callId) {
    if (!row) return;
    const stack = stackFor(row);
    if (!stack || stack.querySelector(`.mcpx[data-call-id="${CSS.escape(callId || "")}"]`)) return;
    const name = typeof args?.name === "string" ? args.name.trim().toLowerCase() : "";
    const card = cardShell(name, { callId });
    stack.appendChild(card);
    setPhase(card, "reading", {});
    card.querySelector(".mcpx-name").textContent = name || "New server";
  }

  function mcpConnectEvent(evt) {
    const callId = String(evt.call_id || "");
    const server = String(evt.server || "");
    const chatId = evt.chat_id || state.chatId;
    if (chatId !== state.chatId) return;
    const card = ensureCard(chatId, callId, server);
    if (!card) return;
    setPhase(card, String(evt.phase || "reading"), { ...evt, server });
  }

  // The tool's result settles cards whose events were missed (a reconnect).
  function mcpConnectToolResult(row, result, callId) {
    const list = result && Array.isArray(result.servers) ? result.servers : result?.server ? [result] : [];
    if (!list.length && result?.error) {
      const card = [...document.querySelectorAll(".mcpx:not(.is-static)")].find(c => c.dataset.callId === callId);
      if (card && WORKING.has(card.dataset.phase || "reading")) {
        setPhase(card, /didn't approve|denied/i.test(result.error) ? "cancelled" : "failed", { error: result.error });
      }
      return;
    }
    for (const r of list) {
      const card = findCard(callId, r.server) || ensureCard(state.chatId, callId, r.server);
      if (!card) continue;
      const phase = cardPhaseFor(r);
      if (phase === card.dataset.phase && phase !== "ready") continue;
      setPhase(card, phase, { server: r.server, tools: r.tools, tool_count: r.tool_count,
        missing: r.missing_keys, optional_missing: r.keys_not_set, error: r.error });
      if (phase === "waiting") pollUntilSettled(card);
    }
  }

  function cardPhaseFor(r) {
    const s = r.state;
    if (s === "running") return "ready";
    if (s === "needs_key") return "needs_key";
    if (s === "starting") return "waiting";
    if (s === "cancelled") return "cancelled";
    return "failed";
  }

  // ---- after a key is saved, or a server that was still starting ----------

  let listCache = { t: 0, data: null, pending: null };
  async function fetchServers(fresh = false) {
    if (!fresh && listCache.data && Date.now() - listCache.t < 1500) return listCache.data;
    if (listCache.pending) return listCache.pending;
    listCache.pending = fetch("/api/mcp/servers").then(r => r.ok ? r.json() : null).catch(() => null)
      .then(d => { listCache = { t: Date.now(), data: d, pending: null }; return d; });
    return listCache.pending;
  }

  function applyServer(card, s) {
    if (!s) { setPhase(card, "removed", {}); return true; }
    if (s.logo) card.dataset.logo = s.logo;
    if (s.state === "running") {
      setPhase(card, "ready", { tools: (s.tools || []).map(t => t.name), tool_count: (s.tools || []).length,
        optional_missing: (s.env || []).filter(e => !e.set).map(e => e.key) });
      return true;
    }
    if (s.state === "starting") { setPhase(card, s.phase === "signin" ? "signin" : s.phase === "tools" ? "tools" : "launching", {}); return false; }
    if (s.needs?.length) { setPhase(card, "needs_key", { missing: s.needs }); return true; }
    if (s.state === "error") { setPhase(card, "failed", { error: s.error, stderr: s.stderr }); return true; }
    if (s.state === "disabled") { setPhase(card, "failed", { error: "Turned off in Settings" }); return true; }
    return true;
  }

  function pollUntilSettled(card, tries = 0) {
    clearTimeout(card._poll);
    card._poll = setTimeout(async () => {
      if (!card.isConnected) return;
      const data = await fetchServers(true);
      const s = (data?.servers || []).find(x => x.name === card.dataset.server);
      const settled = applyServer(card, s);
      if (!settled && tries < 200) pollUntilSettled(card, tries + 1);
    }, tries < 20 ? 900 : 2500);
  }

  async function submitKeys(form) {
    const card = form.closest(".mcpx");
    const values = {};
    form.querySelectorAll("input[type=password]").forEach(inp => { if (inp.value.trim()) values[inp.name] = inp.value.trim(); });
    if (!Object.keys(values).length) { form.querySelector("input")?.focus(); return; }
    const btn = form.querySelector(".mcpx-connect");
    if (btn) btn.disabled = true;
    try {
      const r = await fetch("/api/mcp/servers/key", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: card.dataset.server, values }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { toast(data.error || `HTTP ${r.status}`, "err", 4200, "mcp"); if (btn) btn.disabled = false; return; }
      form.querySelectorAll("input").forEach(inp => { inp.value = ""; });
      form.dataset.sig = "";
      card._missing = [];
      setPhase(card, "launching", {});
      pollUntilSettled(card);
      if (typeof wbMcpLoad === "function") wbMcpLoad();
    } catch (e) {
      toast(String(e.message || e), "err", 4200, "mcp");
      if (btn) btn.disabled = false;
    }
  }

  document.addEventListener("submit", (e) => {
    const form = e.target.closest?.(".mcpx-key");
    if (!form) return;
    e.preventDefault();
    submitKeys(form);
  });
  document.addEventListener("click", (e) => {
    const open = e.target.closest?.(".mcpx-open");
    if (open) { wbMcpOpen(open.closest(".mcpx")?.dataset.server || ""); return; }
    const opt = e.target.closest?.(".mcpx-optional");
    if (opt) {
      const card = opt.closest(".mcpx");
      const keys = String(opt.dataset.keys || "").split(",").filter(Boolean);
      const form = card.querySelector(".mcpx-key");
      form.dataset.sig = "";
      renderKeyForm(card, keys, []);
      form.querySelector("input")?.focus();
    }
  });

  // ---- history --------------------------------------------------------------

  function mcpCardsHtml(list) {
    if (!Array.isArray(list) || !list.length) return "";
    const holder = document.createElement("div");
    holder.className = "mcpx-stack";
    for (const r of list) {
      if (!r?.server) continue;
      const card = cardShell(String(r.server), { static: true });
      card.dataset.named = "1";
      setPhase(card, cardPhaseFor(r) === "waiting" ? "launching" : cardPhaseFor(r),
        { server: r.server, tools: r.tools, tool_count: r.tool_count, missing: r.missing,
          optional_missing: r.optional, error: r.error, logo: r.logo || "" });
      holder.appendChild(card);
    }
    return holder.children.length ? holder.outerHTML : "";
  }

  // Cards drawn from history show what happened then; bring them up to date
  // with the bridge (a key added later, a server removed since).
  async function mcpHydrate(root) {
    const cards = [...(root || document).querySelectorAll(".mcpx.is-static:not([data-hydrated])")];
    if (!cards.length) return;
    cards.forEach(c => { c.dataset.hydrated = "1"; setEmblem(c); });
    const data = await fetchServers();
    if (!data || data.unavailable) return;
    for (const card of cards) {
      const s = (data.servers || []).find(x => x.name === card.dataset.server);
      if (!applyServer(card, s)) pollUntilSettled(card);
    }
  }

  // The reply's own copy of its cards, kept on the message like msg._images.
  function mcpCardsFromRow(row) {
    if (!row) return [];
    const back = { ready: "running", needs_key: "needs_key", failed: "error", cancelled: "cancelled" };
    return [...row.querySelectorAll(".mcpx")].filter(c => c.dataset.named).map(c => ({
      server: c.dataset.server,
      state: back[c.dataset.phase] || "starting",
      tool_count: c._toolCount || 0,
      tools: (c._tools || []).slice(0, 24),
      missing: c._missing || [],
      optional: c._optional || [],
      error: c.querySelector(".mcpx-error:not([hidden])")?.textContent || "",
      logo: c.dataset.logo || "",
    }));
  }

  return { mcpConnectToolStart, mcpConnectEvent, mcpConnectToolResult, mcpCardsHtml, mcpHydrate, mcpCardsFromRow };
};
