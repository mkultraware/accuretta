/* SPDX-License-Identifier: AGPL-3.0-only */
/* Security overview: the dot display, what needs a look, and four rows that unfold.
   The FAQ page and two small helpers live here too. app.js calls this, passing in the
   names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["security-overview"] = ({
  $, $$, api, autoResize, closeSettings, closeUsageStats, createDotBoard, esc, hideToast, loadChats, selectChat, send, toast,
}) => {
  // How long each source stays on the display: time for its picture, or just for its word
  // when a scan runs on schedule while the page happens to be open.
  const SHOW_MS = 680, WORD_MS = 430;
  const LEVELS = { low: [1, "Low severity"], medium: [2, "Medium severity"], high: [3, "High severity"], critical: [3, "Critical severity"] };
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  let data = null, board = null, pollTimer = null, playTimer = null, wired = false;
  let played = 0, playing = false, wasScanning = false, asked = "", wantShow = false, looked = false;

  const post = (path, body = {}) => api(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const isOpen = () => !!$("#security-page")?.classList.contains("open");

  // The app's own messages show above the chat, which this page covers.
  let noteTimer = null;
  function tell(message, kind, ms) {
    const note = $("#so-note");
    if (!isOpen() || !note) return toast(message, kind, ms);
    note.textContent = message;
    note.classList.add("is-shown");
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => note.classList.remove("is-shown"), ms);
  }
  const clock = date => `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

  function dayWord(date) {
    const day = new Date(date).setHours(0, 0, 0, 0), days = Math.round((new Date().setHours(0, 0, 0, 0) - day) / 864e5);
    if (days <= 0) return "";
    return days === 1 ? "yesterday" : date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  }
  function ago(seconds) {
    const date = new Date(seconds * 1000), gone = (Date.now() - date) / 60000;
    if (gone < 1.5) return "just now";
    if (gone < 60) return `${Math.round(gone)} minutes ago`;
    return `${dayWord(date) || "today"} at ${clock(date)}`;
  }
  const stampDate = stamp => new Date(String(stamp || "").replace(" ", "T"));
  function stampWords(stamp) {
    const date = stampDate(stamp);
    if (Number.isNaN(+date)) return "";
    const day = dayWord(date);
    return day ? `${day} ${clock(date)}` : clock(date);
  }

  // Swap a line of words, sliding the new ones in.
  function setLine(node, html) {
    if (!node || node._html === html) return;
    const first = node._html === undefined;
    node._html = html;
    node.innerHTML = html;
    node.classList.remove("is-new");
    if (!first && html) { void node.offsetWidth; node.classList.add("is-new"); }
  }
  const chatLink = row => (row.chat_id && row.chat_title
    ? `<button type="button" class="so-link" data-chat="${esc(row.chat_id)}">${esc(row.chat_title)}</button>` : "");

  // ---------- the display ----------
  // The findings have their own titles below; this line says how to take them.
  function sayLine() {
    const n = (data?.alerts || []).length, state = data?.risk?.state;
    if (!n) return data?.risk?.detail || "";
    if (state === "critical") return n === 1 ? "Critical issue found." : "Critical issues found.";
    if (state === "elevated") return n === 1 ? "1 item needs your attention." : `${n} items need your attention.`;
    return n === 1 ? "1 low-severity item to review." : `${n} low-severity items to review.`;
  }
  function restingWord() {
    const n = (data?.alerts || []).length, state = data?.risk?.state;
    if (data?.scan?.status === "error") return ["STOPPED", "amber"];
    if (!data?.generated_at) return ["READY", "fg"];
    if (state === "critical") return ["CRITICAL", "red"];
    return n ? [`${n} TO REVIEW`, state === "elevated" ? "amber" : "fg"] : ["ALL CLEAR", "fg"];
  }
  function rest(withWave) {
    const [word, tone] = restingWord();
    if (withWave) { board?.finish(word, tone); return; }
    board?.count(0);
    board?.say(word, tone);
  }

  // A scan is over in a few seconds and some sources answer at once. Show them one after
  // another anyway: every word, number and streak on the display is what that source found.
  function play() {
    clearTimeout(playTimer);
    const scan = data?.scan || {}, done = scan.done || [], live = scan.status === "scanning";
    if (!isOpen()) { playing = false; return; }
    if (live && !wasScanning) { wasScanning = true; played = 0; asked = ""; if (wantShow) { $("#security-page").classList.add("is-scanning"); board?.open(); } }
    if (!wasScanning) return;
    playing = true;
    if (played < done.length) {
      const item = done[played];
      if (asked !== item.word) { askFor(item.word, item.label); playTimer = setTimeout(play, wantShow ? 360 : 120); return; }
      board?.answer(item.found, item.ok === false ? "amber" : "fg");
      board?.count(item.found);
      played += 1;
      showProgress(played, item.label);
      playTimer = setTimeout(play, still.matches ? 0 : wantShow ? SHOW_MS : WORD_MS);
      return;
    }
    if (live) {
      playing = false;                       // the next poll brings more
      if (scan.word && asked !== scan.word) askFor(scan.word, scan.stage);
      return;
    }
    wasScanning = playing = wantShow = false;
    $("#security-page").classList.remove("is-scanning");
    show(true);
  }
  function askFor(word, label) {
    asked = word;
    board?.say(word || "CHECKING");
    board?.count(0);
    board?.show(word);
    board?.ask();
    showProgress(played, label, true);
  }
  function showProgress(done, label, waiting) {
    const scan = data?.scan || {}, total = scan.total || Math.max(done, 10);
    const ticks = Array.from({ length: total }, (_, i) =>
      `<i class="${i < done ? (scan.done?.[i]?.ok === false ? "bad" : "on") : waiting && i === done ? "now" : ""}"></i>`).join("");
    setLine($("#so-say"), esc(label || "Starting scan"));
    const when = $("#so-when");
    if (when) { when._html = ""; when.classList.remove("is-new"); when.innerHTML = `<span class="so-ticks" aria-hidden="true">${ticks}</span><span>${Math.max(1, Math.min(done + (waiting ? 1 : 0), total))} of ${total}</span>`; }
  }

  // ---------- what needs a look ----------
  function itemHtml(alert) {
    const [dots, words] = LEVELS[alert.severity] || LEVELS.low, from = chatLink(alert);
    const marks = [0, 1, 2].map(d => `<i class="${d < dots ? "on" : ""}" style="--d:${d}"></i>`).join("");
    const text = alert.command ? String(alert.detail || "").split("Command: ")[0] : alert.detail;
    return `<div><div class="so-in">
      <span class="so-dots" role="img" aria-label="${words}">${marks}</span>
      <div><h2>${esc(alert.title || "Security alert")}</h2>${text ? `<p>${esc(text)}</p>` : ""}
        ${alert.command ? `<code>${esc(alert.command.slice(0, 360))}</code>` : ""}
        ${alert.opinion ? `<p>Model assessment: ${esc(alert.opinion)}</p>` : ""}${from ? `<p>Chat: ${from}</p>` : ""}</div>
      <div class="so-acts">${alert.server ? '<button type="button" class="is-main" data-act="stop">Stop server</button>' : ""}
        <button type="button" data-act="ask">Investigate</button>
        ${alert.whitelistable ? '<button type="button" data-act="allow">Allow</button>' : ""}</div>
    </div></div>`;
  }
  function showItems(rows, animate) {
    const list = $("#so-list");
    if (!list) return;
    const wanted = new Map(rows.map(row => [row.id, row]));
    [...list.children].forEach(node => {
      if (wanted.has(node.dataset.id) || node.classList.contains("is-gone")) return;
      node.classList.add("is-gone");
      setTimeout(() => node.remove(), still.matches ? 0 : 380);
    });
    let fresh = 0, previous = null;
    rows.forEach(row => {
      const html = itemHtml(row);
      let node = [...list.children].find(n => n.dataset.id === row.id && !n.classList.contains("is-gone"));
      if (!node) {
        node = document.createElement("article");
        node.className = `so-item${animate ? " is-new" : ""}`;
        node.dataset.id = row.id;
        node.style.setProperty("--i", fresh++);
      }
      node.dataset.sev = row.severity;
      if (node._html !== html) { node._html = html; node.innerHTML = html; }
      if (previous ? previous.nextElementSibling !== node : list.firstElementChild !== node) previous ? previous.after(node) : list.prepend(node);
      previous = node;
    });
  }

  // ---------- the rows that unfold ----------
  const none = text => `<p class="so-none">${text}</p>`;
  const ask = row => (row.id ? `<button type="button" class="so-link" data-ask="${esc(row.id)}" aria-label="Investigate: ${esc(row.title || row.label)}">Investigate</button>` : "");
  const line = (i, main, side = "") => `<div class="so-line" style="--i:${i}"><span>${main}</span><span>${side}</span></div>`;

  function knownRow() {
    const known = data?.known || [], allowed = data?.whitelist || [];
    const rows = known.map((row, i) => line(i,
      `${esc(row.title)}<small>${[row.reason, row.detail].filter(Boolean).map(esc).join(" ")}${row.chat_title ? ` Chat: ${chatLink(row)}` : ""}</small>`,
      (row.server ? `<button type="button" class="so-link" data-stop="${esc(row.id)}">Stop server</button>` : "") + ask(row)));
    allowed.forEach((row, i) => rows.push(line(known.length + i,
      `${esc(String(row.label || "").split(/[\\/]/).pop() || "Allowed")}<small>Allowed by you${row.reason ? `: ${esc(row.reason)}` : ""}.</small>`,
      `<button type="button" class="so-link" data-disallow="${esc(row.id)}">Remove</button>`)));
    return [plural(rows.length, "item"), rows.join("") || none("No items.")];
  }
  function dayChart(rows) {
    const now = Date.now(), hours = Array(24).fill(0);
    rows.forEach(row => { const h = 23 - Math.floor((now - stampDate(row.time)) / 36e5); if (h >= 0 && h < 24) hours[h] += Math.min(4, row.count || 1); });
    const columns = hours.map((n, c) => `<span>${n ? Array.from({ length: Math.min(4, n) }, (_, d) => `<i style="--c:${c};--d:${d}"></i>`).join("") : '<i class="rest"></i>'}</span>`).join("");
    const at = h => clock(new Date(now - h * 36e5));
    return `<div class="so-day" aria-hidden="true">${columns}</div><div class="so-hours" aria-hidden="true"><span>${at(24)}</span><span>${at(12)}</span><span>now</span></div>`;
  }
  function dayRow() {
    const rows = data?.timeline || [];
    if (!rows.length) return ["No events", none("No recent events.")];
    return [plural(rows.length, "event"), dayChart(rows) + rows.map((row, i) => line(i,
      `${esc(row.label)}${row.count > 1 ? `, ${row.count} times` : ""}${row.chat_title ? `<small>Chat: ${chatLink(row)}</small>` : ""}`,
      `<time>${esc(stampWords(row.time))}</time>${ask(row)}`)).join("")];
  }
  const WATCH_WORDS = {
    running: "running", network: "using the network", new_listener: "listening for connections",
    unsigned: "unsigned", outside_hours: "running outside set hours",
  };
  function watchRow() {
    const rows = data?.watchlist || [];
    const add = '<button type="button" class="so-more" id="btn-watch-add">Add program</button>';
    return [rows.length ? rows.map(row => row.label).join(", ") : "None", rows.map((row, i) => line(i,
      `${esc(row.label || row.process_key)}<small>Alert when: ${esc((row.conditions?.when || ["running"]).map(w => WATCH_WORDS[w] || w).join(", "))}</small>`,
      `<button type="button" class="so-link" data-unwatch="${esc(row.id)}">Remove</button>`)).join("")
      + (rows.length ? "" : none("Add a program to get an alert when it runs.")) + add];
  }
  function checkedRow() {
    const rows = data?.coverage || [], ok = rows.filter(row => row.state === "available").length;
    const missing = rows.filter(row => row.state !== "available").map(row => row.label);
    return [!rows.length ? "No scan yet" : missing.length ? `${ok} of ${rows.length} sources, not available: ${missing.join(", ").toLowerCase()}` : `All ${ok} sources`,
      rows.map((row, i) => line(i, `<span class="so-src"><i class="${row.state === "available" ? "" : esc(row.state)}"></i><span>${esc(row.label || row.source)}${row.note ? `<small>${esc(row.note)}</small>` : ""}</span></span>`)).join("") || none("Run a scan to see the sources.")];
  }
  function showRow(name, [sum, body]) {
    const head = $(`#so-${name}-head`), box = $(`#so-${name}`);
    if (!head || !box) return;
    setLine(head.querySelector(".so-sum"), esc(sum));
    if (box._html !== body) { box._html = body; box.innerHTML = body; }
  }

  function show(animate = false) {
    const scan = data?.scan || {}, failed = scan.status === "error";
    setLine($("#so-say"), esc(failed ? "Scan failed" : sayLine()));
    const coverage = data?.coverage || [], ok = coverage.filter(row => row.state === "available").length;
    setLine($("#so-when"), failed ? esc(scan.error || "Try again.")
      : data?.generated_at ? `Last scan: ${esc(ago(data.generated_at))}` + (coverage.length ? `, ${ok} of ${coverage.length} sources` : "") : "");
    rest(animate);
    showItems(data?.alerts || [], animate);
    const model = $("#so-model"), byModel = data?.summary?.source === "model";
    if (model) {
      model.hidden = !byModel;
      model.innerHTML = byModel ? `<b>Summary</b> ${esc(data.summary.situation || data.summary.headline || "")}` : "";
    }
    const sum = $("#btn-security-analyze");
    if (sum) sum.hidden = byModel || !(data?.alerts || []).length;
    const rows = $("#so-rows");
    if (rows) rows.hidden = !data?.generated_at;     // nothing to unfold before the first scan
    showRow("known", knownRow());
    showRow("day", dayRow());
    showRow("watch", watchRow());
    showRow("checked", checkedRow());
  }

  function renderSecurityOverview(next) {
    if (!next) return;
    // when a scan is over its list of sources is gone from the server: finish from what we have
    if (next.scan?.status !== "scanning" && data?.scan?.done && !next.scan?.done) next.scan = { ...next.scan, done: data.scan.done, total: data.scan.total };
    const scanning = next.scan?.status === "scanning";
    data = next;
    // the sidebar says how many wait, whatever page is open
    const waiting = (data.alerts || []).length, mark = $("#sb-sec-count");
    if (mark) {
      mark.hidden = !waiting;
      mark.innerHTML = `${waiting}<span class="sr-only"> to review</span>`;
      mark.parentElement.title = waiting ? `Security overview, ${waiting} to review` : "Security overview";
    }
    const refresh = $("#btn-refresh-security");
    if (refresh) refresh.disabled = scanning;
    if (!isOpen()) { /* only the popup below */ }
    else if (scanning || wasScanning) { if (!playing) play(); }
    else show();
    clearTimeout(pollTimer);
    if (scanning && isOpen()) pollTimer = setTimeout(loadSecurityOverview, 500);
    renderSecurityAttention(next.attention);
  }

  async function loadSecurityOverview() {
    try {
      const next = await api("/api/security/overview");
      if (next?.error) throw new Error(next.error);
      renderSecurityOverview(next);
      return next;
    } catch (error) {
      setLine($("#so-say"), "Couldn't load the security overview.");
      setLine($("#so-when"), esc(error.message || String(error)));
      return null;
    }
  }
  async function refreshSecurityOverview(pictures = true) {
    const refresh = $("#btn-refresh-security");
    if (refresh) refresh.disabled = true;
    wantShow = pictures && !still.matches;
    try {
      const result = await post("/api/security/refresh");
      if (result?.error) throw new Error(result.error);
      await loadSecurityOverview();
    } catch (error) {
      if (refresh) refresh.disabled = false;
      tell(`Scan failed: ${error.message || error}`, "warn", 4200);
    }
  }
  // Every button on the page: do it, show the new state, say so.
  async function act(button, path, body, done) {
    button.disabled = true;
    const label = button.textContent;
    if (/stop$/.test(path)) button.textContent = "Stopping";
    try {
      const result = await post(path, body);
      if (!result?.ok) throw new Error(result?.error || "Action failed. Try again.");
      renderSecurityOverview(result.overview);
      if (done) tell(done, "ok", 2800);
    } catch (error) {
      button.disabled = false;
      button.textContent = label;
      tell(error.message || String(error), "warn", 4200);
    }
  }
  function onPageClick(event) {
    const button = event.target.closest("button");
    if (!button) return;
    const id = button.closest("[data-id]")?.dataset.id || "", set = button.dataset;
    if (button.classList.contains("so-head")) {
      button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
    } else if (set.act === "stop" || set.stop) act(button, "/api/security/server/stop", { alert_id: set.stop || id }, "Server stopped.");
    else if (set.act === "allow") act(button, "/api/security/whitelist", { alert_id: id }, "Allowed. Manage allowed items under No action needed.");
    else if (set.act === "ask" || set.ask) openSecurityInvestigation(set.ask || id, button);
    else if (set.disallow) act(button, "/api/security/whitelist/remove", { id: set.disallow }, "Removed from allowed items.");
    else if (set.unwatch) act(button, "/api/security/watchlist/remove", { id: set.unwatch }, "Removed from watched programs.");
    else if (button.id === "btn-security-analyze") act(button, "/api/security/summarize", {});
    else if (button.id === "btn-watch-add") openSecurityWatchDialog();
    else if (set.chat) { closeSecurityOverview(); selectChat(set.chat); }
  }

  // A new chat about one row of the page. It starts with the question, so the agent looks into
  // it right away; with no model chosen the question waits in the message box.
  async function openSecurityInvestigation(alertId, button) {
    if (!alertId || button?.disabled) return;
    const label = button?.textContent;
    if (button) { button.disabled = true; button.textContent = "Opening"; }
    try {
      const chat = await post("/api/chats", { origin: "security", security_alert_id: alertId });
      if (!chat?.id) throw new Error(chat?.error || "Couldn't open the chat.");
      closeSecurityOverview();
      await loadChats();
      await selectChat(chat.id);
      if (await send({ prompt: chat.question, mode: "agent" }) === false) {
        const input = $("#composer-input");
        if (input && !input.value) { input.value = chat.question; autoResize(input); }
      }
    } catch (error) {
      tell(error.message || String(error), "warn", 4200);
    } finally {
      if (button) { button.disabled = false; button.textContent = label; }
    }
  }

  // ---------- the note that comes up while you work ----------
  // One line at the message box. Any answer counts as seen, so it doesn't come back.
  let attentionShown = "";
  function renderSecurityAttention(attention) {
    const alerts = attention?.alerts || [];
    const ids = alerts.map(alert => alert.id || alert.title).join("|");
    if (ids === attentionShown) return;
    attentionShown = ids;
    if (!alerts.length || isOpen()) return hideToast("security-attention");
    const one = alerts.length === 1 ? alerts[0] : null;
    window.Acc.notice({
      kind: "ask", key: "security-attention",
      text: one ? `Security alert: ${one.title || "review needed"}` : `${alerts.length} new security alerts`,
      acts: [
        { label: "View", run: openSecurityOverview },
        ...(one ? [{ label: "Investigate", run: () => { ackSecurityAttention(); openSecurityInvestigation(one.id, null); } }] : []),
      ],
      onClose: ackSecurityAttention,
    });
  }
  async function ackSecurityAttention() {
    try {
      const result = await post("/api/security/attention/ack");
      if (result?.overview) renderSecurityOverview(result.overview);
    } catch (_) { /* it is asked again next time */ }
  }

  // ---------- pick a program to watch ----------
  const WATCH_BOXES = { running: "watch-running", network: "watch-network", new_listener: "watch-listener", unsigned: "watch-unsigned", outside_hours: "watch-hours" };
  let programs = null, picked = null;
  const watchChoices = () => Object.keys(WATCH_BOXES).filter(key => $(`#${WATCH_BOXES[key]}`)?.checked);

  function syncWatchDialog() {
    const confirm = $("#security-watch-confirm");
    if (confirm) confirm.disabled = !picked || !watchChoices().length;
  }
  function renderWatchPrograms() {
    const list = $("#security-watch-list");
    if (!list) return;
    const query = ($("#security-watch-search")?.value || "").trim().toLowerCase();
    // one row per program, not one per process
    const rows = [...new Map((programs || []).map(p => [String(p.name || "").toLowerCase(), p])).values()]
      .filter(p => p.name && (!query || `${p.name} ${p.path || ""}`.toLowerCase().includes(query)));
    list.innerHTML = rows.slice(0, 250).map(p => `<button type="button" role="radio" aria-checked="${picked === p.name}" data-program="${esc(p.name)}">
        <strong>${esc(p.name)}</strong><span>${esc(p.path || "Windows system process")}</span></button>`).join("")
      || `<p class="so-none">${!programs ? "Loading running programs" : programs.length ? "No matching programs" : "Couldn't load running programs."}</p>`;
    syncWatchDialog();
  }
  async function openSecurityWatchDialog() {
    const dialog = $("#security-watch");
    if (!dialog) return;
    programs = picked = null;
    $("#security-watch-search").value = "";
    Object.values(WATCH_BOXES).forEach(id => { $(`#${id}`).checked = id === "watch-running"; });
    dialog.hidden = false;
    renderWatchPrograms();
    if (matchMedia("(hover: hover)").matches) $("#security-watch-search").focus();   // on a phone this would bring up the keyboard
    try { programs = (await api("/api/security/processes"))?.processes || []; } catch (_) { programs = []; }
    renderWatchPrograms();
  }
  function closeSecurityWatchDialog() {
    const dialog = $("#security-watch");
    if (!dialog || dialog.hidden) return false;
    dialog.hidden = true;
    $("#btn-watch-add")?.focus();
    return true;
  }
  async function submitSecurityWatch() {
    const when = watchChoices(), hour = id => Math.max(0, Math.min(23, Math.round(Number($(id)?.value) || 0)));
    if (!picked || !when.length) return;
    const button = $("#security-watch-confirm");
    button.disabled = true;
    try {
      const result = await post("/api/security/watchlist", {
        process_key: `name:${picked.toLowerCase()}`, label: picked, acknowledge_compute: true,
        conditions: { when, ...(when.includes("outside_hours") ? { hours: { start: hour("#watch-from"), end: hour("#watch-to") } } : {}) },
      });
      if (!result?.ok) throw new Error(result?.error || "Couldn't add the program.");
      closeSecurityWatchDialog();
      renderSecurityOverview(result.overview);
      tell(`${picked} added to watched programs.`, "ok", 2600);
    } catch (error) {
      tell(error.message || String(error), "warn", 4200);
    }
    syncWatchDialog();
  }

  function wire() {
    if (wired) return;
    wired = true;
    $("#security-page").addEventListener("click", onPageClick);
    $("#security-watch").addEventListener("click", event => {
      const row = event.target.closest("[data-program]");
      if (row) { picked = row.dataset.program; renderWatchPrograms(); }
      else if (event.target === event.currentTarget || event.target.closest("[data-close]")) closeSecurityWatchDialog();
      else if (event.target.closest("#security-watch-confirm")) submitSecurityWatch();
    });
    $("#security-watch-search").addEventListener("input", renderWatchPrograms);
    $("#security-watch").addEventListener("change", syncWatchDialog);
  }

  async function openSecurityOverview() {
    const page = $("#security-page");
    if (!page) return;
    closeFaq();
    closeSettings();
    wire();
    page.classList.add("open");
    page.setAttribute("aria-hidden", "false");
    board = board || createDotBoard($("#so-board"));
    board.start();
    const next = await loadSecurityOverview();
    if (!next || !isOpen()) return;
    // The pictures play on the first look of a session and whenever Scan now is pressed;
    // the quick refresh of an older result only changes the words.
    const old = !next.generated_at || Date.now() / 1000 - Number(next.generated_at) > 90;
    if (old && next.scan?.status !== "scanning") refreshSecurityOverview(!looked);
    looked = true;
    if (next.attention?.alerts?.length) ackSecurityAttention();
  }
  function closeSecurityOverview() {
    const page = $("#security-page");
    if (!page?.classList.contains("open")) return;
    closeSecurityWatchDialog();
    clearTimeout(pollTimer);
    clearTimeout(playTimer);
    $("#so-note")?.classList.remove("is-shown");
    wasScanning = playing = wantShow = false;
    page.classList.remove("open", "is-scanning");
    page.setAttribute("aria-hidden", "true");
    board?.stop();
  }
  // Security, Support and Usage open beside the sidebar. Going to a chat, a file or
  // a new session from there closes whichever is open.
  function closePages() {
    closeSecurityOverview();
    closeFaq();
    closeUsageStats();
  }
  window.Acc.closePages = closePages;
  document.addEventListener("click", (e) => {
    if (e.target.closest?.("#sidebar :is(.chatrow, .ws-file, .tree-row, #btn-new-chat), .palette-item")) closePages();
  }, true);
  // Escape closes the dialog first, then the page.
  const escapeSecurityOverview = () => { if (!closeSecurityWatchDialog()) closeSecurityOverview(); };

  // ---------- FAQ ----------
  function filterFaq(query = "") {
    const normalized = String(query).trim().toLowerCase();
    let visibleItems = 0;
    $$("#faq-page .faq-item").forEach(item => {
      const visible = !normalized || item.textContent.toLowerCase().includes(normalized);
      item.hidden = !visible;
      if (visible) visibleItems += 1;
    });
    $$("#faq-page [data-faq-section]").forEach(section => {
      section.hidden = !section.querySelector(".faq-item:not([hidden])");
    });
    const empty = $("#faq-empty");
    if (empty) empty.hidden = visibleItems !== 0;
    const note = $("#faq-results-note");
    if (note) note.textContent = normalized
      ? `${visibleItems} ${visibleItems === 1 ? "answer" : "answers"} found`
      : "";
  }

  function syncFaqNav() {
    const scroller = $(".faq-page-scroll");
    if (!scroller) return;
    const sections = [...$$("#faq-page [data-faq-section]:not([hidden])")];
    if (!sections.length) return;
    const top = scroller.getBoundingClientRect().top + 110;
    let active = sections[0];
    for (const section of sections) {
      if (section.getBoundingClientRect().top <= top) active = section;
    }
    $$("#faq-page [data-faq-nav]").forEach(link => {
      link.classList.toggle("active", link.dataset.faqNav === active.id);
    });
  }

  function openFaq() {
    const page = $("#faq-page");
    if (!page) return;
    closeUsageStats();
    closeSecurityOverview();
    closeSettings();
    page.classList.add("open");
    page.setAttribute("aria-hidden", "false");
    requestAnimationFrame(syncFaqNav);
  }

  // Open the FAQ on one answer: clear any search that would hide it, expand
  // it and bring it into view.
  function openFaqAt(itemId) {
    const search = $("#faq-search");
    if (search?.value) { search.value = ""; filterFaq(""); }
    openFaq();
    const item = document.getElementById(itemId);
    if (!item) return;
    item.open = true;
    requestAnimationFrame(() => item.scrollIntoView({ block: "center" }));
  }

  function closeFaq() {
    const page = $("#faq-page");
    if (!page) return;
    page.classList.remove("open");
    page.setAttribute("aria-hidden", "true");
  }

  async function refreshGitHubStatus() {
    const badge = $("#github-conn-status");
    if (!badge) return;
    try {
      const r = await api("/api/github/status");
      if (r && r.connected && r.login) {
        badge.textContent = `Connected as ${r.login}`;
      } else {
        badge.textContent = "Not connected";
        badge.style.color = "";
      }
    } catch {
      badge.textContent = "Not connected";
      badge.style.color = "";
    }
  }

  // Collapse the finished work (thinking + tools) under one "Worked for Xs"
  // line, only when tools ran; a pure Q&A turn keeps "Thought for Xs". The
  // think-header caret folds both.
  // The finish says it twice within a moment (the last event, then the turn's end): once
  // counted, the seconds stay, so the line doesn't change under the reader's eyes.
  function workedSecs(row) {
    if (row._worked && Date.now() - row._worked.at < 2000) return row._worked.secs;
    const secs = row._workStart ? Math.max(1, Math.round((Date.now() - row._workStart) / 1000)) : 0;
    row._worked = { secs, at: Date.now() };
    return secs;
  }
  function workedLabel(row) {
    const secs = row?.querySelector(".bubble-col .tool-group") ? workedSecs(row) : 0;
    if (!secs) return "";
    return `Worked for ${secs >= 60 ? `${Math.floor(secs / 60)} min ${secs % 60} s` : `${secs} s`}`;
  }
  window.Acc.workedLabel = workedLabel;
  function collapseWorkBlock(row) {
    if (!row) return;
    const col = row.querySelector(".bubble-col");
    const think = row.querySelector(".think-container");
    const group = col && col.querySelector(".tool-group");
    if (!think || !group) return;
    const title = think.querySelector(".think-title");
    const secs = workedSecs(row), label = workedLabel(row);
    // The tool card underneath already says how many tools ran.
    if (title && label && title.textContent !== label) window.Acc.settleThinking(think, label);
    think.classList.add("has-worklog");
    window.Acc.planTook?.(row, secs);
    const caret = think.querySelector(".think-caret");
    if (caret) caret.className = `ph ph-caret-${group.classList.contains("collapsed") ? "right" : "down"} think-caret`;
  }
  return {
    loadSecurityOverview, refreshSecurityOverview, openSecurityOverview,
    closeSecurityOverview, escapeSecurityOverview,
    filterFaq, syncFaqNav, openFaq, openFaqAt, closeFaq, refreshGitHubStatus, collapseWorkBlock,
  };
};
