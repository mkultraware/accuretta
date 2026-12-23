/* SPDX-License-Identifier: AGPL-3.0-only */
/* The progress card behind security assessments, passive intelligence, frontend audits
   and deep research: who it is about, what was found so far, and the last three steps
   in plain words with what came back. When the run ends the steps give way to the result. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["step-card"] = () => {
  const KEEP = 14;          // rows kept while running; three of them show
  const SHOW_SECONDS = 400; // a step slower than this shows its own seconds

  const node = (cls, text) => {
    const el = document.createElement("span");
    el.className = cls;
    if (text) el.textContent = text;
    return el;
  };
  const setText = (el, text) => { if (el.textContent !== text) el.textContent = text; };
  // An address as people say it; anything else as it is.
  const place = (s) => String(s || "").trim().replace(/^https?:\/\/(?:www\.)?([^/\s]+)\/?$/i, "$1").replace(/^https?:\/\/(www\.)?/i, "");
  const calm = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  function clock(ms) {
    const s = Math.max(0, Math.floor(ms / 1000));
    const two = (n) => String(n).padStart(2, "0");
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    return h ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
  }
  const seconds = (ms) => (ms < 9950 ? `${(ms / 1000).toFixed(1)} s` : ms < 60000 ? `${Math.floor(ms / 1000)} s` : clock(ms));

  // parts: the class names the strip above the message box reads its line from.
  // single: a run that is one long step, so the card is one row high.
  function create({ name, kind, who, parts = {}, timed = true, single = false }) {
    const el = document.createElement("section");
    el.className = `step-card ${name}${single ? " is-single" : ""}`;
    el.setAttribute("aria-label", kind);
    const top = document.createElement("div");
    top.className = "sc-top";
    const whoEl = node(`sc-who ${parts.who || ""}`.trim());
    const kindEl = node(`sc-kind ${parts.kind || ""}`.trim(), kind);
    const sumEl = node("sc-sum"), timeEl = node("sc-time");
    top.append(whoEl, kindEl, sumEl, timeEl);
    const view = document.createElement("div");
    view.className = "sc-steps";
    const list = document.createElement("div");
    list.className = "sc-list";
    view.append(list);
    // Read out and shown on the strip line; on the card the steps already say it.
    const stateEl = node(`sc-state ${parts.state || ""}`.trim());
    stateEl.setAttribute("role", "status");
    el.append(top, view, stateEl);

    const t0 = Date.now();
    const running = [];     // { row, key, tool, since }
    let done = false, timer = 0;

    function tick() {
      if (!el.isConnected || done) { clearInterval(timer); timer = 0; return; }
      if (!el.offsetParent) return;      // folded away: nothing to draw
      const now = Date.now();
      if (timed) setText(timeEl, clock(now - t0));
      for (const step of running) {
        if (now - step.since > SHOW_SECONDS) setText(step.row.lastChild, seconds(now - step.since));
      }
    }
    // Every call restarts it, so a card that was off the page picks its clock up again.
    function wake() {
      if (!timer && !done) timer = setInterval(tick, 200);
    }

    function add(text, { mono = false, result = "", tone = "", strong = false } = {}) {
      const row = document.createElement("div");
      row.className = "sc-step" + (strong ? " is-strong" : "");
      const what = node("sc-what" + (mono ? " is-mono" : ""), text);
      what.title = text;
      row.append(what, node("sc-res" + (tone ? ` is-${tone}` : ""), result));
      list.append(row);
      return row;
    }
    // The first three rows fill the card from the top; after that each new one
    // pushes the oldest out.
    function roll() {
      while (list.children.length > KEEP) list.firstChild.remove();
      const full = list.children.length > (single ? 1 : 3);
      list.classList.toggle("is-rolling", full);
      if (!el.offsetParent || calm()) return;
      const from = full ? { transform: "translateY(24px)" } : { opacity: 0, transform: "translateY(6px)" };
      (full ? list : list.lastChild).animate?.([from, full ? { transform: "none" } : { opacity: 1, transform: "none" }],
        { duration: 300, easing: "cubic-bezier(.2, .8, .2, 1)" });
    }

    const card = {
      el,
      get done() { return done; },
      get empty() { return !list.children.length; },
      elapsed: () => Date.now() - t0,
      who(text) { if (text) { setText(whoEl, place(text)); whoEl.title = String(text); } },
      state(text) { setText(stateEl, text); },
      sum(text, tone = "") {
        setText(sumEl, text || "");
        sumEl.className = "sc-sum" + (tone ? ` is-${tone}` : "");
      },
      // One step begins. key tells steps that run side by side apart.
      start(step, { key = "", tool = "" } = {}) {
        if (done || !step) return;
        running.push({ row: add(step.text, step), key, tool, since: Date.now() });
        roll();
        wake();
      },
      finish(result = {}, { key = "", tool = "" } = {}) {
        let i = key ? running.findIndex(s => s.key === key) : -1;
        if (i < 0) i = running.findIndex(s => !tool || s.tool === tool);
        if (i < 0) return;
        const res = running.splice(i, 1)[0].row.lastChild;
        setText(res, result.text || "done");
        res.className = "sc-res" + (result.tone ? ` is-${result.tone}` : "");
      },
      // Something worth its own line that is not a step.
      note(text, opts) {
        if (done) return;
        add(text, opts);
        roll();
        wake();
      },
      // The run is over: the steps give way to these rows, and the clock stops.
      settle(rows, state) {
        if (done) return;
        if (timed) setText(timeEl, clock(Date.now() - t0));
        done = true;
        clearInterval(timer);
        timer = 0;
        running.length = 0;
        if (rows) {
          list.replaceChildren();
          rows.forEach(row => add(row.text, row));
        } else {
          for (const row of list.children) if (!row.lastChild.textContent.trim()) setText(row.lastChild, "stopped");
          while (list.children.length > 3) list.firstChild.remove();
        }
        el.classList.add("is-done");
        if (state) card.state(state);
      },
      actions(...buttons) {
        const bar = document.createElement("div");
        bar.className = "sc-actions";
        bar.append(...buttons);
        el.append(bar);
      },
    };
    card.who(who);
    if (timed) setText(timeEl, "0:00");
    el._card = card;
    return card;
  }

  // ---------- tools in plain words ----------
  const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
  const num = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);
  const size = (v) => (Array.isArray(v) ? v.length : 0);

  // Path and query of an address; the host when there is nothing after it.
  function path(address) {
    const s = String(address || "").trim();
    const rest = s.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/?#]+/i, "");
    return rest === s ? s : rest || "/";
  }
  const at = (args) => path(args.url || args.target || args.endpoint) || "the target";

  const BROWSER = {
    navigate: a => `Opening ${path(a.url) || "a page"}`, snapshot: () => "Reading the page", click: () => "Clicking on the page",
    fill: () => "Filling in a field", press: () => "Pressing a key", wait: () => "Waiting for the page",
    requests: () => "Watching what the page asks for", pages: () => "Looking at open pages",
    select_page: () => "Switching pages", screenshot: () => "Taking a picture of the page", close: () => "Closing the browser",
  };
  const TOKEN = { decode: "Reading a token", crack: "Guessing a token's secret", verify: "Checking a token" };

  // What a step is. Anything without a line here is not shown.
  const STEPS = {
    http_request: a => ({ text: `${String(a.method || "GET").toUpperCase()} ${path(a.url || a.target) || "/"}`, mono: true }),
    observe_response: a => ({ text: `GET ${path(a.url) || "/"}`, mono: true }),
    web_fetch: a => `Reading ${place(a.url) || "a page"}`,
    web_search: a => `Searching for ${String(a.query || a.q || "sources").trim()}`,
    rt_browser: a => (BROWSER[a.action] || BROWSER.snapshot)(a),
    rt_access_check: a => `Two accounts on ${at(a)}`,
    validate_finding: a => `Checking again, ${at(a)}`,
    review_finding: () => "Going over the proof",
    compare_evidence: () => "Comparing two answers",
    sql_injection: a => `Database injection on ${a.param || at(a)}`,
    sandbox_sqlmap: a => `sqlmap on ${at(a)}`,
    recon_injection_probe: a => `Injection checks on ${at(a)}`,
    fuzz: a => `Trying values for ${a.param || at(a)}`,
    batch_probe: a => (size(a.targets) ? `Probing ${plural(size(a.targets), "address", "addresses")}` : "Probing the pages"),
    cors_probe: a => `Reads from other sites, ${at(a)}`,
    jwt_tool: a => TOKEN[a.operation] || "Making a token",
    encode_decode: a => (a.operation === "decode" ? "Decoding text" : "Encoding text"),
    tcp_send: a => `Talking to ${a.host || a.target || "the host"}${a.port ? `:${a.port}` : ""}`,
    recon_auth_spray: a => `Trying sign-ins on ${at(a)}`,
    recon_dns: () => "Mail and name servers",
    recon_rdap: () => "Who the domain belongs to",
    recon_subdomains: () => "Names on its certificates",
    recon_web_archive: () => "Old copies in the web archive",
    recon_shodan: () => "Known open services",
    recon_cve_match: a => `Known holes in ${[a.package, a.version].filter(Boolean).join(" ") || "its software"}`,
    recon_http_fingerprint: () => "What the site runs on",
    recon_tls_audit: () => "The site's certificate",
    recon_port_scan: () => "Open ports",
    sandbox_nmap: () => "Open ports",
    recon_open_services: () => "Services without a password",
    recon_content_discovery: () => "Pages nobody links to",
    recon_check_exposure: () => "Files left in the open",
    recon_subdomain_takeover: () => "Abandoned subdomains",
    recon_map: () => "Mapping the site",
    recon_capture_evidence: a => `Saving proof from ${at(a)}`,
    scan_js_secrets: () => "Keys in the site's scripts",
    rt_generate_report: () => "Writing the report",
    run_python: () => "Running its own script",
    powershell: () => "Running a command",
    sandbox_shell: () => "Running a command",
    research_plan: () => "Planning the investigation",
    research_note: a => String(a.finding || "Noting what it found").trim(),
    research_notebook: () => "Going back over its notes",
    research_publish: () => "Preparing the presentation",
    read_file: a => `Reading ${String(a.path || "a file").split(/[\\/]/).pop()}`,
  };

  function describe(name, args) {
    const make = Object.hasOwn(STEPS, name) ? STEPS[name] : String(name || "").startsWith("mcp_osint")
      ? () => `OSINT, ${name.replace(/^mcp_osint_?/, "").replace(/_/g, " ") || "lookup"}` : null;
    if (!make) return null;
    const step = make(args && typeof args === "object" ? args : {});
    return typeof step === "string" ? { text: step } : step;
  }

  const some = (n, word, tone = "warm") => (n > 0 ? { text: `${n} ${word}`, tone } : { text: "nothing" });
  const status = r => ({ text: r.status ? String(r.status) : "done" });
  const ACCESS = {
    enforced: { text: "holds" }, candidate: { text: "got through", tone: "warm" },
    candidate_if_restricted: { text: "got through", tone: "warm" }, open_without_sign_in: { text: "open to all", tone: "warm" },
    inspect: { text: "answers differ" },
  };
  // What came back. "holds" means the check did not get anywhere.
  const RESULTS = {
    http_request: status, observe_response: status, rt_browser: status, recon_http_fingerprint: status,
    web_fetch: () => ({ text: "read" }), read_file: () => ({ text: "read" }),
    web_search: r => ({ text: plural(num(r.count) || size(r.results), "result") }),
    rt_access_check: r => ACCESS[r.outcome] || { text: "not clear" },
    validate_finding: r => (r.likely_real === true ? { text: "holds up" } : { text: "false alarm" }),
    review_finding: r => (r.eligible ? { text: "holds up" } : { text: "needs more proof" }),
    sql_injection: r => (r.injectable ? { text: "gets in", tone: "warm" } : { text: "holds" }),
    sandbox_sqlmap: r => (r.injectable ? { text: "gets in", tone: "warm" } : { text: "holds" }),
    recon_injection_probe: r => some(num(r.finding_count), "to check"),
    fuzz: r => ({ text: r.distinct_count ? plural(num(r.distinct_count), "kind") + " of answer" : "done" }),
    batch_probe: r => some(num(r.hit_count), "to check"),
    cors_probe: r => (r.vulnerable ? { text: "allowed", tone: "warm" } : { text: "holds" }),
    jwt_tool: r => (r.operation === "crack" ? (r.found ? { text: "found", tone: "warm" } : { text: "holds" }) : { text: "done" }),
    tcp_send: r => ({ text: r.received_bytes ? plural(num(r.received_bytes), "byte") : "no answer" }),
    recon_auth_spray: r => some(num(r.valid_count), "worked"),
    recon_cve_match: r => some(num(r.vuln_count), "known"),
    recon_subdomains: r => ({ text: plural(num(r.count) || size(r.subdomains), "name") }),
    recon_tls_audit: r => some(size(r.findings), "to check"),
    recon_port_scan: r => ({ text: `${num(r.open_count)} open` }),
    sandbox_nmap: r => ({ text: `${num(r.open_ports) || size(r.open_ports)} open` }),
    recon_open_services: r => some(num(r.finding_count), "to check"),
    recon_content_discovery: r => ({ text: `${num(r.found_count)} found` }),
    recon_check_exposure: r => some(num(r.finding_count), "to check"),
    recon_subdomain_takeover: r => some(num(r.vulnerable_count), "to check"),
    recon_map: r => ({ text: plural(num(r.stats?.endpoints) || size(r.endpoints), "address", "addresses") }),
    recon_capture_evidence: () => ({ text: "saved" }),
    scan_js_secrets: r => some(num(r.finding_count), "found"),
    research_plan: r => ({ text: size(r.questions) ? plural(size(r.questions), "question") : "done" }),
    research_note: () => ({ text: "noted" }),
  };

  function outcome(name, result) {
    const r = result && typeof result === "object" ? result : {};
    if (r.scope_blocked) return { text: "outside the rules", tone: "warm" };
    if (r.superseded || r.not_executed || r.loop_breaker) return { text: "skipped" };
    if (r.rate_limited) return { text: "asked to slow down", tone: "warm" };
    const error = String(r.error || "");
    if (error || r.ok === false || r.timed_out) {
      if (/^http_request$|^observe_response$/.test(name) && num(r.status)) return { text: String(r.status) };
      if (r.timed_out || /timed? ?-?out/i.test(error)) return { text: "timed out" };
      if (/denied|declined/i.test(error)) return { text: "not allowed" };
      if (/refused|reset|unreachable|getaddrinfo|resolve|connect|ssl|certificate|no route|remote end/i.test(error)) return { text: "no answer" };
      return { text: "didn't work" };
    }
    if (num(r.exit_code) !== 0) return { text: "didn't work" };
    return (Object.hasOwn(RESULTS, name) ? RESULTS[name](r) : null) || { text: "done" };
  }

  const api = { create, describe, outcome, plural };
  window.Acc.stepCard = api;     // research-ui.js is not a section and finds it here
  return api;
};
