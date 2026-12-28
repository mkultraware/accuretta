/* SPDX-License-Identifier: AGPL-3.0-only */
/* tool card: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["tool-card"] = ({
  $, TOOL_ICON_MAP, TOOL_SVG, WRENCH_SVG, buildCommandsCardHtml, buildMcpCardHtml,
  buildWritesCardHtml, ensureMcpLogos, esc, isCommandTool, mcpDisplayName, mcpLogoHtml,
  previewWorkspaceSource, renderWebSearchChips, shortPath, state, toolResultFailed,
}) => {
  // One card per agent turn, always the full width of the reply column, so
  // changing labels never resize it. Collapsed (the default) it is a single
  // line holding the latest action, replaced in place as the agent moves on.
  // Expanded it lists every call: the newest four in view, earlier ones a
  // scroll up. Each row opens to show the call's input and result. The root
  // keeps .tool-group/.activity-group so turn-level code still finds it.
  const TCARD_STATE_SVG = {
    running: '<span class="tcard-spin" aria-hidden="true"></span>',
    done: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 8.4l3 3 6-6.8"/></svg>',
    err: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M8 4.9v3.5M8 11h.01"/></svg>',
    stopped: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="8" cy="8" r="6"/><rect x="6" y="6" width="4" height="4" rx=".6" fill="currentColor" stroke="none"/></svg>',
    unchecked: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M5.6 8h4.8"/></svg>',
    waiting: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" aria-hidden="true"><path d="M8 1.9l5 1.9v3.9c0 3.1-2.1 5.3-5 6.4-2.9-1.1-5-3.3-5-6.4V3.8z"/></svg>',
  };
  const TCARD_HEAD_ICONS = 4;

  function tcardIconKey(name) {
    const mcp = /^mcp_([^_]+)_/.exec(name || "");
    if (mcp) return `mcp:${mcp[1]}`;
    return TOOL_ICON_MAP[name]?.run || "wrench";
  }
  // What a tool does, for its icon's tint (workbench.css .tcard-ico[data-cat]).
  // Checked in order, so security tools win over the generic read/run
  // prefixes they share (read_bytes, sandbox_nmap). Unlisted tools (memory,
  // plans, skills) stay neutral.
  const TCARD_CATS = [
    ["sec", /^(recon_|sandbox_(nmap|sqlmap)|yara_|binary_|binwalk_|ghidra_|disasm_|decompile_|scan_|jwt_|sql_injection|fuzz|cors_probe|audit_http|batch_probe|tcp_send|persistence_hunt|security_overview|parse_ev|analyze_pcap|strings_dump|read_bytes|extract_squashfs|network_snapshot|file_inspect|carve_file|rt_|\w*finding)/],
    ["web", /^(web_|http_request|observe_response)/],
    ["write", /^(write_file|edit_file|patch_file|delete_file|replace_ast_node|remote_write_file|remote_file_|remote_copy_|extract_archive|git_(add|commit|reset|restore|checkout|branch|init))/],
    ["run", /^(run_|sandbox_run|remote_shell|open_program|session_|desktop_|check_syntax|check_deps|git_(push|pull|fetch|clone))/],
    ["read", /^(read_|list_directory|remote_list_directory|remote_read_file|grep_files|find_|project_map|git_(status|log|diff|show|remote))/],
  ];
  function tcardIconCat(name) {
    const hit = TCARD_CATS.find(([, re]) => re.test(name || ""));
    return hit ? hit[0] : "";
  }
  function tcardIconHtml(name) {
    const key = tcardIconKey(name);
    if (key.startsWith("mcp:")) {
      const server = key.slice(4);
      if (typeof ensureMcpLogos === "function") {
        ensureMcpLogos(() => {
          document.querySelectorAll(".tcard").forEach(g => {
            g.querySelectorAll(".tcard-row").forEach(r => {
              if (!/^mcp_/.test(r.dataset.name || "")) return;
              const ico = r.querySelector(":scope > .tcard-line > .tcard-ico");
              if (ico) ico.outerHTML = tcardIconHtml(r.dataset.name);
            });
            const headIcons = g.querySelector(".tcard-icons");
            if (headIcons) delete headIcons.dataset.sig;
            const flowIcons = g.querySelector(".tcard-flow-icons");
            if (flowIcons) delete flowIcons.dataset.sig;
            tcardSync(g);
          });
        });
      }
      if (typeof mcpLogoHtml === "function") return mcpLogoHtml(server);
      let h = 0;
      for (const ch of server) h = (h * 31 + ch.charCodeAt(0)) % 360;
      return `<span class="tcard-ico tcard-mono" data-cat="mcp" style="--tc-h:${h}" title="${esc(server)}">${esc((server[0] || "?").toUpperCase())}</span>`;
    }
    const cat = tcardIconCat(name);
    return `<span class="tcard-ico"${cat ? ` data-cat="${cat}"` : ""}>${TOOL_SVG[key] || WRENCH_SVG}</span>`;
  }

  // Desktop inline Flow breaks file edits and shell/test runs out onto clean
  // borderless rows while exploration and MCP lookups stay grouped above them.
  const TFLOW_EDIT_TOOLS = new Set([
    "edit_file", "write_file", "patch_file", "replace_ast_node", "delete_file", "remote_write_file",
  ]);
  const TFLOW_CMD_TOOLS = new Set([
    "run_powershell", "run_tests", "sandbox_run", "remote_shell",
  ]);
  const TFLOW_GLYPH = {
    edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>',
    del: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>',
    cmd: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 8 4 4-4 4M12 16h6"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    spinner: '<svg class="tflow-spin-svg" viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="6" stroke="currentColor" stroke-opacity="0.22" stroke-width="1.7"/><path d="M14 8a6 6 0 0 0-6-6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>',
  };
  function tflowFormatTimer(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}s`;
  }
  function tflowSyncRunningMeta(metaEl, row, kind) {
    if (!metaEl) return;
    let wrap = metaEl.querySelector(":scope > .tflow-run-meta");
    if (!wrap) {
      metaEl.innerHTML = `<span class="tflow-run-meta"><span class="tflow-timer" hidden></span>${TFLOW_GLYPH.spinner}</span>`;
      wrap = metaEl.firstElementChild;
    }
    const timerEl = wrap?.querySelector(".tflow-timer");
    if (!timerEl) return;
    const elapsed = row.dataset.t0 ? (Date.now() - Number(row.dataset.t0)) : 0;
    const showTimer = row.dataset.waiting !== "true" && elapsed >= 900 && (kind === "cmd" || elapsed >= 1900);
    if (showTimer) {
      const txt = tflowFormatTimer(elapsed + 150);
      if (timerEl.textContent !== txt) timerEl.textContent = txt;
      timerEl.hidden = false;
    } else {
      timerEl.hidden = true;
    }
  }
  function tflowKind(name) {
    if (TFLOW_EDIT_TOOLS.has(name)) return "edit";
    if (TFLOW_CMD_TOOLS.has(name)) return "cmd";
    return "explore";
  }
  function tflowEditVerb(name, running) {
    if (name === "delete_file") return running ? "Deleting" : "Deleted";
    if (name === "write_file" || name === "remote_write_file") return running ? "Writing" : "Wrote";
    return running ? "Editing" : "Edited";
  }
  // The flow keeps this many file rows on screen, the newest at the bottom.
  // Older ones fold into the card's list with the other finished steps.
  const TFLOW_SHOWN = 3;
  const TFLOW_NAME_AFTER = 250;
  // A file the model is still writing. Its call hasn't started, so it has no
  // row yet: a draft holds its place at the bottom of the flow and becomes the
  // call's own row at tool_start.
  function showToolDraft(stack, evt) {
    const name = String(evt.name || "");
    if (!stack || !TFLOW_EDIT_TOOLS.has(name)) return false;
    const group = ensureToolActivityGroup(stack);
    const drafts = (group._drafts ||= new Map());
    const key = String(evt.call ?? "0");
    let draft = drafts.get(key);
    if (!draft || draft.name !== name) {
      draft = { name, path: "", shown: 0, target: 0, at: performance.now(), timer: 0, countEl: null };
      drafts.set(key, draft);
    }
    draft.path = String(evt.path || "") || draft.path;
    tflowCountTo(draft, Number(evt.added ?? evt.lines) || 0);
    tcardSync(group);
    return true;
  }
  // Counts arrive a few lines at a time. Spread each jump over the time since
  // the last one, so the number climbs steadily.
  function tflowCountTo(draft, target) {
    const now = performance.now();
    const span = Math.min(2500, Math.max(150, now - draft.at));
    draft.at = now;
    draft.target = target;
    clearInterval(draft.timer);
    const left = target - draft.shown;
    if (left <= 0 || window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) { draft.shown = target; return; }
    const step = Math.max(1, Math.ceil(left / (span / 40)));
    draft.timer = setInterval(() => {
      draft.shown = Math.min(target, draft.shown + step);
      if (draft.countEl) draft.countEl.textContent = `+${draft.shown}`;
      if (draft.shown >= target || !draft.countEl?.isConnected) clearInterval(draft.timer);
    }, Math.max(40, span * step / left));
  }
  // The started call's draft, taken off the list.
  function tflowTakeDraft(group, evt) {
    const path = String(evt.arguments?.path || "");
    const same = [...(group._drafts || [])].filter(([, d]) => d.name === evt.name);
    const hit = same.find(([, d]) => d.path === path) || same[0];
    if (!hit) return null;
    clearInterval(hit[1].timer);
    group._drafts.delete(hit[0]);
    return hit[1];
  }
  // Drafts whose call never started: the turn ended, or the model moved on.
  function dropToolDrafts(stack) {
    const group = stack?.querySelector(".tcard");
    if (!group?._drafts?.size) return;
    group._drafts.forEach(d => clearInterval(d.timer));
    group._drafts.clear();
    if (group.querySelector(".tcard-row")) tcardSync(group);
    else group.remove();
  }
  function tflowBuildDiffHtml(args, res) {
    const blocks = [];
    const pairs = [];
    if (Array.isArray(args?.edits) && args.edits.length) {
      args.edits.slice(0, 6).forEach(e => pairs.push([e.old_text ?? e.old_string ?? e.target ?? "", e.new_text ?? e.new_string ?? e.replacement ?? ""]));
    } else if (typeof args?.old_string === "string" || typeof args?.new_string === "string" || typeof args?.target === "string") {
      pairs.push([args.old_string ?? args.target ?? "", args.new_string ?? args.replacement ?? ""]);
    }
    if (pairs.length) {
      const lines = [];
      for (const [before, after] of pairs) {
        String(before).split(/\r?\n/).slice(0, 28).forEach(s => {
          if (before !== "") lines.push({ t: "del", s });
        });
        String(after).split(/\r?\n/).slice(0, 28).forEach(s => {
          if (after !== "") lines.push({ t: "add", s });
        });
      }
      if (lines.length) {
        blocks.push(`<div class="tflow-diff">${lines.slice(0, 48).map(l =>
          `<div class="tflow-dl tflow-dl-${l.t}"><span class="tflow-ds">${l.t === "add" ? "+" : "−"}</span><span class="tflow-dt">${esc(l.s)}</span></div>`
        ).join("")}</div>`);
      }
    } else if (typeof args?.content === "string" && args.content.trim()) {
      const preview = args.content.split(/\r?\n/).slice(0, 28);
      blocks.push(`<div class="tflow-diff">${preview.map(s =>
        `<div class="tflow-dl tflow-dl-add"><span class="tflow-ds">+</span><span class="tflow-dt">${esc(s)}</span></div>`
      ).join("")}${args.content.split(/\r?\n/).length > 28 ? `<div class="tflow-dl tflow-dl-more">… ${args.content.split(/\r?\n/).length - 28} more lines</div>` : ""}</div>`);
    }
    if (res && toolResultFailed(res)) {
      blocks.push(`<div class="tflow-out is-err">${esc(tcardErrorText(res))}</div>`);
    } else if (res?.code_check?.status === "issues_found" && res.code_check.details) {
      blocks.push(`<div class="tflow-out">${esc(res.code_check.details)}</div>`);
    }
    return blocks.join("");
  }
  function tflowCmdSummary(name, res, isErr) {
    if (!res) return "";
    if (name === "run_tests") {
      const summary = res.result || res.details || {};
      if (typeof summary.summary === "string" && summary.summary.trim()) return summary.summary.trim().slice(0, 36);
      return summary.passed ? "passed" : "failed";
    }
    const out = String(res.stdout || res.output || "");
    const passMatch = out.match(/(\d+\s+passed(?:\s*,\s*\d+\s+failed)?)/i);
    if (passMatch) return passMatch[1];
    const failMatch = out.match(/(\d+\s+failed)/i);
    if (failMatch) return failMatch[1];
    const code = res.exit_code ?? res.exit ?? res.returncode;
    if (isErr) return code != null && code !== 0 ? `exit ${code}` : "failed";
    return code === 0 ? "ok" : "done";
  }
  function tflowCmdDetailHtml(args, res, isErr) {
    const raw = isErr
      ? tcardErrorText(res)
      : String(res?.stdout || res?.output || res?.result?.stdout || res?.stderr || "").trim();
    if (!raw) {
      const cmd = String(args?.command || args?.cmd || "").trim();
      return cmd ? `<div class="tflow-out">${esc(cmd)}</div>` : "";
    }
    const lines = raw.replace(/\r\n?/g, "\n").split("\n");
    const clipped = lines.slice(0, 24).join("\n") + (lines.length > 24 ? `\n… (${lines.length - 24} more lines)` : "");
    return `<div class="tflow-out${isErr ? " is-err" : ""}">${esc(clipped.slice(0, 2200))}</div>`;
  }
  function tflowTickSummary(el, text, shimmer, isCmd) {
    if (!el) return;
    const cur = el.querySelector(":scope > .tflow-sum-line:not(.out)");
    if (cur && cur.dataset.raw === text) {
      const txt = cur.firstElementChild;
      if (txt) {
        txt.classList.toggle("tflow-shimmer", !!shimmer);
        txt.classList.toggle("is-cmd", !!isCmd);
      }
      return;
    }
    const next = document.createElement("span");
    next.className = "tflow-sum-line";
    next.dataset.raw = text;
    const txt = document.createElement("span");
    txt.className = `tflow-sum-txt${shimmer ? " tflow-shimmer" : ""}${isCmd ? " is-cmd" : ""}`;
    txt.textContent = text;
    txt.title = text;
    next.appendChild(txt);
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (cur && !reduced) {
      cur.classList.add("out");
      setTimeout(() => cur.remove(), 220);
      next.classList.add("in");
    } else {
      el.textContent = "";
    }
    el.appendChild(next);
  }
  function tflowActiveRowCopy(row) {
    const name = row?.dataset?.name || "";
    if (TFLOW_CMD_TOOLS.has(name)) {
      const args = row._args || {};
      const rawCmd = String(args.command || args.cmd || "").trim().replace(/\s+/g, " ");
      const displayCmd = rawCmd || (name === "run_tests" ? "Running project tests…" : (row.querySelector(".tcard-label")?.textContent || "Running command…"));
      return { text: displayCmd, isCmd: true };
    }
    return { text: row?.querySelector(".tcard-label")?.textContent || "Working…", isCmd: false };
  }
  function tflowExploreHeadline(exploreRows, live) {
    const running = exploreRows.filter(r => r.classList.contains("running"));
    if (live && running.length) {
      const copy = tflowActiveRowCopy(running[running.length - 1]);
      return { text: copy.text, shimmer: true, isCmd: copy.isCmd };
    }
    const mcpServers = [];
    const seenMcp = new Set();
    let localReads = 0;
    let cmdCount = 0;
    let editCount = 0;
    let otherCount = 0;
    exploreRows.forEach(r => {
      const n = r.dataset.name || "";
      const cnt = Number(r.dataset.count) || 1;
      const m = /^mcp_([^_]+)_/.exec(n);
      if (m) {
        const s = m[1].toLowerCase();
        if (!seenMcp.has(s)) {
          seenMcp.add(s);
          mcpServers.push(typeof mcpDisplayName === "function" ? mcpDisplayName(m[1]) : m[1]);
        }
      } else if (TFLOW_CMD_TOOLS.has(n)) {
        cmdCount += cnt;
      } else if (TFLOW_EDIT_TOOLS.has(n)) {
        editCount += cnt;
      } else if (/^(read_|list_directory|grep_files|find_|project_map|git_(status|log|diff|show|remote)|remote_(read|list))/.test(n)) {
        localReads += cnt;
      } else {
        otherCount += cnt;
      }
    });
    const parts = [];
    if (mcpServers.length) {
      const shown = mcpServers.slice(0, 3).join(", ");
      parts.push(`Checked ${shown}${mcpServers.length > 3 ? ` +${mcpServers.length - 3}` : ""}`);
    }
    if (localReads > 0) {
      parts.push(parts.length
        ? `${localReads} local ${localReads === 1 ? "file" : "files"}`
        : `Explored ${localReads} local ${localReads === 1 ? "file" : "files"}`);
    }
    if (cmdCount > 0) {
      parts.push(`${parts.length ? "ran" : "Ran"} ${cmdCount} ${cmdCount === 1 ? "command" : "commands"}`);
    }
    if (editCount > 0) parts.push(`${editCount} earlier ${editCount === 1 ? "edit" : "edits"}`);
    if (otherCount > 0) {
      parts.push(parts.length
        ? `${otherCount} more`
        : `Used ${otherCount} ${otherCount === 1 ? "tool" : "tools"}`);
    }
    if (!parts.length) {
      const total = exploreRows.reduce((s, r) => s + (Number(r.dataset.count) || 1), 0);
      return { text: `Checked ${total} step${total === 1 ? "" : "s"}`, shimmer: false, isCmd: false };
    }
    const failed = exploreRows.filter(r => r.classList.contains("err")).length;
    if (failed) parts.push(`${failed} failed`);
    return { text: parts.join(" · "), shimmer: false, isCmd: false };
  }
  function tcardSyncFlow(group, rows, searchOnly, live) {
    const flowHost = group.querySelector(":scope > .tcard-flow");
    if (!flowHost) return;
    const drafts = [...(group._drafts?.values() || [])];
    if (searchOnly || (!rows.length && !drafts.length)) {
      group.dataset.flowActive = "0";
      group.dataset.flowExplore = "1";
      group._flowActiveRow = null;
      rows.forEach(r => r.classList.remove("tcard-row-promoted"));
      flowHost.innerHTML = "";
      return;
    }
    const existingByRow = new Map();
    const onScreen = () => [...flowHost.children].filter(el => !el._leaving);
    onScreen().forEach(el => {
      if (el._srcRow) existingByRow.set(el._srcRow, el);
    });
    const exploreRows = [];
    const prominentRows = [];
    // A rewrite of the file just written continues that row (startToolActivity
    // folds the two), so its draft doesn't take a line of its own.
    const lastRow = rows[rows.length - 1];
    const rewrite = drafts.length && tcardFoldsInto(lastRow, drafts[0].name, drafts[0].path) ? drafts[0] : null;
    const newDrafts = (rewrite ? drafts.slice(1) : drafts).slice(-TFLOW_SHOWN);
    const editRows = rows.filter(r => tflowKind(r.dataset.name || "") === "edit");
    const shownEdits = new Set(editRows.slice(Math.max(0, editRows.length - (TFLOW_SHOWN - newDrafts.length))));
    rows.forEach(r => {
      const kind = tflowKind(r.dataset.name || "");
      // File edits stay promoted as persistent clickable diff rows; searches,
      // reads, MCP lookups, and shell commands animate smoothly in place on the
      // single .tcard-head ticker line so the plan card never jumps in height.
      // Only the newest few, and any older one the user has open.
      const promoted = kind === "edit"
        && (shownEdits.has(r) || !!existingByRow.get(r)?.classList.contains("open"));
      r.classList.toggle("tcard-row-promoted", promoted);
      if (promoted) prominentRows.push({ row: r, kind, draft: r === lastRow ? rewrite : null });
      else exploreRows.push(r);
    });
    newDrafts.forEach(draft => prominentRows.push({ row: draft, kind: "edit", draft }));
    const headComes = group.dataset.flowExplore === "0" && exploreRows.length > 0;
    group.dataset.flowActive = "1";
    group.dataset.flowExplore = exploreRows.length > 0 ? "1" : "0";
    // The first step that isn't a file brings the line above the files.
    if (headComes && live) window.Acc.steady?.open(group.querySelector(":scope > .tcard-head"));

    // Sync desktop animated ticker head: active tool/command while running,
    // stacked medallions + grouped summary ("... · ran N commands") when settled.
    const flowIcons = group.querySelector(".tcard-flow-icons");
    const flowSummary = group.querySelector(".tcard-flow-summary");
    const flowRun = group.querySelector(".tcard-flow-run");
    const runningExplore = exploreRows.filter(r => r.classList.contains("running"));
    const activeRow = (live && runningExplore.length) ? runningExplore[runningExplore.length - 1] : null;
    group._flowActiveRow = activeRow;
    // A step over in an instant isn't announced: the line goes from one summary to the
    // next, without flashing the step's own name in between.
    const age = activeRow ? Date.now() - Number(activeRow.dataset.t0 || 0) : TFLOW_NAME_AFTER;
    const tooNew = age < TFLOW_NAME_AFTER && !!flowSummary?.childElementCount;
    clearTimeout(group._flowNameTimer);
    if (tooNew) group._flowNameTimer = setTimeout(() => { if (group.isConnected) tcardSync(group); }, TFLOW_NAME_AFTER - age + 5);

    if (exploreRows.length > 0 && !tooNew) {
      let sliced;
      if (activeRow) {
        // Show the currently executing tool's own icon (search / MCP / >_).
        sliced = [activeRow.dataset.name || ""];
      } else {
        const seen = new Set();
        const iconNames = [];
        // Prefer MCP brand logos first, then command icon, then local/other icons.
        exploreRows.forEach(r => {
          if (!/^mcp_/.test(r.dataset.name || "")) return;
          const k = tcardIconKey(r.dataset.name);
          if (!seen.has(k)) { seen.add(k); iconNames.push(r.dataset.name); }
        });
        exploreRows.forEach(r => {
          if (!TFLOW_CMD_TOOLS.has(r.dataset.name || "")) return;
          const k = tcardIconKey(r.dataset.name);
          if (!seen.has(k)) { seen.add(k); iconNames.push(r.dataset.name); }
        });
        exploreRows.forEach(r => {
          const k = tcardIconKey(r.dataset.name);
          if (!seen.has(k)) { seen.add(k); iconNames.push(r.dataset.name); }
        });
        sliced = iconNames.slice(0, TCARD_HEAD_ICONS);
      }
      const fSig = sliced.join(",");
      if (flowIcons && flowIcons.dataset.sig !== fSig) {
        const changed = !!flowIcons.dataset.sig;
        flowIcons.dataset.sig = fSig;
        flowIcons.innerHTML = sliced.length
          ? sliced.map(tcardIconHtml).join("")
          : `<span class="tcard-ico" data-cat="read">${TFLOW_GLYPH.search}</span>`;
        if (changed && !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) {
          flowIcons.classList.remove("is-shifting");
          void flowIcons.offsetWidth;
          flowIcons.classList.add("is-shifting");
        }
      }
      if (flowSummary) {
        const hl = tflowExploreHeadline(exploreRows, live);
        tflowTickSummary(flowSummary, hl.text, hl.shimmer, hl.isCmd);
      }
      if (flowRun) {
        if (activeRow) {
          const activeKind = TFLOW_CMD_TOOLS.has(activeRow.dataset.name || "") ? "cmd" : "explore";
          tflowSyncRunningMeta(flowRun, activeRow, activeKind);
        } else if (flowRun.childNodes.length) {
          flowRun.innerHTML = "";
        }
      }
    } else if (!tooNew && flowRun && flowRun.childNodes.length) {
      flowRun.innerHTML = "";
    }

    // Reconcile standalone prominent rows by source row so open diffs never flicker
    // when a completed command folds out into the grouped tools summary above.
    const kept = new Set();
    prominentRows.forEach(({ row, kind, draft }, idx) => {
      const name = draft?.name || row.dataset.name || "";
      const args = (!draft && row._args) || {};
      const res = draft ? undefined : row._result;
      const st = draft ? "running" : tcardRowState(row);
      const isRun = st === "running" || st === "waiting";
      const isErr = st === "err";

      let item = existingByRow.get(row);
      if (!item) {
        item = document.createElement("div");
        item.className = "tflow-item";
        item._srcRow = row;
        item.innerHTML = `
          <button type="button" class="tflow-line" aria-expanded="false">
            <span class="tflow-ico" aria-hidden="true"></span>
            <span class="tflow-text"><span class="tflow-verb"></span><span class="tflow-target"></span></span>
            <span class="tflow-meta" aria-live="off"></span>
            <i class="ph ph-caret-right tflow-chev" aria-hidden="true"></i>
          </button>
          <div class="tflow-detail" hidden></div>`;
        item.querySelector(".tflow-line").addEventListener("click", () => {
          const willOpen = !item.classList.contains("open");
          item.classList.toggle("open", willOpen);
          item.querySelector(".tflow-line").setAttribute("aria-expanded", String(willOpen));
          const det = item.querySelector(".tflow-detail");
          if (willOpen) {
            const k = item.dataset.kind;
            const r = item._srcRow;
            const html = !r._args ? "" : k === "edit"
              ? tflowBuildDiffHtml(r._args, r._result)
              : tflowCmdDetailHtml(r._args, r._result, tcardRowState(r) === "err");
            det.innerHTML = html || `<div class="tflow-empty">${r._args ? "No extra details captured." : "Still being written."}</div>`;
          }
          det.hidden = !willOpen;
          // Closing an older row the user had open folds it into the grouped tools.
          if (!willOpen && item._srcRow?.classList && !item._srcRow.classList.contains("running")) {
            tcardSync(group);
          }
        });
      }
      kept.add(item);
      const curAtIdx = onScreen()[idx];
      if (curAtIdx !== item) flowHost.insertBefore(item, curAtIdx || null);
      item.dataset.kind = kind;
      item.dataset.state = st;

      const icoEl = item.querySelector(".tflow-ico");
      const textEl = item.querySelector(".tflow-text");
      const verbEl = item.querySelector(".tflow-verb");
      const targetEl = item.querySelector(".tflow-target");
      const metaEl = item.querySelector(".tflow-meta");

      if (kind === "edit") {
        icoEl.innerHTML = name === "delete_file" ? TFLOW_GLYPH.del : TFLOW_GLYPH.edit;
        verbEl.textContent = tflowEditVerb(name, isRun);
        verbEl.dataset.wide = tflowEditVerb(name, true);
        verbEl.hidden = false;
        const p = draft?.path || res?.path || args.path || row.dataset?.path || "";
        targetEl.textContent = shortPath(p) || "file";
        targetEl.title = p;
        // Of several files written in one go, the sweep marks the one arriving now.
        textEl.classList.toggle("tflow-shimmer", draft ? draft === drafts[drafts.length - 1] : isRun);
        if (draft) {
          if (draft.target <= 0) { metaEl.textContent = ""; draft.countEl = null; }
          else if (!draft.countEl || draft.countEl.parentNode !== metaEl) {
            metaEl.innerHTML = `<span class="tc-add">+${draft.shown}</span>`;
            draft.countEl = metaEl.firstElementChild;
          }
        } else if (isRun && row._written > 0 && row.dataset.waiting !== "true"
            && Date.now() - Number(row.dataset.t0) < 900) {
          // Saving takes a moment: keep the count until the result replaces it.
          metaEl.innerHTML = `<span class="tc-add">+${row._written}</span>`;
        } else if (isRun) {
          tflowSyncRunningMeta(metaEl, row, "edit");
        } else if (isErr) {
          metaEl.innerHTML = `<span class="tc-del">failed</span>`;
        } else if (Number.isFinite(res?.added) || Number.isFinite(res?.deleted)) {
          metaEl.innerHTML = `<span class="tc-add">+${res.added || 0}</span> <span class="tc-del">−${res.deleted || 0}</span>`;
        } else {
          const cnt = Number(row.dataset.count) || 1;
          metaEl.textContent = cnt > 1 ? `×${cnt}` : "";
        }
      } else {
        icoEl.innerHTML = TFLOW_GLYPH.cmd;
        verbEl.textContent = "";
        verbEl.hidden = true;
        const rawCmd = String(args.command || args.cmd || "").trim().replace(/\s+/g, " ");
        const displayCmd = rawCmd || (name === "run_tests" ? "Run project tests" : (row.querySelector(".tcard-label")?.textContent || "Command"));
        targetEl.textContent = displayCmd;
        targetEl.title = rawCmd || displayCmd;
        textEl.classList.toggle("tflow-shimmer", isRun);
        if (isRun) {
          tflowSyncRunningMeta(metaEl, row, "cmd");
        } else {
          const sum = tflowCmdSummary(name, res, isErr);
          const durMs = Number(row.dataset.totalMs) || 0;
          const durTxt = durMs >= 2000 ? `<span class="tflow-done-dur">${tflowFormatTimer(durMs)}</span>` : "";
          metaEl.innerHTML = `${durTxt}${sum ? `<span class="${isErr ? "tc-del" : "tc-add"}">${esc(sum)}</span>` : ""}`;
        }
      }
      if (item.classList.contains("open")) {
        const det = item.querySelector(".tflow-detail");
        const html = kind === "edit"
          ? tflowBuildDiffHtml(args, res)
          : tflowCmdDetailHtml(args, res, isErr);
        if (det && html) det.innerHTML = html;
      }
    });
    // A row that goes into the line above closes while the newest one opens.
    onScreen().forEach(el => {
      if (kept.has(el)) return;
      if (!live || !window.Acc.steady) { el.remove(); return; }
      el._leaving = true;
      el.inert = true;
      window.Acc.steady.close(el, () => el.remove());
    });
  }
  function tcardRowState(row) {
    if (row.classList.contains("running")) return row.dataset.waiting === "true" ? "waiting" : "running";
    for (const s of ["err", "stopped", "unchecked"]) if (row.classList.contains(s)) return s;
    return "done";
  }
  function tcardDuration(ms) {
    return ms < 1000 ? `${Math.max(1, Math.round(ms))}ms` : `${(ms / 1000).toFixed(1)}s`;
  }

  // One countable fact about a result for the row's right edge ("4 results",
  // "+12 −3", "exit 1"); empty when nothing countable came back.
  function tcardResultFact(res) {
    if (!res || typeof res !== "object") return "";
    const n = (v, one, many) => `${v} ${v === 1 ? one : many}`;
    if (Array.isArray(res.results)) return n(res.results.length, "result", "results");
    if (Array.isArray(res.entries)) return n(res.entries.length, "item", "items");
    if (Array.isArray(res.rows)) return n(res.rows.length, "row", "rows");
    if (Number.isFinite(res.match_count)) return n(res.match_count, "match", "matches");
    if (Number.isFinite(res.added) || Number.isFinite(res.deleted)) return `+${res.added || 0} −${res.deleted || 0}`;
    const exit = res.exit_code ?? res.exit ?? res.returncode;
    if (exit !== undefined && exit !== null && exit !== "") return `exit ${exit}`;
    return "";
  }

  // The row's right edge as HTML: a leading "+12 −3" in the diff colors.
  function tcardMetaHtml(text) {
    return esc(text).replace(/^\+(\d+) −(\d+)/, '<span class="tc-add">+$1</span> <span class="tc-del">−$2</span>');
  }

  // The failure text for an opened row, with its line breaks kept and the
  // shell's boilerplate dropped so the actual message leads: PowerShell's
  // "At line:1 char:1", the echoed "+ command" and "~~~~" underline, and the
  // CategoryInfo / FullyQualifiedErrorId records.
  const TCARD_ERROR_NOISE = /^\s*(?:At (?:line:\d+ char:\d+|[^\n]*:\d+ char:\d+)|\+\s*~+\s*$|~+\s*$|\+\s*(?:CategoryInfo|FullyQualifiedErrorId)\b|(?:CategoryInfo|FullyQualifiedErrorId)\s*:)/;
  function tcardErrorText(res) {
    const raw = toolFailureRaw(res);
    if (raw == null || typeof raw !== "string") return toolFailureDetail(res);
    const lines = raw.replace(/\r\n?/g, "\n").split("\n");
    const kept = [];
    let echo = false;
    for (const line of lines) {
      // "At line:1 char:1" is followed by "+ <the command>" lines; skip them too.
      if (/^\s*At (?:line:\d+|[^\n]*:\d+) char:\d+/.test(line)) { echo = true; continue; }
      if (echo && /^\s*\+/.test(line)) continue;
      echo = false;
      if (TCARD_ERROR_NOISE.test(line)) continue;
      if (!line.trim() && (!kept.length || !kept[kept.length - 1].trim())) continue;
      kept.push(line.replace(/\s+$/, ""));
    }
    while (kept.length && !kept[kept.length - 1].trim()) kept.pop();
    const text = kept.slice(0, 14).join("\n") + (kept.length > 14 ? "\n…" : "");
    return (text || raw.trim()).slice(0, 1400);
  }

  // The opened row: what was asked (arguments) and what came back. Built on
  // open, so a long turn doesn't carry hidden markup for every call.
  function tcardDetailHtml(row) {
    const parts = [];
    const args = row._args && typeof row._args === "object" ? row._args : {};
    const keys = Object.keys(args).slice(0, 8);
    if (keys.length) {
      parts.push(`<dl class="tcard-kv">${keys.map(k => {
        let v = args[k];
        if (typeof v === "string" && v.includes("\n")) v = `${v.split("\n").length} lines`;
        else if (typeof v !== "string") { try { v = JSON.stringify(v); } catch { v = String(v); } }
        v = String(v ?? "");
        return `<dt>${esc(k)}</dt><dd>${esc(v.length > 220 ? `${v.slice(0, 220)}…` : v)}</dd>`;
      }).join("")}</dl>`);
    }
    const res = row._result;
    if (res !== undefined) {
      if (toolResultFailed(res)) parts.push(`<pre class="tcard-note err">${esc(tcardErrorText(res))}</pre>`);
      else if (row.dataset.name === "web_search" && res?.results?.length) parts.push(renderWebSearchChips(res.results));
      else if (TFLOW_CMD_TOOLS.has(row.dataset.name || "")) {
        const out = String(res?.stdout || res?.output || res?.result?.stdout || res?.stderr || "").trim();
        if (out) {
          const lines = out.replace(/\r\n?/g, "\n").split("\n");
          const clipped = lines.slice(0, 20).join("\n") + (lines.length > 20 ? `\n… (${lines.length - 20} more lines)` : "");
          parts.push(`<pre class="tcard-pre">${esc(clipped.slice(0, 1800))}</pre>`);
        }
      }
      if (res?.code_check?.status === "issues_found" && res.code_check.details) {
        parts.push(`<pre class="tcard-pre">${esc(res.code_check.details)}</pre>`);
      }
      if (row.classList.contains("unchecked") && res?.reason) parts.push(`<p class="tcard-note">${esc(res.reason)}</p>`);
    }
    parts.push(`<p class="tcard-where">${esc(row.dataset.targetLabel || "")}<code>${esc(row.dataset.name || "tool")}</code></p>`);
    return parts.join("");
  }
  function tcardToggleRow(row, open = !row.classList.contains("open")) {
    const more = row.querySelector(".tcard-more");
    const line = row.querySelector(".tcard-line");
    if (!more || !line) return;
    if (open) more.innerHTML = tcardDetailHtml(row);
    more.hidden = !open;
    row.classList.toggle("open", open);
    line.setAttribute("aria-expanded", String(open));
    // Bring opened details into the list's view without scrolling the chat.
    const list = row.closest(".tcard-list");
    if (open && list) {
      const over = row.offsetTop + row.offsetHeight - (list.scrollTop + list.clientHeight) + 6;
      if (over > 0) list.scrollTop += Math.min(over, row.offsetTop - list.scrollTop);
    }
  }

  // Keep the newest row in view while the list is pinned to the bottom; a
  // reader who scrolled up to look at history is left where they are.
  function tcardFollow(list, force = false) {
    if (!list || !(force || list._stick !== false)) return;
    list.scrollTop = list.scrollHeight;
    list._stick = true;
  }

  // Head title: a ticker. A new line slides up and the old one leaves, so a
  // stream of actions reads as one line updating rather than text jumping.
  function tcardTick(group, text, shimmer) {
    const title = group.querySelector(".tcard-title");
    if (!title) return;
    const cur = title.querySelector(".tcard-tick:not(.out)");
    if (cur && cur.textContent === text) {
      cur.firstElementChild?.classList.toggle("shimmer", !!shimmer);
      return;
    }
    const next = document.createElement("span");
    next.className = "tcard-tick";
    next.innerHTML = `<span class="${shimmer ? "shimmer" : ""}">${esc(text)}</span>`;
    if (cur && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      cur.classList.add("out");
      setTimeout(() => cur.remove(), 260);
      next.classList.add("in");
    } else {
      title.textContent = "";
    }
    title.appendChild(next);
  }

  function tcardPaintRow(row) {
    const st = tcardRowState(row);
    if (row.dataset.state === st) return;
    row.dataset.state = st;
    const slot = row.querySelector(":scope > .tcard-line > .tcard-state");
    if (slot) slot.innerHTML = TCARD_STATE_SVG[st];
  }

  // Web search alone: when every call in a card is a web search, the card
  // reads as a small tree: "Ran 3 searches", a row per query with its result
  // count and a Sources row of favicons (which opens the result chips), X and
  // Reddit searches named as such, and "Working Ns" while the model writes.
  const TCARD_SEARCH_SITES = [
    { re: /\bsite:(?:www\.)?(?:x|twitter)\.com\b/i, name: "X", key: "x", icon: "ph-x-logo", unit: "post" },
    { re: /\bsite:(?:www\.|old\.)?reddit\.com\b|^\s*r\/\w+/i, name: "Reddit", key: "reddit", icon: "ph-reddit-logo", unit: "thread" },
  ];
  function tcardDecorateSearch(row) {
    const query = String(row._args?.query || "").trim();
    const site = TCARD_SEARCH_SITES.find(s => s.re.test(query)) || null;
    const shown = (site ? query.replace(/\s*\bsite:\S+/gi, "").trim() : query) || query;
    const results = Array.isArray(row._result?.results) ? row._result.results : null;
    const running = row.classList.contains("running");
    const failed = row.classList.contains("err");
    const sig = `${running ? "r" : failed ? "e" : "d"}|${results ? results.length : "-"}|${query}`;
    if (row.dataset.searchSig === sig) return;
    row.dataset.searchSig = sig;
    const line = row.querySelector(":scope > .tcard-line");
    const icon = line?.querySelector(":scope > .tcard-ico");
    if (icon) icon.outerHTML = `<span class="tcard-ico tcard-search-ico" data-site="${site ? site.key : "web"}">`
      + `<i class="ph ${site ? site.icon : "ph-lightbulb"}" aria-hidden="true"></i></span>`;
    row.querySelector(":scope > .tcard-sources")?.remove();
    if (failed || !query) return;
    const label = line?.querySelector(":scope > .tcard-label");
    if (label) label.innerHTML = site
      ? `${running ? "Searching" : "Searched"} ${site.name} for <code>${esc(shown)}</code>`
      : `${running ? "Searching for" : "Searched for"} ${esc(shown)}`;
    const meta = line?.querySelector(":scope > .tcard-meta");
    if (meta && results) {
      const unit = site ? site.unit : "result";
      meta.textContent = `${results.length} ${unit}${results.length === 1 ? "" : "s"}`;
    }
    if (!results?.length) return;
    const hosts = [...new Set(results.map(r => {
      try { return new URL(r.url).hostname.replace(/^www\./, ""); } catch { return ""; }
    }).filter(Boolean))].slice(0, 5);
    const favs = hosts.map(host => `<span class="tcard-fav" title="${esc(host)}">${TOOL_SVG.globe}`
      + (state.settings.offline_active ? "" : `<img src="https://icons.duckduckgo.com/ip3/${esc(host)}.ico" alt="" loading="lazy" onerror="this.remove()">`)
      + `</span>`).join("");
    line.insertAdjacentHTML("afterend", `<button type="button" class="tcard-sources" aria-label="Show the sources">`
      + `<span>Sources</span><span class="tcard-favs">${favs}</span><i class="ph ph-caret-down" aria-hidden="true"></i></button>`);
  }
  function tcardSearchWorking(group, show) {
    let working = group.querySelector(".tcard-working");
    if (!show) { working?.remove(); return; }
    if (!working) {
      working = document.createElement("div");
      working.className = "tcard-working";
      working.innerHTML = `<i class="ph ph-sparkle" aria-hidden="true"></i><span class="shimmer">Working</span><span class="tcard-working-time"></span>`;
      group.querySelector(".tcard-list")?.appendChild(working);
    }
    const secs = group._t0 ? (Date.now() - group._t0) / 1000 : 0;
    working.querySelector(".tcard-working-time").textContent = `${secs.toFixed(1)}s`;
  }

  function tcardSync(group) {
    if (!group) return;
    const head = group.querySelector(".tcard-head");
    const rows = [...group.querySelectorAll(".tcard-row")];
    rows.forEach(tcardPaintRow);
    const live = group.classList.contains("live-activity");
    const open = !group.classList.contains("collapsed");
    const running = rows.filter(r => r.classList.contains("running"));
    const waiting = running.some(r => r.dataset.waiting === "true");
    const failed = rows.filter(r => r.classList.contains("err")).length;
    const calls = rows.reduce((sum, r) => sum + (Number(r.dataset.count) || 1), 0);
    const latest = running[running.length - 1] || rows[rows.length - 1];
    const searchOnly = rows.length > 0 && !group._drafts?.size && rows.every(r => r.dataset.name === "web_search");
    group.classList.toggle("search-only", searchOnly);
    if (searchOnly) {
      rows.forEach(tcardDecorateSearch);
      // The tree is the point, so a live search card opens once by itself.
      if (live && !group.dataset.searchOpened) {
        group.dataset.searchOpened = "1";
        if (!open) { tcardSetOpen(group, true); return; }
      }
    }
    tcardSearchWorking(group, searchOnly && live && !running.length);
    // Collapsed while live, the head IS the latest row: its icon, label,
    // fact and status. Otherwise it summarises with the tools' icons.
    const single = live && !open;
    // One icon per distinct glyph, keeping the first tool name that drew it
    // so the icon gets that tool's tint.
    let names;
    if (single) {
      names = [latest ? latest.dataset.name : ""];
    } else {
      const seen = new Set();
      names = [];
      rows.forEach(r => {
        const k = tcardIconKey(r.dataset.name);
        if (!seen.has(k)) { seen.add(k); names.push(r.dataset.name); }
      });
      names = names.slice(-TCARD_HEAD_ICONS);
    }
    const icons = group.querySelector(".tcard-icons");
    const iconSig = `${single ? 1 : 0}|${names.join(",")}`;
    if (icons && icons.dataset.sig !== iconSig) {
      icons.dataset.sig = iconSig;
      icons.classList.toggle("stack", !single);
      icons.innerHTML = names.map(tcardIconHtml).join("");
    }
    const meta = head.querySelector(".tcard-meta");
    let state = "";
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    if (single) {
      const label = latest?.querySelector(".tcard-label")?.textContent || "Working…";
      tcardTick(group, label, !!latest?.classList.contains("running"));
      meta.innerHTML = running.length > 1 ? `${running.length} in parallel`
        : latest?.querySelector(".tcard-meta")?.innerHTML || "";
      state = latest ? tcardRowState(latest) : "running";
    } else if (live) {
      tcardTick(group, waiting ? "Waiting for approval" : searchOnly ? "Searching the web" : `Using ${plural(calls, "tool")}`, false);
      meta.textContent = running.length > 1 ? `${running.length} in parallel` : "";
      state = waiting ? "waiting" : running.length ? "running" : "";
    } else {
      const used = searchOnly ? `Ran ${calls} search${calls === 1 ? "" : "es"}` : `Used ${plural(calls, "tool")}`;
      tcardTick(group, `${used}${failed ? ` · ${failed} failed` : ""}`, false);
      meta.textContent = group._t0 && group._t1 ? tcardDuration(group._t1 - group._t0) : "";
      state = failed ? "err" : "";
    }
    const slot = head.querySelector(".tcard-state");
    if (slot && slot.dataset.state !== state) {
      slot.dataset.state = state;
      slot.innerHTML = state ? TCARD_STATE_SVG[state] : "";
    }
    group.classList.toggle("has-err", failed > 0);
    const dropped = Number(group.closest(".bubble-row")?.dataset.dropped || 0);
    head.title = dropped > 0 ? `${dropped} older messages were trimmed from context this turn` : "";
    tcardSyncFlow(group, rows, searchOnly, live);
  }

  // Running rows show how long they have been going, so a long command reads
  // as alive rather than stuck, and say when it has printed nothing for a
  // minute or more (a buffered or wedged process looks exactly like that).
  // One ticker per card, stopped once nothing in it is running.
  const TCARD_QUIET_MS = 60000;
  function tcardClock(ms) {
    const sec = Math.floor(ms / 1000);
    return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
  }
  function tcardTickRunning(group) {
    const now = Date.now();
    let live = 0;
    group.querySelectorAll(".tcard-row.running").forEach(row => {
      const meta = row.querySelector(".tcard-meta");
      if (!meta) return;
      live++;
      const elapsed = now - (Number(row.dataset.t0) || now);
      if (row.dataset.waiting === "true" || elapsed < 2000) { meta.textContent = ""; return; }
      let text = tcardClock(elapsed);
      const lastOut = Number(row.dataset.lastOut) || 0;
      const quiet = now - (lastOut || Number(row.dataset.t0) || now);
      if (isCommandTool(row.dataset.name) && quiet >= TCARD_QUIET_MS) {
        text += lastOut ? ` · no output for ${tcardClock(quiet)}` : " · no output yet";
      }
      meta.textContent = text;
    });
    // Also update live desktop Flow timers in place without resetting the spinner SVG.
    if (group._flowActiveRow && group._flowActiveRow.classList.contains("running")) {
      const flowRun = group.querySelector(".tcard-flow-run");
      const activeKind = TFLOW_CMD_TOOLS.has(group._flowActiveRow.dataset.name || "") ? "cmd" : "explore";
      if (flowRun) tflowSyncRunningMeta(flowRun, group._flowActiveRow, activeKind);
    }
    group.querySelectorAll(":scope > .tcard-flow > .tflow-item").forEach(item => {
      if (item.dataset.state !== "running" && item.dataset.state !== "waiting") return;
      if (item._srcRow?.classList?.contains("running")) tflowSyncRunningMeta(item.querySelector(".tflow-meta"), item._srcRow, item.dataset.kind);
    });
    return live;
  }
  function tcardStartTimer(group) {
    if (!group || group._timer) return;
    group._timer = setInterval(() => {
      const searching = group.classList.contains("search-only") && group.classList.contains("live-activity");
      if (!group.isConnected || (!tcardTickRunning(group) && !searching)) {
        clearInterval(group._timer);
        group._timer = 0;
      }
      tcardSync(group);
    }, 1000);
  }

  function tcardSetOpen(group, open) {
    if (!group) return;
    group.classList.toggle("collapsed", !open);
    group.querySelector(".tcard-head")?.setAttribute("aria-expanded", String(open));
    const caret = group.closest(".bubble-col")?.querySelector(".think-container.has-worklog .think-caret");
    if (caret) caret.className = `ph ph-caret-${open ? "down" : "right"} think-caret`;
    tcardSync(group);
    if (open) requestAnimationFrame(() => tcardFollow(group.querySelector(".tcard-list"), true));
  }

  function wireToolCard(group) {
    if (!group || group.dataset.wired === "true") return;
    group.dataset.wired = "true";
    const activate = (e) => {
      const sources = e.target.closest(".tcard-sources");
      if (sources) { tcardToggleRow(sources.closest(".tcard-row")); return; }
      if (e.target.closest("a, button, summary, .tcard-more, .tcard-flow")) return;
      const line = e.target.closest(".tcard-line");
      if (line) { tcardToggleRow(line.closest(".tcard-row")); return; }
      if (e.target.closest(".tcard-head")) tcardSetOpen(group, group.classList.contains("collapsed"));
    };
    group.addEventListener("click", activate);
    group.addEventListener("keydown", (e) => {
      if ((e.key !== "Enter" && e.key !== " ") || !e.target.matches(".tcard-head, .tcard-line")) return;
      e.preventDefault();
      activate(e);
    });
    const list = group.querySelector(".tcard-list");
    list?.addEventListener("scroll", () => {
      list._stick = list.scrollHeight - list.scrollTop - list.clientHeight < 8;
      list.classList.toggle("scrolled", list.scrollTop > 2);
    }, { passive: true });
  }

  // Called when the agent turn fully ends (chat_end, stream done, or stop).
  // Settles the card into its "Used N tools" line and moves it after the
  // answer bubble.
  function finalizeToolGroup(row) {
    if (!row) return;
    row._activityFinished = true;
    const stack = row.querySelector(".tool-stack");
    const bubble = row.querySelector(".bubble");
    if (!stack || !bubble) return;

    // Clear active cards from revealer deck
    const deck = $("#revealer-deck");
    if (deck) {
      const colHost = bubble.parentNode;
      const railHost = (stack && stack.parentNode && !stack.parentNode.classList?.contains("plan-tool-slot"))
        ? stack.parentNode
        : (colHost || row);
      const railBefore = railHost === stack.parentNode ? stack : bubble;
      // Move red-team cards from the deck back to the chat row!
      const rail = deck.querySelector(".attack-rail");
      if (rail) {
        rail.classList.remove("revealer-card");
        if (railHost && railBefore && railBefore.parentNode === railHost) {
          railHost.insertBefore(rail, railBefore);
        } else {
          row.appendChild(rail);
        }
      }
      const osint = deck.querySelector(".osint-card");
      if (osint) {
        osint.classList.remove("revealer-card");
        if (railHost && railBefore && railBefore.parentNode === railHost) {
          railHost.insertBefore(osint, railBefore);
        } else {
          row.appendChild(osint);
        }
      }
      const secretRail = deck.querySelector(".secret-rail");
      if (secretRail) {
        secretRail.classList.remove("revealer-card");
        if (railHost && railBefore && railBefore.parentNode === railHost) {
          railHost.insertBefore(secretRail, railBefore);
        } else {
          row.appendChild(secretRail);
        }
      }

      deck.querySelectorAll('[data-card-type="writes"], [data-card-type="commands"], [data-card-type="mcp"]').forEach(c => c.remove());
      if (deck.children.length === 0) deck.innerHTML = "";
    }

    dropToolDrafts(stack);
    const group = stack.querySelector(".tcard");
    if (!group) {
      stack.remove();
      return;
    }

    group.classList.remove("live-activity");
    group.classList.add("done");
    tcardSearchWorking(group, false);
    group._t1 = Date.now();
    clearInterval(group._timer);
    group._timer = 0;
    group.querySelectorAll(".tcard-row.running").forEach(line => {
      line.classList.remove("running");
      line.classList.add(row._stopRequested ? "stopped" : "err");
      line.querySelector(".tcard-label")?.classList.remove("shimmer");
      const meta = line.querySelector(".tcard-meta");
      if (meta && !meta.textContent) meta.textContent = "Stopped";
    });

    // Under the call list, the richer file/command/MCP cards for anyone who
    // opens the finished work and wants the details.
    const activities = row._activities || { writes: [], commands: [], mcp: [] };
    let html = "";
    html += buildWritesCardHtml(activities.writes, true);
    html += buildCommandsCardHtml(activities.commands, true);
    html += buildMcpCardHtml(activities.mcp, true);
    const extra = group.querySelector(".tcard-extra");
    if (html && extra) {
      extra.innerHTML = html;
      extra.querySelectorAll(".revealer-card").forEach(card => {
        const head = card.querySelector(".revealer-card-head");
        head?.addEventListener("click", () => card.classList.toggle("collapsed"));
        card.querySelectorAll(".btn-preview-file").forEach(btn => {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const path = btn.dataset.path;
            if (path) {
              const root = state.workspace?.folders?.[0] || "";
              const rel = path.replace(/\\/g, "/").replace(root.replace(/\\/g, "/"), "").replace(/^\//, "");
              previewWorkspaceSource(root, rel, rel);
            }
          });
        });
      });
    }

    tcardSetOpen(group, $("#app")?.dataset.activityDetail === "detailed");
  }

  function ensureToolActivityGroup(stack) {
    if (!stack) return null;
    let group = stack.querySelector(".tcard");
    if (group) return group;
    const open = $("#app")?.dataset.activityDetail === "detailed";
    group = document.createElement("div");
    group.className = `tool-group activity-group tcard live-activity${open ? "" : " collapsed"}`;
    group.innerHTML = `
      <div class="tcard-head" role="button" tabindex="0" aria-expanded="${open}">
        <span class="tcard-icons" aria-hidden="true"></span>
        <span class="tcard-flow-icons" aria-hidden="true"></span>
        <span class="tcard-title" aria-live="polite"></span>
        <span class="tcard-flow-summary" aria-live="polite"></span>
        <span class="tcard-flow-run" aria-hidden="true"></span>
        <span class="tcard-meta"></span>
        <span class="tcard-state"></span>
        <i class="ph ph-caret-down tcard-caret" aria-hidden="true"></i>
        <i class="ph ph-caret-right tcard-flow-chev" aria-hidden="true"></i>
      </div>
      <div class="tcard-body"><div class="tcard-inner">
        <div class="tcard-list" role="log"></div>
        <div class="tcard-extra"></div>
      </div></div>
      <div class="tcard-flow" aria-live="polite"></div>`;
    stack.appendChild(group);
    wireToolCard(group);
    return group;
  }

  function tcardRowHtml(name, label) {
    return `<div class="tcard-line" role="button" tabindex="0" aria-expanded="false">`
      + tcardIconHtml(name)
      + `<span class="tcard-label shimmer">${esc(label)}</span>`
      + `<span class="tcard-meta"></span>`
      + `<span class="tcard-state"></span>`
      + `<i class="ph ph-caret-down tcard-caret" aria-hidden="true"></i></div>`
      + `<div class="tcard-more" hidden></div>`;
  }

  // Whether a call on `path` continues the last row as "×N" instead of getting its own.
  function tcardFoldsInto(prev, name, path) {
    return !!(prev && prev.classList.contains("tcard-row") && prev.classList.contains("done")
      && path && prev.dataset.path === path && prev.dataset.name === (name || "tool"));
  }

  function startToolActivity(stack, toolCards, evt) {
    const group = ensureToolActivityGroup(stack);
    const list = group?.querySelector(".tcard-list");
    if (!group || !list) return null;
    if (!group._t0) group._t0 = Date.now();
    const key = String(evt.call_id || `activity-${(stack._activitySeq = (stack._activitySeq || 0) + 1)}`);
    const existing = toolCards.get(key);
    if (existing) return existing;
    const label = toolLabel(evt.name, evt.arguments);
    // The same tool on the same file right after a clean finish (a rewrite,
    // a re-read) folds into the previous row as "×N" instead of stacking
    // identical lines. Failures always keep their own row.
    const prev = list.lastElementChild;
    const draft = tflowTakeDraft(group, evt);
    if (tcardFoldsInto(prev, evt.name, String(evt.arguments?.path || ""))) {
      const count = (Number(prev.dataset.count) || 1) + 1;
      prev.dataset.count = String(count);
      prev.dataset.callId = String(evt.call_id || "");
      prev.dataset.t0 = String(Date.now());
      prev.classList.remove("done", "has-code-findings");
      prev.classList.add("running");
      prev._args = evt.arguments || {};
      prev._written = draft?.target || 0;
      delete prev._result;
      prev.querySelector(".tcard-meta").textContent = "";
      if (prev.classList.contains("open")) tcardToggleRow(prev, true);
      const prevLabel = prev.querySelector(".tcard-label");
      if (prevLabel) { prevLabel.textContent = label; prevLabel.classList.add("shimmer"); }
      let badge = prev.querySelector(".wb-count");
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "wb-count";
        prevLabel?.after(badge);
      }
      badge.textContent = `×${count}`;
      delete prev.dataset.lastOut;
      toolCards.set(key, prev);
      tcardSync(group);
      tcardStartTimer(group);
      return prev;
    }
    const line = document.createElement("div");
    line.className = "tcard-row running";
    line.dataset.name = evt.name || "tool";
    line.dataset.callId = String(evt.call_id || "");
    line.dataset.path = String(evt.arguments?.path || "");
    line.dataset.t0 = String(Date.now());
    line.dataset.targetLabel = evt.name?.startsWith("mcp_") ? "Connected tool"
      : evt.name?.startsWith("sandbox_") ? "WSL guest"
      : state.executionTarget && state.executionTarget !== "host" ? "Selected remote computer" : "This PC";
    line._args = evt.arguments || {};
    line._written = draft?.target || 0;
    // The draft's line in the flow is this call's from here on.
    const drafted = draft && [...group.querySelectorAll(":scope > .tcard-flow > .tflow-item")].find(el => el._srcRow === draft);
    if (drafted) drafted._srcRow = line;
    line.innerHTML = tcardRowHtml(evt.name, label);
    list.appendChild(line);
    toolCards.set(key, line);
    // Refresh the head now so the parallel count appears with the first of a
    // batch's calls, not only after the first result lands.
    tcardSync(group);
    tcardFollow(list);
    tcardStartTimer(group);
    return line;
  }

  function findToolActivity(stack, toolCards, evt) {
    const callId = String(evt.call_id || "");
    if (callId && toolCards.has(callId)) return toolCards.get(callId);
    return [...(stack?.querySelectorAll(".tcard-row.running") || [])]
      .find(line => !evt.name || line.dataset.name === evt.name) || null;
  }

  function setToolActivityLabel(stack, toolCards, evt, label) {
    const line = findToolActivity(stack, toolCards, evt);
    if (!line) return;
    line.dataset.waiting = String(/waiting.*approval/i.test(label || ""));
    const text = line.querySelector(".tcard-label");
    if (text && label) text.textContent = label;
    tcardSync(line.closest(".tcard"));
  }

  function finishToolActivity(stack, toolCards, evt) {
    const line = findToolActivity(stack, toolCards, evt);
    if (!line) return null;
    const isErr = toolResultFailed(evt.result);
    const unchecked = evt.name === "check_syntax" && evt.result?.check_status === "unchecked";
    line.classList.remove("running");
    line.classList.add(unchecked ? "unchecked" : isErr ? "err" : "done");
    line.dataset.waiting = "false";
    line._result = evt.result;
    if (!isErr && evt.result?.code_check?.status === "issues_found") line.classList.add("has-code-findings");
    const label = line.querySelector(".tcard-label");
    if (label) {
      label.classList.remove("shimmer");
      label.textContent = toolResultLabel(evt.name, evt.result);
    }
    if (isErr) {
      const detail = toolFailureDetail(evt.result);
      if (detail) line.setAttribute("aria-label", `${label?.textContent || "Tool unavailable"}. Details: ${detail}`);
    }
    const elapsed = line.dataset.t0 ? Date.now() - Number(line.dataset.t0) : 0;
    // A merged "×N" row shows the total time of all its runs.
    const total = (Number(line.dataset.totalMs) || 0) + Math.max(0, elapsed);
    line.dataset.totalMs = String(total);
    const meta = line.querySelector(".tcard-meta");
    if (meta) meta.innerHTML = tcardMetaHtml([tcardResultFact(evt.result), total > 0 ? tcardDuration(total) : ""].filter(Boolean).join(" · "));
    if (line.classList.contains("open")) tcardToggleRow(line, true);
    const callId = String(evt.call_id || "");
    if (callId) toolCards.delete(callId);
    tcardSync(line.closest(".tcard"));
    return line;
  }

  function updateToolGroupHead(stack) {
    tcardSync(stack?.querySelector(".tcard"));
  }

  // File-kind wording for tool labels: "Reading the HTML file index.html…"
  // reads as a sentence, where the bare path reads as a filename dump. The
  // kind is dropped when the extension isn't one we can name honestly.
  const FILE_KIND_LABELS = {
    html: "HTML file", htm: "HTML file", css: "stylesheet", scss: "stylesheet",
    js: "script", mjs: "script", cjs: "script", jsx: "script",
    ts: "script", tsx: "script", py: "Python file", json: "JSON file",
    md: "Markdown file", txt: "text file", yml: "YAML file", yaml: "YAML file",
    toml: "TOML file", ini: "config file", cfg: "config file", conf: "config file",
    ps1: "PowerShell script", bat: "batch script", sh: "shell script",
    sql: "SQL file", log: "log file", lock: "lockfile",
  };

  function fileKindPhrase(path) {
    const name = shortPath(path);
    if (!name) return "";
    const extMatch = String(path || name).match(/\.([A-Za-z0-9]+)$/);
    const kind = extMatch && FILE_KIND_LABELS[extMatch[1].toLowerCase()];
    return kind ? `the ${kind} ${name}` : name;
  }

  // Unknown tools still get a sentence instead of a raw identifier: strip the
  // MCP prefix, turn underscores into spaces, capitalize.
  function humanizeToolName(name) {
    const cleaned = String(name || "tool").replace(/^mcp_[^_]+_/, "").replaceAll("_", " ").trim();
    return cleaned ? cleaned[0].toUpperCase() + cleaned.slice(1) : "Tool";
  }

  function toolLabel(name, args) {
    args = args || {};
    // MCP tools register as `mcp_<server>_<tool>`; show "server · tool" instead.
    // The MCP badge in the tool head is what marks the MCP origin.
    if (name && name.startsWith("mcp_")) {
      const m = name.match(/^mcp_([^_]+)_(.+)$/);
      const server = m ? m[1] : "";
      const tool = m ? m[2] : name.slice(4);
      return server ? `${server} · ${tool}…` : `${tool}…`;
    }
    switch (name) {
      case "list_directory": return `Looking in ${shortPath(args.path) || "folder"}…`;
      case "read_file":      return `Reading ${fileKindPhrase(args.path)}…`;
      case "read_skeleton":  return `Reading the structure of ${fileKindPhrase(args.path)}…`;
      case "project_map":    return `Mapping ${shortPath(args.path) || "project"}…`;
      case "find_files":     return `Searching ${shortPath(args.path) || "files"}${args.pattern ? ` for ${String(args.pattern).slice(0, 48)}` : ""}…`;
      case "grep_files":     return `Searching ${shortPath(args.path) || "files"}${args.pattern ? ` for ${String(args.pattern).slice(0, 48)}` : ""}…`;
      case "write_file":     return `Writing ${fileKindPhrase(args.path)}…`;
      case "edit_file":      return `Editing ${fileKindPhrase(args.path)}…`;
      case "replace_ast_node": return `Editing the structure of ${fileKindPhrase(args.path)}…`;
      case "delete_file":    return `Deleting ${fileKindPhrase(args.path)}…`;
      case "run_powershell": return `Running on host…`;
      case "run_tests":      return `Running project tests…`;
      case "check_syntax":   return `Checking ${fileKindPhrase(args.path)}…`;
      case "research_plan": return "Planning the investigation…";
      case "research_note": return "Saving an evidence note…";
      case "research_notebook": return "Reading saved research…";
      case "research_publish": return "Preparing the research presentation…";
      case "pin_note":       return `Pinning a session note…`;
      case "unpin_note":     return `Unpinning a session note…`;
      case "remember":       return `Saving to memory…`;
      case "search_memories": return `Searching notes and earlier chats…`;
      case "edit_memory":    return `Updating a saved memory…`;
      case "forget":         return `Removing a saved memory…`;
      case "load_skill":     return `Loading skill${args.name ? ` ${args.name}` : ""}…`;
      case "save_skill":     return `Saving skill${args.name ? ` ${args.name}` : ""}…`;
      case "add_mcp_server": return `Adding MCP server${args.name ? ` ${args.name}` : ""}…`;
      case "list_more_tools": return `Searching for tools…`;
      case "compact_history": return `Compacting the conversation…`;
      case "git_status":     return `Checking repository status…`;
      case "git_log":        return `Reading repository history…`;
      case "git_diff":       return `Reviewing repository changes…`;
      case "git_show":       return `Inspecting a commit…`;
      case "git_commit":     return `Committing changes…`;
      case "git_push":       return `Pushing to the remote…`;
      case "git_pull":       return `Pulling from the remote…`;
      case "git_fetch":      return `Fetching from the remote…`;
      case "git_add":        return `Staging changes…`;
      case "git_branch":     return `Creating a branch…`;
      case "git_checkout":   return `Switching branches…`;
      case "git_remote":     return `Checking remotes…`;
      case "git_clone":      return `Cloning the repository…`;
      case "git_init":       return `Initializing a repository…`;
      case "git_restore":    return `Restoring files…`;
      case "git_reset":      return `Resetting the repository…`;
      case "update_plan":    return `Updating the task plan…`;
      case "capability_report": return `Checking available capabilities…`;
      case "switch_execution_target": return `Switching command target…`;
      case "sandbox_run":    return `Running in WSL guest…`;
      case "session_start":  return `Starting an interactive session…`;
      case "session_list":   return `Listing sessions…`;
      case "session_send":   return `Sending input to the session…`;
      case "session_read":   return `Reading session output…`;
      case "session_stop":   return `Stopping the session…`;
      case "remote_shell":   return `Running on Mac…`;
      case "remote_read_file": return `Reading ${fileKindPhrase(args.path)} on Mac…`;
      case "remote_list_directory": return `Looking in ${shortPath(args.path) || "a folder"} on Mac…`;
      case "remote_file_abort": return `Cancelling the Mac file transfer…`;
      case "remote_write_file": return `Writing ${fileKindPhrase(args.path)} on Mac…`;
      case "remote_file_begin": return `Preparing ${fileKindPhrase(args.path)} on Mac…`;
      case "remote_file_append": return `Sending the next file chunk to Mac…`;
      case "remote_file_commit": return `Finishing the Mac file…`;
      case "remote_copy_to": return `Copying ${shortPath(args.destination)} to Mac…`;
      case "remote_copy_from": return `Copying ${shortPath(args.source)} from Mac…`;
      case "open_program":   return `Opening ${args.name || args.path || "program"}…`;
      case "web_fetch":      return `Fetching ${args.url || "the web"}…`;
      case "web_search":     return `Searching the web${args.query ? ` for ${String(args.query).slice(0, 56)}` : ""}…`;
      case "spawn_subagent": {
        const n = Array.isArray(args.tasks) ? args.tasks.length : 0;
        return n ? `Dispatching ${n} sub-agent${n === 1 ? "" : "s"}…` : "Dispatching sub-agents…";
      }
      case "web_image_search": return `Searching for images${args.query ? ` of ${String(args.query).slice(0, 48)}` : ""}…`;
      case "network_snapshot": return `Scanning network…`;
      case "security_overview": return args.item ? "Investigating security item…" : "Reading Security overview…";
      case "parse_event_logs": return `Reading Windows event logs…`;
      case "persistence_hunt": return `Checking startup programs and services…`;
      case "record_finding": return `Recording a finding…`;
      case "list_findings":  return `Listing findings…`;
      case "describe_screen": return `Capturing the screen…`;
      case "screenshot":     return `Taking a screenshot…`;
      case "list_windows":   return `Listing open windows…`;
      case "desktop_snapshot": return `Inspecting the active window…`;
      case "desktop_click":  return `Clicking on screen…`;
      case "desktop_drag":   return `Dragging on screen…`;
      case "desktop_open_url": return `Opening a page in the browser…`;
      case "view_image":     return `Viewing an image…`;
      case "show_image":     return args.path ? `Showing ${shortPath(args.path)}…` : `Capturing the screen to show you…`;
      case "desktop_type_text": return `Typing on screen…`;
      case "desktop_press_keys": return `Pressing keys…`;
      case "desktop_invoke": return `Activating a control…`;
      case "desktop_set_value": return `Setting a field value…`;
      case "desktop_scroll": return `Scrolling the window…`;
      case "desktop_launch_app": return `Launching an app…`;
      case "desktop_focus_window": return `Focusing a window…`;
      case "desktop_close_window": return `Closing a window…`;
      case "scan_apk":         return `Scanning APK${args.path ? " " + shortPath(args.path) : ""}…`;
      case "decompile_apk":    return `Decompiling APK${args.path ? " " + shortPath(args.path) : ""}…`;
      case "ghidra_analyze":   return `Analyzing with Ghidra${args.path ? " · " + shortPath(args.path) : ""}…`;
      case "binary_inspect":   return `Inspecting binary${args.path ? " · " + shortPath(args.path) : ""}…`;
      case "yara_scan":        return `Scanning with YARA${args.path ? " · " + shortPath(args.path) : ""}…`;
      default:               return `${humanizeToolName(name)}…`;
    }
  }
  function toolResultLabel(name, res) {
    res = res || {};
    if (toolResultFailed(res)) return toolFailureLabel(name, res);
    if (res.code_check?.status === "issues_found") return "Edit saved · Code check found issues";
    switch (name) {
      case "list_directory": {
        const n = (res.entries || []).length;
        return `Found ${n} item${n === 1 ? "" : "s"}${res.path ? " in " + shortPath(res.path) : ""}`;
      }
      case "read_file":      return `Read ${fileKindPhrase(res.path)}${res.bytes != null ? ` (${res.bytes} bytes)` : ""}`;
      case "read_skeleton":  return `Read the structure of ${fileKindPhrase(res.path)}`;
      case "project_map":    return `Mapped the project`;
      case "find_files":     return `Found ${Number(res.count || 0)} matching file${Number(res.count || 0) === 1 ? "" : "s"}`;
      case "grep_files":     return `Found ${Number(res.match_count || 0)} match${Number(res.match_count || 0) === 1 ? "" : "es"} in ${Number(res.files_scanned || 0)} file${Number(res.files_scanned || 0) === 1 ? "" : "s"}`;
      case "write_file":     return `Wrote ${fileKindPhrase(res.path)}`;
      case "edit_file":      return `Edited ${fileKindPhrase(res.path)} · ${res.edits_applied || 0} change${(res.edits_applied || 0) === 1 ? "" : "s"}`;
      case "delete_file":    return `Deleted ${fileKindPhrase(res.path)}`;
      case "check_syntax":   return res.check_status === "unchecked" ? "Syntax not checked" : "Syntax check passed";
      case "research_plan": return "Research questions saved";
      case "research_note": return `Evidence note ${res.note_id || ""} saved`.replace(/\s+/g, " ");
      case "research_notebook": return "Read saved research";
      case "research_publish": return res.presentation_ready ? "Research presentation ready" : "Research publication checked";
      case "git_status":     return `Checked repository status`;
      case "git_log":        return `Read repository history`;
      case "git_diff":       return `Reviewed repository changes`;
      case "update_plan":    return `Updated the task plan`;
      case "capability_report": return `Checked available capabilities`;
      case "switch_execution_target": return `Commands now run on ${res.target_label || "the selected device"}`;
      case "remote_shell":   return `Mac command completed`;
      case "remote_read_file": return res.path ? `Read ${fileKindPhrase(res.path)} on Mac` : "Read a file on Mac";
      case "remote_list_directory": return `Looked in ${shortPath(res.path) || "a folder"} on Mac`;
      case "remote_file_abort": return `Cancelled the Mac file transfer`;
      case "remote_write_file": return `Wrote ${fileKindPhrase(res.path)} on Mac${res.bytes != null ? ` (${res.bytes} bytes)` : ""}`;
      case "remote_file_begin": return `Mac file ready for chunks`;
      case "remote_file_append": return `Sent chunk ${res.chunks || ""}${res.bytes != null ? ` · ${res.bytes} bytes total` : ""}`;
      case "remote_file_commit": return `Finished ${shortPath(res.path)} on Mac${res.bytes != null ? ` (${res.bytes} bytes)` : ""}`;
      case "remote_copy_to": return `Copied ${shortPath(res.destination)} to Mac`;
      case "remote_copy_from": return `Copied ${shortPath(res.destination)} from Mac`;
      case "run_powershell": {
        const out = (res.stdout || "").trim();
        const first = out.split(/\r?\n/)[0] || "(no output)";
        return `Host done · ${first.slice(0, 120)}`;
      }
      case "run_tests": {
        const summary = res.result || res.details || {};
        return summary.passed ? "Host tests passed" : "Host tests failed";
      }
      case "sandbox_run": {
        const out = (res.output || "").trim();
        const first = out.split(/\r?\n/)[0] || "(no output)";
        return `WSL guest done · ${first.slice(0, 120)}`;
      }
      case "open_program":   return `Opened ${res.name || ""}`;
      case "web_fetch":      return `Fetched ${shortPath(res.url)}`;
      case "web_search":     return `Found ${(res.results || []).length} web result${(res.results || []).length === 1 ? "" : "s"}`;
      case "web_image_search": return `Found ${(res.results || []).length} image${(res.results || []).length === 1 ? "" : "s"}`;
      case "show_image":     return `Showed you ${res.image?.caption ? `“${String(res.image.caption).slice(0, 60)}”` : "a picture"}`;
      case "security_overview": {
        const item = res.finding?.title;
        return item ? `Checked ${String(item).slice(0, 80)}` : "Read Security overview";
      }
      case "network_snapshot": {
        const t = res.tcp_count || 0;
        const u = res.udp_count || 0;
        const d = (res.recent_dns || []).length;
        return `Scan: ${t} TCP · ${u} UDP · ${d} DNS entries`;
      }
      case "scan_apk": {
        const findings = (res.secret_findings || []).length;
        const perms = (res.dangerous_permissions || []).length;
        return `APK scanned · ${findings} secret hit${findings === 1 ? "" : "s"} · ${perms} dangerous perm${perms === 1 ? "" : "s"}`;
      }
      case "decompile_apk": {
        const j = res.output_summary && res.output_summary.java_count;
        return `Decompiled${j != null ? ` · ${j} class${j === 1 ? "" : "es"}` : ""}`;
      }
      case "ghidra_analyze": {
        const fc = res.function_count || 0;
        const ic = res.import_count || 0;
        const rs = (res.risk_summary || []).length;
        return `Ghidra · ${fc} func · ${ic} import${ic === 1 ? "" : "s"}${rs ? ` · ${rs} risk hit${rs === 1 ? "" : "s"}` : ""}`;
      }
      case "binary_inspect": {
        const det = res.details || {};
        const fmt = res.format || "?";
        const arch = det.arch ? ` ${det.arch}` : "";
        const imp = det.import_total != null ? det.import_total : (det.import_count || 0);
        const signed = (fmt === "PE" && det.signed === true) ? " · signed" : (fmt === "PE" && det.signed === false ? " · unsigned" : "");
        const risks = (res.risk_summary || []).length;
        return `${fmt}${arch} · ${imp} import${imp === 1 ? "" : "s"}${signed}${risks ? ` · ${risks} risk hit${risks === 1 ? "" : "s"}` : ""}`;
      }
      case "yara_scan": {
        const hits = res.files_with_matches || 0;
        const rules = (res.rules_fired || []).length;
        const scanned = res.files_scanned || 0;
        return `YARA · ${hits}/${scanned} file${scanned === 1 ? "" : "s"} hit · ${rules} rule${rules === 1 ? "" : "s"}`;
      }
      default:               return `${humanizeToolName(name)} finished`;
    }
  }

  function toolFailureLabel(name, result = {}) {
    if (name === "check_syntax") return "Syntax check failed";
    if (result.expected_type === "directory" && result.actual_type === "file") return "Expected a folder, received a file";
    if (/not a directory:/i.test(String(result.error || ""))) return "Expected a folder path";
    if (/path outside workspace/i.test(String(result.error || ""))) return "Path is outside the selected workspace";
    if (name === "tool_unavailable" || name === "tools_unavailable") {
      const missing = result.tool || result.name || result.requested_name;
      return missing ? `${String(missing).replaceAll("_", " ")} is unavailable` : "Requested tool is unavailable";
    }
    if (name && name.startsWith("mcp_")) {
      const match = name.match(/^mcp_[^_]+_(.+)$/);
      const tool = (match ? match[1] : name.slice(4)).replaceAll("_", " ");
      return `${tool || "Connected tool"} unavailable`;
    }
    switch (name) {
      case "web_fetch": return "Web fetch unavailable";
      case "web_search": return "Web search unavailable";
      case "web_image_search": return "Image search unavailable";
      case "run_powershell":
      case "sandbox_run":
      case "remote_shell": return "Command did not complete";
      case "run_tests": return "Tests did not complete";
      case "read_file":
      case "read_skeleton": return "File could not be read";
      case "list_directory": return "Folder could not be listed";
      case "project_map": return "Project map could not be read";
      case "write_file":
      case "edit_file":
      case "delete_file": return "File action did not complete";
      default: {
        const readable = String(name || "action").replaceAll("_", " ");
        return `${readable[0].toUpperCase()}${readable.slice(1)} could not be completed`;
      }
    }
  }

  // The first failure field with text in it. A blank stderr must not hide the
  // output after it, or the exit code of a command that ran and returned non-zero.
  function toolFailureRaw(res) {
    return [res?.error, res?.message, res?.reason, res?.unavailable_reason,
      res?.stderr, res?.output, res?.details, res?.detail]
      .find(v => v != null && (typeof v !== "string" || v.trim() !== ""));
  }

  function toolFailureDetail(res) {
    res = res || {};
    const raw = toolFailureRaw(res);
    if (raw == null) {
      const code = res.exit_code ?? res.exit;
      return code != null ? `Exited with code ${code}.` : "The requested tool could not be run.";
    }
    if (typeof raw === "string") return raw.slice(0, 600);
    try { return JSON.stringify(raw).slice(0, 600); } catch { return String(raw).slice(0, 600); }
  }
  return {
    tcardSync, tcardSetOpen, finalizeToolGroup, startToolActivity, findToolActivity,
    setToolActivityLabel, finishToolActivity, updateToolGroupHead, toolLabel, toolResultLabel,
    showToolDraft, dropToolDrafts,
  };
};
