/* SPDX-License-Identifier: AGPL-3.0-only */
/* workspace file tree: moved out of app.js unchanged. app.js calls this where
   the section used to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["file-tree"] = ({
  $, SOURCE_VIEW_LANGS, SVG_BOOK, SVG_EYE, SVG_PYCHECK,
  api, appendSandboxText, appendTerminalText, approvalIconSvg,
  downloadWorkspaceFile, esc, notifyApproval, previewWorkspaceHtml, previewWorkspaceMarkdown,
  previewWorkspaceSource, renderChatList, renderStatus, runPythonCheck, sendPresence, shortPath, state, tcardSync, toast,
  toolLabel, wbFileKind, wbGitCodeFor, wbGitLabel, wbLoadGit, wbOpenWorkspaceFile,
}) => {
  const FILE_ICON = {
    // scripts
    js: "ph-file-js", jsx: "ph-file-js", ts: "ph-file-ts", tsx: "ph-file-ts",
    py: "ph-file-py", rb: "ph-file-code", go: "ph-file-code", rs: "ph-file-rs",
    java: "ph-file-code", c: "ph-file-c", cpp: "ph-file-cpp", h: "ph-file-c",
    cs: "ph-file-cs", php: "ph-file-code", sh: "ph-terminal-window",
    ps1: "ph-terminal-window", bat: "ph-terminal-window", lua: "ph-file-code",
    // web
    html: "ph-file-html", htm: "ph-file-html", css: "ph-file-css",
    scss: "ph-file-css", sass: "ph-file-css", less: "ph-file-css",
    vue: "ph-file-vue", svelte: "ph-file-code",
    // data
    json: "ph-brackets-curly", yaml: "ph-brackets-angle", yml: "ph-brackets-angle",
    xml: "ph-brackets-angle", toml: "ph-brackets-angle", ini: "ph-brackets-angle",
    csv: "ph-table", tsv: "ph-table", sql: "ph-database", db: "ph-database",
    sqlite: "ph-database",
    // docs
    md: "ph-file-md", mdx: "ph-file-md", txt: "ph-file-text", rtf: "ph-file-text",
    pdf: "ph-file-pdf", doc: "ph-file-doc", docx: "ph-file-doc",
    xls: "ph-file-xls", xlsx: "ph-file-xls", ppt: "ph-file-ppt", pptx: "ph-file-ppt",
    // media
    png: "ph-file-image", jpg: "ph-file-image", jpeg: "ph-file-image",
    gif: "ph-file-image", webp: "ph-file-image", svg: "ph-file-svg",
    ico: "ph-file-image", bmp: "ph-file-image", avif: "ph-file-image",
    mp3: "ph-file-audio", wav: "ph-file-audio", flac: "ph-file-audio",
    ogg: "ph-file-audio", m4a: "ph-file-audio",
    mp4: "ph-file-video", mov: "ph-file-video", mkv: "ph-file-video",
    webm: "ph-file-video", avi: "ph-file-video",
    // archives
    zip: "ph-file-zip", rar: "ph-file-zip", "7z": "ph-file-zip",
    tar: "ph-file-zip", gz: "ph-file-zip", bz2: "ph-file-zip",
    // config
    env: "ph-key", lock: "ph-lock-simple", log: "ph-article",
    gitignore: "ph-git-branch", dockerfile: "ph-cube",
  };
  function fileIconFor(name, ext) {
    const lower = (name || "").toLowerCase();
    if (lower === "dockerfile") return "ph-cube";
    if (lower === "makefile") return "ph-hammer";
    if (lower === "license" || lower === "license.md") return "ph-scales";
    if (lower === "readme" || lower === "readme.md") return "ph-book-open-text";
    if (lower.startsWith(".git")) return "ph-git-branch";
    return FILE_ICON[ext] || "ph-file";
  }
  function folderLeafName(path) {
    return path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || path;
  }
  async function fetchFolderListing(path) {
    try {
      const r = await api(`/api/list-folder?path=${encodeURIComponent(path)}`);
      if (r.error) throw new Error(r.error);
      return r.entries || [];
    } catch (e) {
      return { _error: e.message || String(e) };
    }
  }
  // Inline SVG icons for file actions; the icon font would impose its vertical
  // metrics on the tree row.
  const SVG_LIGHTNING = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>';
  const SVG_DOWNLOAD = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></svg>';

  function fileExt(name) {
    const m = (name || "").toLowerCase().match(/\.([a-z0-9]+)$/);
    return m ? m[1] : "";
  }
  function isMarkdownFile(name) {
    const e = fileExt(name);
    return e === "md" || e === "markdown" || e === "mdown" || e === "mkd";
  }
  function isSourceViewable(name) {
    return Object.prototype.hasOwnProperty.call(SOURCE_VIEW_LANGS, fileExt(name));
  }

  // relative path from a workspace root → entry.path. `entry.path` is the
  // absolute on-disk path returned by /api/list-folder.
  function relPathFromRoot(root, abs) {
    const r = (root || "").replace(/\\/g, "/").replace(/\/+$/, "");
    const a = (abs  || "").replace(/\\/g, "/");
    if (r && a.toLowerCase().startsWith(r.toLowerCase() + "/")) return a.slice(r.length + 1);
    return a; // fallback — bridge will still validate
  }

  function isPreviewableHtml(name) {
    const n = (name || "").toLowerCase();
    return n.endsWith(".html") || n.endsWith(".htm");
  }
  function isPythonFile(name) {
    return (name || "").toLowerCase().endsWith(".py");
  }

  function renderTreeNode(entry, depth, rootFolder) {
    const node = document.createElement("div");
    node.className = entry.is_dir ? "tree-node tree-dir" : "tree-node tree-file";
    node.style.setProperty("--depth", depth);
    const icon = entry.is_dir ? "ph-folder" : fileIconFor(entry.name, entry.ext);
    const chev = entry.is_dir ? `<i class="ph ph-caret-right tree-chev"></i>` : `<span class="tree-chev-spacer"></span>`;
    // file-type-specific inline action buttons (SVG, not emoji)
    let actions = "";
    if (!entry.is_dir) {
      actions += `<button class="tree-action ws-download" title="Download to this browser">${SVG_DOWNLOAD}</button>`;
      if (isPreviewableHtml(entry.name)) {
        actions += `<button class="tree-action ws-preview-html" title="Preview this HTML in the panel">${SVG_LIGHTNING}</button>`;
      }
      if (isPythonFile(entry.name)) {
        actions += `<button class="tree-action ws-pycheck" title="Check Python syntax">${SVG_PYCHECK}</button>`;
      }
      if (isMarkdownFile(entry.name)) {
        actions += `<button class="tree-action ws-preview-md" title="Render Markdown in the panel">${SVG_BOOK}</button>`;
      } else if (isSourceViewable(entry.name) && !isPythonFile(entry.name)) {
        // .py files already get a syntax-checker that shows highlighted
        // source — no need for a duplicate "view source" button on those.
        actions += `<button class="tree-action ws-preview-source" title="View formatted source in the panel">${SVG_EYE}</button>`;
      }
    }
    const hasBadge = state.touchedFiles.has(entry.path);
    const badgeHtml = hasBadge ? `<span class="ws-badge-m" title="Modified by agent">M</span>` : "";
    const gitCode = wbGitCodeFor(entry.path, entry.is_dir);
    node.dataset.path = entry.path;
    node.dataset.name = entry.name;
    if (gitCode) node.dataset.git = gitCode;
    node.innerHTML = `
      <div class="tree-row" title="${esc(entry.path)}">
        ${chev}
        <i class="ph ${icon} tree-icon" data-kind="${esc(wbFileKind(entry.name, entry.is_dir))}"></i>
        <span class="tree-name">${esc(entry.name)}</span>
        ${badgeHtml}
        ${gitCode && !entry.is_dir ? `<span class="wb-git-code" title="git: ${esc(wbGitLabel(gitCode))}">${esc(gitCode === "??" ? "U" : gitCode.slice(0, 1))}</span>` : ""}
        ${actions ? `<span class="tree-actions">${actions}</span>` : ""}
      </div>
      ${entry.is_dir ? `<div class="tree-children" hidden></div>` : ""}`;
    if (!entry.is_dir) {
      // A plain click on a file opens it in the viewer pane.
      node.querySelector(".tree-row").addEventListener("click", (e) => {
        if (e.target.closest(".tree-action")) return;
        e.stopPropagation();
        wbOpenWorkspaceFile(rootFolder, relPathFromRoot(rootFolder, entry.path), entry.name);
      });
    }
    if (entry.is_dir) {
      const rowEl = node.querySelector(".tree-row");
      const kids = node.querySelector(".tree-children");
      let loaded = false;
      rowEl.addEventListener("click", async (e) => {
        e.stopPropagation();
        const expanded = !kids.hasAttribute("hidden");
        if (expanded) {
          kids.setAttribute("hidden", "");
          node.classList.remove("open");
          return;
        }
        node.classList.add("open");
        kids.removeAttribute("hidden");
        if (!loaded) {
          kids.innerHTML = `<div class="tree-loading" style="--depth:${depth + 1}">loading…</div>`;
          const entries = await fetchFolderListing(entry.path);
          kids.innerHTML = "";
          if (entries._error) {
            kids.innerHTML = `<div class="tree-empty" style="--depth:${depth + 1}">${esc(entries._error)}</div>`;
          } else if (!entries.length) {
            kids.innerHTML = `<div class="tree-empty" style="--depth:${depth + 1}">empty</div>`;
          } else {
            for (const child of entries) kids.appendChild(renderTreeNode(child, depth + 1, rootFolder));
          }
          loaded = true;
        }
      });
    } else {
      // wire file-action buttons; both stop propagation so clicking them
      // doesn't also toggle the row.
      const downloadBtn = node.querySelector(".ws-download");
      if (downloadBtn) {
        downloadBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          downloadWorkspaceFile(rootFolder, relPathFromRoot(rootFolder, entry.path));
        });
      }
      const previewBtn = node.querySelector(".ws-preview-html");
      if (previewBtn) {
        previewBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          previewWorkspaceHtml(rootFolder, relPathFromRoot(rootFolder, entry.path), entry.name);
        });
      }
      const pyBtn = node.querySelector(".ws-pycheck");
      if (pyBtn) {
        pyBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          runPythonCheck(rootFolder, relPathFromRoot(rootFolder, entry.path), entry.name);
        });
      }
      const mdBtn = node.querySelector(".ws-preview-md");
      if (mdBtn) {
        mdBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          previewWorkspaceMarkdown(rootFolder, relPathFromRoot(rootFolder, entry.path), entry.name);
        });
      }
      const srcBtn = node.querySelector(".ws-preview-source");
      if (srcBtn) {
        srcBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          previewWorkspaceSource(rootFolder, relPathFromRoot(rootFolder, entry.path), entry.name);
        });
      }
    }
    return node;
  }

  function renderWorkspace() {
    const wrap = $("#ws-list");
    wrap.innerHTML = "";
    if (!state.workspace.folders.length) {
      wrap.innerHTML = `<div class="ws-empty">No folder added. Add a folder to let the agent read and edit its files.</div>`;
      return;
    }
    for (const f of state.workspace.folders) {
      const wrapper = document.createElement("div");
      wrapper.className = "ws-root";

      const header = document.createElement("div");
      header.className = "ws-folder";
      header.innerHTML = `
        <i class="ph ph-caret-right ws-chev"></i>
        <i class="ph ph-folder"></i>
        <span class="path" title="${esc(f)}">${esc(folderLeafName(f))}</span>
        <button class="rm" title="Remove"><i class="ph ph-x"></i></button>`;
      wrapper.appendChild(header);

      const tree = document.createElement("div");
      tree.className = "ws-tree";
      tree.hidden = true;
      wrapper.appendChild(tree);

      let loaded = false;
      header.querySelector(".rm").addEventListener("click", async (e) => {
        e.stopPropagation();
        const next = state.workspace.folders.filter(x => x !== f);
        await api("/api/workspace", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ folders: next }),
        });
        state.workspace.folders = next;
        renderWorkspace();
      });
      header.addEventListener("click", async () => {
        const wasOpen = wrapper.classList.toggle("open");
        tree.hidden = !wasOpen;
        if (wasOpen && !loaded) {
          tree.innerHTML = `<div class="tree-loading" style="--depth:1">loading…</div>`;
          const [entries] = await Promise.all([fetchFolderListing(f), wbLoadGit(f, header)]);
          tree.innerHTML = "";
          if (entries._error) {
            tree.innerHTML = `<div class="tree-empty" style="--depth:1">${esc(entries._error)}</div>`;
          } else if (!entries.length) {
            tree.innerHTML = `<div class="tree-empty" style="--depth:1">empty</div>`;
          } else {
            for (const child of entries) tree.appendChild(renderTreeNode(child, 1, f));
          }
          loaded = true;
        }
      });

      wrap.appendChild(wrapper);
    }
    // The sidebar lists every project folder, so a folder change redraws it.
    if ($("#sidebar")?.classList.contains("sb-v2")) renderChatList();
  }

  async function addWorkspaceFolder() {
    const inp = $("#ws-input");
    const v = inp.value.trim();
    if (!v) return;
    const next = Array.from(new Set([...state.workspace.folders, v]));
    const r = await api("/api/workspace", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ folders: next }),
    });
    state.workspace = r;
    inp.value = "";
    $("#ws-add").classList.add("hidden");
    const wsToggle = $("#btn-ws-add-toggle");
    if (wsToggle) {
      wsToggle.setAttribute("aria-expanded", "false");
      wsToggle.title = "Add folder";
      const icon = wsToggle.querySelector("i");
      if (icon) icon.className = "ph ph-plus";
    }
    renderWorkspace();
  }

  function buildDiffBar(added, deleted) {
    const total = added + deleted;
    if (total === 0) {
      return Array(10).fill('<span class="diff-bar-segment is-gray"></span>').join("");
    }
    const greenSegments = Math.max(0, Math.min(10, Math.round((added / total) * 10)));
    const redSegments = 10 - greenSegments;
    
    let html = "";
    for (let i = 0; i < greenSegments; i++) {
      html += '<span class="diff-bar-segment is-green"></span>';
    }
    for (let i = 0; i < redSegments; i++) {
      html += '<span class="diff-bar-segment is-red"></span>';
    }
    return html;
  }

  function getFileIcon(path) {
    const ext = String(path || "").split(".").pop().toLowerCase();
    switch (ext) {
      case "py": return '<i class="ph ph-file-code"></i>';
      case "html": case "htm": return '<i class="ph ph-file-html"></i>';
      case "css": return '<i class="ph ph-file-css"></i>';
      case "js": case "jsx": case "ts": case "tsx": return '<i class="ph ph-file-js"></i>';
      case "json": return '<i class="ph ph-braces"></i>';
      default: return '<i class="ph ph-file"></i>';
    }
  }

  // Elapsed time since a tool's t0, formatted tight ("820ms" / "3.4s"), so
  // finished commands show their runtime.
  function fmtToolDuration(t0) {
    if (!t0) return "";
    const ms = Date.now() - Number(t0);
    if (ms <= 0) return "";
    return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
  }

  function executionTarget(evt) {
    return evt?.target === "sandbox" ? "sandbox" : "host";
  }

  function executionActivity(row, evt, create = true) {
    if (!row) return null;
    if (!row._activities) row._activities = { writes: [], commands: [], mcp: [] };
    const commands = row._activities.commands;
    const callId = evt.call_id || "";
    let item = callId ? commands.find(c => c.callId === callId) : null;
    if (!item) {
      item = commands.find(c => (c.status === "requested" || c.status === "running")
        && c.tool === evt.name && c.command === (evt.command || c.command));
    }
    if (!item && create) {
      item = {
        callId,
        command: evt.command || "",
        tool: evt.name || "command",
        target: executionTarget(evt),
        status: "requested",
        t0: 0,
        duration: "",
      };
      commands.push(item);
    }
    return item;
  }

  function appendExecutionText(target, text, isError = false, activate = true) {
    if (target === "sandbox") appendSandboxText(text, isError, activate);
    else appendTerminalText(text, isError);
  }

  // Kill control for an in-progress command on the live commands card only (not
  // writes/MCP, which have no process). Kills just that command via
  // /api/kill-command; the turn carries on with the command's partial output.
  function killBtnHtml(live) {
    return live ? '<button class="revealer-card-kill" type="button" title="Kill this command"><i class="ph ph-x"></i></button>' : "";
  }

  function killCurrentCommand() {
    const cid = state.chatId;
    if (!cid) return Promise.resolve(false);
    return api("/api/kill-command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: cid }),
    }).then(r => !!r?.ok).catch(() => false);
  }

  // Cards are re-rendered from HTML strings, so the button is handled by one
  // delegated listener. Capture phase, so the click never reaches the card
  // head's collapse toggle.
  document.addEventListener("click", (e) => {
    const btn = e.target.closest?.(".revealer-card-kill");
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    if (btn.disabled) return;
    btn.disabled = true;
    killCurrentCommand().then(ok => {
      if (!ok) {
        btn.disabled = false;
        toast("No running command to stop", "warn", 2500);
      }
    });
  }, true);

  function buildWritesCardHtml(writes, collapsed, live) {
    if (!writes || !writes.length) return "";
    const totalAdded = writes.reduce((sum, w) => sum + (w.added || 0), 0);
    const totalDeleted = writes.reduce((sum, w) => sum + (w.deleted || 0), 0);
    const fileCount = writes.length;
    
    const bodyHtml = writes.map(w => {
      const filename = w.path.split(/[\/]/).pop();
      const statusIcon = w.status === "running" ? '<i class="ph ph-circle-notch spinning" style="color:var(--m-run)"></i>'
        : (w.status === "err" ? '<i class="ph ph-x-circle" style="color:var(--bad)"></i>' : '<i class="ph ph-check-circle" style="color:var(--good)"></i>');
      const diffBar = buildDiffBar(w.added, w.deleted);
      return `
        <div class="revealer-row file-row">
          <span class="file-icon">${getFileIcon(w.path)}</span>
          <span class="file-name" title="${esc(w.path)}">${esc(filename)}</span>
          <span class="file-stats">
            <span class="stat-added">+${w.added}</span>
            <span class="stat-deleted">-${w.deleted}</span>
          </span>
          <div class="diff-bar">
            ${diffBar}
          </div>
          <span class="row-status">${statusIcon}</span>
          <button class="row-action btn-preview-file" data-path="${esc(w.path)}" title="Diff/Preview"><i class="ph ph-eye"></i></button>
        </div>
      `;
    }).join("");
    
    return `
      <div class="revealer-card writes ${collapsed ? 'collapsed' : ''}" data-card-type="writes">
        <div class="revealer-card-head">
          <span class="revealer-card-icon"><i class="ph ph-pencil-simple-line"></i></span>
          <span class="revealer-card-title">Writing files...</span>
          <span class="revealer-card-stats">${fileCount} file${fileCount === 1 ? "" : "s"} <span class="stat-added">+${totalAdded}</span> <span class="stat-deleted">-${totalDeleted}</span></span>
          <span class="grow"></span>
          <button class="revealer-card-toggle" type="button"><i class="ph ph-caret-down"></i></button>
        </div>
        <div class="revealer-card-body">
          ${bodyHtml}
        </div>
      </div>
    `;
  }

  function buildCommandsCardHtml(commands, collapsed, live) {
    if (!commands || !commands.length) return "";
    const count = commands.length;
    const bodyHtml = commands.map(c => {
      const statusIcon = c.status === "running" ? '<i class="ph ph-circle-notch spinning" style="color:var(--m-run)"></i>'
        : c.status === "requested" ? '<i class="ph ph-shield" style="color:var(--warn)"></i>'
        : c.status === "err" ? '<i class="ph ph-x-circle" style="color:var(--bad)"></i>'
        : '<i class="ph ph-check-circle" style="color:var(--good)"></i>';
      const shortCmd = c.command.length > 60 ? c.command.slice(0, 57) + "..." : c.command;
      return `
        <div class="revealer-row command-row">
          <span class="row-status">${statusIcon}</span>
          <span class="command-target ${c.target === "sandbox" ? "is-sandbox" : "is-host"}">${c.target === "sandbox" ? "WSL GUEST" : "HOST"}</span>
          <span class="command-text" title="${esc(c.command)}"><code>${esc(shortCmd)}</code></span>
          <span class="grow"></span>
          <span class="row-time">${c.duration || (c.status === "requested" ? "waiting..." : "running...")}</span>
        </div>
      `;
    }).join("");
    
    const hasRunning = commands.some(c => c.status === "running");
    return `
      <div class="revealer-card commands ${collapsed ? 'collapsed' : ''}" data-card-type="commands">
        <div class="revealer-card-head">
          <span class="revealer-card-icon"><i class="ph ph-terminal-window"></i></span>
          <span class="revealer-card-title">${hasRunning ? "Running commands..." : "Command requests"}</span>
          <span class="revealer-card-stats">${count} command${count === 1 ? "" : "s"}</span>
          <span class="grow"></span>
          ${killBtnHtml(live && hasRunning)}
          <button class="revealer-card-toggle" type="button"><i class="ph ph-caret-down"></i></button>
        </div>
        <div class="revealer-card-body">
          ${bodyHtml}
        </div>
      </div>
    `;
  }

  function buildMcpCardHtml(mcp, collapsed, live) {
    if (!mcp || !mcp.length) return "";
    const count = mcp.length;
    let serverName = "MCP";
    if (mcp[0].name.startsWith("mcp_")) {
      const parts = mcp[0].name.split("_");
      if (parts.length > 1) serverName = parts[1];
    }
    
    const bodyHtml = mcp.map(m => {
      const statusIcon = m.status === "running" ? '<i class="ph ph-circle-notch spinning" style="color:var(--m-run)"></i>'
        : (m.status === "err" ? '<i class="ph ph-x-circle" style="color:var(--bad)"></i>' : '<i class="ph ph-check-circle" style="color:var(--good)"></i>');
      const cleanName = m.name.replace(/^mcp_[^_]+_/, "");
      return `
        <div class="revealer-row mcp-row">
          <span class="row-status">${statusIcon}</span>
          <span class="mcp-text">${esc(cleanName)}</span>
          <span class="grow"></span>
          <span class="row-time">${m.duration || "running..."}</span>
        </div>
      `;
    }).join("");
    
    return `
      <div class="revealer-card mcp ${collapsed ? 'collapsed' : ''}" data-card-type="mcp">
        <div class="revealer-card-head">
          <span class="revealer-card-icon"><i class="ph ph-nodes"></i></span>
          <span class="revealer-card-title">Using MCP tools...</span>
          <span class="revealer-card-stats">${esc(serverName)} · ${count} tool${count === 1 ? "" : "s"}</span>
          <span class="grow"></span>
          <button class="revealer-card-toggle" type="button"><i class="ph ph-caret-down"></i></button>
        </div>
        <div class="revealer-card-body">
          ${bodyHtml}
        </div>
      </div>
    `;
  }

  // inline: the card in the chat shows the command or path itself, so its details
  // are only what that doesn't say.
  function renderPermissionsChecklist(a, inline = false) {
    const details = a.details || {};
    const kind = details.kind || "command";
    const exact = cmd => inline ? "" : `: <code>${esc(cmd)}</code>`;
    let html = "";
    
    if (!inline) html += `
      <div class="permission-item">
        <span class="permission-item-icon check"><i class="ph ph-check-circle"></i></span>
        <span class="permission-item-text">Read project files</span>
      </div>
    `;
    
    if (!inline) html += `
      <div class="permission-item">
        <span class="permission-item-icon check"><i class="ph ph-check-circle"></i></span>
        <span class="permission-item-text">Search code and documentation</span>
      </div>
    `;

    if (kind === "write_file" || kind === "edit_file") {
      const path = details.path || "file";
      const filename = path.split(/[\/]/).pop();
      const counts = details.diff_counts || {};
      const added = counts.adds ?? details.added ?? 0;
      const deleted = counts.dels ?? details.deleted ?? 0;
      if (!inline) html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning"></i></span>
          <span class="permission-item-text">Write to <code>${esc(filename)}</code></span>
          <span class="permission-item-stats">
            <span class="stat-added">+${added} LoC</span> / <span class="stat-deleted">-${deleted} LoC</span>
          </span>
        </div>
      `;
    } else if (kind === "delete") {
      // Show WHICH file/folder is going away
      const path = details.path || a.command || "(unknown path)";
      const isDir = details.dir ? "folder" : "file";
      if (!inline) html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning"></i></span>
          <span class="permission-item-text">Delete ${isDir}: <code>${esc(path)}</code></span>
        </div>
      `;
    } else if (kind === "git") {
      // Show the real git command line
      const cmd = a.command || "git ...";
      if (!inline) html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-git-branch"></i></span>
          <span class="permission-item-text">Run: <code>${esc(cmd)}</code></span>
        </div>
      `;
    } else if (kind === "session") {
      const cmd = a.command || "";
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-terminal-window"></i></span>
          <span class="permission-item-text">${details.session_id ? "Send input to" : "Start"} a persistent process on the <strong>Windows host</strong>${exact(cmd)}</span>
          <span class="permission-item-badge">HOST</span>
        </div>
        ${details.cwd ? `<div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-folder-open"></i></span>
          <span class="permission-item-text">Working folder: <code>${esc(details.cwd)}</code></span>
        </div>` : ""}
      `;
    } else if (kind === "powershell" || kind === "run_powershell" || kind === "command") {
      const cmd = a.command || "";
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning"></i></span>
          <span class="permission-item-text">Run on the <strong>Windows host</strong>${exact(cmd)}</span>
          <span class="permission-item-badge">HOST</span>
        </div>
        ${inline && details.run_cwd ? `<div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-folder-open"></i></span>
          <span class="permission-item-text">Working folder: <code>${esc(details.run_cwd)}</code></span>
        </div>` : ""}
      `;
      if (details.code_preview) {
        html += `
          <div class="permission-item">
            <span class="permission-item-icon warning"><i class="ph ph-code"></i></span>
            <span class="permission-item-text">Python script it runs:
<code>${esc(String(details.code_preview))}</code></span>
          </div>
        `;
      }
    } else if (kind === "test") {
      const cmd = a.command || "";
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-terminal-window"></i></span>
          <span class="permission-item-text">Run project code on the <strong>Windows host</strong>${exact(cmd)}</span>
          <span class="permission-item-badge">HOST</span>
        </div>
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-folder-open"></i></span>
          <span class="permission-item-text">Working folder: <code>${esc(details.cwd || "project workspace")}</code></span>
        </div>
      `;
    } else if (kind === "sandbox") {
      const cmd = a.command || "";
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-linux-logo"></i></span>
          <span class="permission-item-text">Run in the <strong>accuretta-sbx WSL guest</strong>${exact(cmd)}</span>
          <span class="permission-item-badge">WSL GUEST</span>
        </div>
        ${details.cwd ? `<div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-folder-open"></i></span>
          <span class="permission-item-text">Working folder: <code>${esc(details.cwd)}</code></span>
        </div>` : ""}
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning-octagon"></i></span>
          <span class="permission-item-text">Windows programs are disabled, but <code>/mnt</code> still exposes real host files. Do not use this guest to execute unknown malware.</span>
        </div>
      `;
    } else if (kind === "recon_s3") {
      // Third-party touch (AWS S3, outside the target): make that explicit so
      // the user can decline if probing AWS is out of scope.
      const bl = Array.isArray(details.buckets) ? details.buckets : [];
      const sample = bl.slice(0, 4).join(", ") + (bl.length > 4 ? "…" : "");
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-globe-hemisphere-west"></i></span>
          <span class="permission-item-text">Probe <strong>public AWS S3 buckets</strong> — a third party outside <code>${esc(details.host || "the target")}</code></span>
          <span class="permission-item-badge">read-only</span>
        </div>
        ${bl.length ? `<div class="permission-item">
          <span class="permission-item-icon check"><i class="ph ph-list-magnifying-glass"></i></span>
          <span class="permission-item-text">${bl.length} candidate bucket${bl.length === 1 ? "" : "s"}: <code>${esc(sample)}</code></span>
        </div>` : ""}
      `;
    } else if (kind && (kind.startsWith("desktop.") || kind.startsWith("desktop_"))) {
      const element = details.element || {};
      const windowInfo = details.window || {};
      const target = element.name || element.role || details.title || "desktop control";
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-desktop"></i></span>
          <span class="permission-item-text">${esc(kind.replace(/^desktop[._]/, "").replaceAll("_", " "))}: <code>${esc(target)}</code></span>
          <span class="permission-item-badge">DESKTOP</span>
        </div>
        ${windowInfo.title ? `<div class="permission-item">
          <span class="permission-item-icon check"><i class="ph ph-app-window"></i></span>
          <span class="permission-item-text">Window: <code>${esc(windowInfo.title)}</code></span>
        </div>` : ""}
        ${details.sensitive ? `<div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-password"></i></span>
          <span class="permission-item-text">Sensitive field value is hidden from this approval card.</span>
        </div>` : ""}
      `;
    } else if (kind && kind.startsWith("mcp_")) {
      const m = kind.match(/^mcp_([^_]+)_(.+)$/);
      const server = m ? m[1] : "MCP";
      const tool = m ? m[2] : kind.slice(4);
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning"></i></span>
          <span class="permission-item-text">Use MCP tool <code>${esc(tool)}</code></span>
          <span class="permission-item-badge">${esc(server)}</span>
        </div>
        ${inline && details.Arguments && Object.keys(details.Arguments).length ? `<div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-list-bullets"></i></span>
          <span class="permission-item-text">With: <code>${esc(JSON.stringify(details.Arguments, null, 1))}</code></span>
        </div>` : ""}
      `;
    } else if (!inline) {
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning"></i></span>
          <span class="permission-item-text">Execute privileged action: <code>${esc(kind.toUpperCase())}</code></span>
        </div>
      `;
    }
    if (details.red_team_context && details.executes_code
        && String(details.target || "").startsWith("host")) {
      html += `
        <div class="permission-item">
          <span class="permission-item-icon warning"><i class="ph ph-warning-octagon"></i></span>
          <span class="permission-item-text">This runs code on your real PC during a security assessment. Do not approve it for a file recovered from the target.</span>
        </div>
      `;
    }
    return html;
  }

  // What the model asks, as a question in plain words. Other titles stay as they are.
  const ASK_TITLES = [
    [/^(host code execution|command on windows host)$/i, "Run command on this PC?"],
    [/^write file$/i, "Write this file?"],
    [/^append to file$/i, "Append to this file?"],
    [/^edit file$/i, "Edit this file?"],
    [/^ast replace$/i, "Edit this code?"],
    [/^delete$/i, "Delete this item?"],
    [/^launch program$/i, "Start this program?"],
    [/^run project tests on windows host$/i, "Run tests on this PC?"],
    [/^start persistent process on windows host$/i, "Start a background process?"],
    [/^send input to persistent windows host process$/i, "Send input to the running process?"],
    [/^(execute code|command) in wsl guest$/i, "Run command in the sandbox?"],
    [/^registry edit \(user hive\)$/i, "Edit the Windows registry?"],
    [/^registry edit \(system hive.*\)$/i, "Edit the system registry?"],
    [/^save skill$/i, "Save this skill?"],
    [/^extract archive$/i, "Extract this archive?"],
    [/^run on (.+)$/i, "Run command on $1?"],
    [/^copy file to (.+)$/i, "Copy this file to $1?"],
    [/^copy file from (.+)$/i, "Copy this file from $1?"],
  ];
  // The line beside the question: which chat asks, or what it wants to run when
  // that chat is the one on screen.
  function askedIn(a) {
    const from = a.details?.chat_id || a.chat_id || "";
    const title = from && from !== state.chatId ? state.chats?.chats?.[from]?.title : "";
    return title ? `From "${title}"` : String(a.command || "").split("\n")[0].slice(0, 160);
  }
  function askTitle(approval) {
    if (approval?.details?.from_log) return "Possible hidden instruction";
    const title = String(approval?.title || "").trim();
    const hit = ASK_TITLES.find(([pattern]) => pattern.test(title));
    return hit ? title.replace(hit[0], hit[1]) : title || "Allow this action?";
  }

  function reflectApprovalInLiveTurn(approval, decision = "pending") {
    const row = state.liveTurn?.row;
    if (!row || !approval) return;
    if (approval.chat_id && approval.chat_id !== state.liveTurn?.chatId) return;
    window.AccurettaOrb?.setState(row, decision === "pending" ? "waiting" : "working");
    const details = approval.details || {};
    const kind = String(details.kind || "");
    const path = String(details.path || "");
    const candidates = [...row.querySelectorAll(".tcard-row.running")].reverse();
    const line = candidates.find(item => (!kind || item.dataset.name === kind)
      && (!path || !item.dataset.path || item.dataset.path === path)) || candidates[0];
    const label = line?.querySelector(".tcard-label");
    if (label) {
      if (decision === "pending") {
        const action = kind === "edit_file" ? `Edit ${shortPath(path)}`
          : kind === "write_file" ? `Write ${shortPath(path)}`
            : (approval.title || "requested action");
        label.textContent = `Approval required: ${action}`;
      } else if (decision === "deny") {
        label.classList.remove("shimmer");
        label.textContent = `Not allowed: ${approval.title || "action"}`;
      } else if (kind) {
        label.textContent = toolLabel(kind, details);
      }
      line.dataset.waiting = String(decision === "pending");
      tcardSync(line.closest(".tcard"));
    }

    const writes = row._activities?.writes || [];
    const write = [...writes].reverse().find(item => (!path || item.path === path)
      && (item.status === "running" || item.status === "requested"));
    if (write) {
      write.status = decision === "pending" ? "requested" : decision === "deny" ? "err" : "running";
    }
  }

  // Desktop inline approval cards live directly inside the active turn's chat
  // flow (matching the calm Scandinavian Flow layout), while phones and
  // background-session approvals stay in #revealer-deck untouched.
  function _inlineApprovalHost(a) {
    if (!a) return null;
    if (a.chat_id && state.chatId && String(a.chat_id) !== String(state.chatId)) return null;
    const liveCol = (state.liveTurn?.row?.isConnected && (!a.chat_id || String(state.liveTurn.chatId) === String(a.chat_id)))
      ? state.liveTurn.row.querySelector(".bubble-col")
      : null;
    if (liveCol) return liveCol;
    // No reply under the last message yet: the strip over the box carries it until
    // there is one, rather than an older reply further up.
    const rows = document.querySelectorAll("#chat-inner > .bubble-row");
    const last = rows[rows.length - 1];
    return last && !last.classList.contains("user") ? last.querySelector(":scope > .bubble-col") : null;
  }
  // What waits for an answer is the latest thing in the chat: under every line, picture
  // and text the turn has shown, above only the turn's own foot line.
  function _dockInlineCard(host, card) {
    const foot = host.querySelector(":scope > .bubble-meta, :scope > .bubble-actions");
    if (foot ? card.nextElementSibling === foot : host.lastElementChild === card) return;
    host.insertBefore(card, foot);
  }
  function _bindHoldButtons(scope, approvalId) {
    scope.querySelectorAll(".perm-btn-hold").forEach(holdBtn => {
      let holdTimer = null;
      const fill = holdBtn.querySelector(".hold-fill");
      const startHold = (e) => {
        e.stopPropagation();
        e.preventDefault();
        if (holdTimer) return;
        const t0 = Date.now();
        holdBtn.classList.add("holding");
        holdTimer = setInterval(() => {
          const pct = Math.min(100, ((Date.now() - t0) / 1500) * 100);
          if (fill) fill.style.width = pct + "%";
          if (pct >= 100) {
            clearInterval(holdTimer);
            holdTimer = null;
            decideApproval(approvalId, "approve", false);
          }
        }, 30);
      };
      const cancelHold = () => {
        if (holdTimer) { clearInterval(holdTimer); holdTimer = null; }
        holdBtn.classList.remove("holding");
        if (fill) fill.style.width = "0%";
      };
      holdBtn.addEventListener("mousedown", startHold);
      holdBtn.addEventListener("touchstart", startHold, { passive: false });
      ["mouseup", "mouseleave", "touchend", "touchcancel"].forEach(ev =>
        holdBtn.addEventListener(ev, cancelHold));
      holdBtn.addEventListener("click", (e) => e.stopPropagation());
    });
  }
  // The exact thing being asked about: the command, or the file.
  function _approvalSubjectHtml(a) {
    const d = a.details || {};
    const file = ["write_file", "edit_file", "replace_ast_node", "delete"].includes(d.kind) && d.path;
    const text = String(file || a.command || "").trim();
    if (!text) return "";
    const counts = d.diff_counts || {};
    const added = counts.adds ?? d.added, deleted = counts.dels ?? d.deleted;
    const size = file && (added || deleted)
      ? `<span class="iac-size"><b>+${Number(added) || 0}</b> <i>-${Number(deleted) || 0}</i></span>` : "";
    return `<div class="iac-what" tabindex="0"><span>${d.from_log ? _markAddress(text, d.from_log.address) : esc(text)}</span>${size}</div>`;
  }
  // A command that uses an address from a log. Its card has the text and background colours
  // swapped, which no other card has, so it isn't taken for an ordinary question.
  function _markAddress(text, address) {
    const at = address ? text.toLowerCase().indexOf(address) : -1;
    return at < 0 ? esc(text) : `${esc(text.slice(0, at))}<u>${esc(text.slice(at, at + address.length))}</u>${esc(text.slice(at + address.length))}`;
  }
  function _logLineHtml(log) {
    if (!log?.text) return "";
    const place = `${log.file || "Log"}${log.line ? `, line ${log.line}` : ""}`;
    return `<div class="permission-item">
        <span class="permission-item-icon"><i class="ph ph-file-text"></i></span>
        <span class="permission-item-text">${esc(place)}: <code>${_markAddress(String(log.text), log.address)}</code></span>
      </div>`;
  }
  function _inlineApprovalStageHtml(a, queuedCount = 0) {
    const d = a.details || {};
    const reasons = Array.isArray(d.soft_reasons) ? d.soft_reasons.map(String) : [];
    const note = d.critical ? String(d.critical_note || "Protected action. Press and hold to confirm.") : "";
    const why = reasons.filter(r => !note.includes(r));   // the note may already say it
    const said = why.length > 1 ? `${why.slice(0, -1).join(", ")} and ${why[why.length - 1]}` : why[0];
    const subject = _approvalSubjectHtml(a);
    const desc = [said ? `Reason: ${said}.` : "",
      d.kind === "delete" && d.dir ? "This deletes the folder and all of its contents." : ""].filter(Boolean).join(" ")
      || (subject || note ? "" : "Review and confirm before this action runs.");
    const facts = _logLineHtml(d.from_log) + renderPermissionsChecklist(a, true).trim();
    if (d.from_log) return `
      <div class="iac-copy">
        <div class="iac-title-row">
          <i class="ph ph-warning-octagon" aria-hidden="true"></i>
          <span class="iac-title">${esc(askTitle(a))}</span>
          ${queuedCount > 1 ? `<span class="iac-queue">1 of ${queuedCount}</span>` : ""}
        </div>
        <p class="iac-desc">${esc(note)}</p>
        ${subject}
        ${facts ? `<div class="iac-details" inert><div>${facts}</div></div>` : ""}
        <div class="iac-foot">
          <span class="iac-status" hidden></span>
          <div class="iac-actions">
            <button type="button" class="iac-btn iac-btn-deny" data-act="deny">Don't run</button>
            <button type="button" class="iac-btn iac-btn-approve perm-btn-hold"><span class="hold-fill"></span><span class="hold-label">Hold to run once</span></button>
          </div>
          <button type="button" class="iac-details-btn" aria-expanded="false">Details</button>
        </div>
      </div>`;
    const always = d.allow_always && !d.critical
      ? `<button type="button" class="iac-btn iac-btn-always" data-act="always" title="${esc(d.allow_always_label || "Remember this action for this session")}">Allow in this session</button>` : "";
    return `
      <span class="iac-icon" aria-hidden="true">${approvalIconSvg(a)}</span>
      <div class="iac-copy">
        <div class="iac-title-row">
          <span class="iac-title">${esc(askTitle(a))}</span>
          ${queuedCount > 1 ? `<span class="iac-queue">1 of ${queuedCount}</span>` : ""}
        </div>
        ${desc ? `<p class="iac-desc">${esc(desc)}</p>` : ""}
        ${note ? `<p class="iac-critical">${esc(note)}</p>` : ""}
        ${subject}
        ${facts ? `<div class="iac-details" inert><div>${facts}</div></div>` : ""}
        <div class="iac-foot">
          <span class="iac-status" hidden></span>
          <div class="iac-actions">
            ${d.critical
              ? `<button type="button" class="iac-btn iac-btn-approve perm-btn-hold"><span class="hold-fill"></span><span class="hold-label">Hold to allow</span></button>`
              : `<button type="button" class="iac-btn iac-btn-approve" data-act="approve">Allow once</button>`}
            ${always}
            <button type="button" class="iac-btn iac-btn-deny" data-act="deny">Don't allow</button>
          </div>
          <button type="button" class="iac-details-btn" aria-expanded="false">Details</button>
        </div>
      </div>`;
  }

  function _wireInlineApprovalStage(card, a) {
    const detBtn = card.querySelector(".iac-details-btn");
    const detBox = card.querySelector(".iac-details");
    const what = card.querySelector(".iac-what");
    card.classList.remove("iac-open");
    // A long command is cut to a few lines while closed; the button says so.
    const label = () => {
      if (card.classList.contains("iac-open")) return;
      const cut = !!what && what.scrollHeight > what.clientHeight + 2;
      detBtn.textContent = cut ? "Show all" : "Details";
      detBtn.hidden = !cut && !detBox;
    };
    requestAnimationFrame(label);   // measured once it is on the page
    detBtn.addEventListener("click", () => {
      const open = card.classList.toggle("iac-open");
      if (detBox) detBox.inert = !open;
      detBtn.setAttribute("aria-expanded", String(open));
      if (open) detBtn.textContent = "Show less";
      else { if (what) what.scrollTop = 0; requestAnimationFrame(label); }
    });
    _bindHoldButtons(card, a.id);
    card.querySelectorAll('[data-act="approve"]').forEach(b => b.addEventListener("click", (e) => {
      e.stopPropagation();
      decideApproval(a.id, "approve");
    }));
    card.querySelector('[data-act="always"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      decideApproval(a.id, "approve", true);
    });
    card.querySelectorAll('[data-act="deny"]').forEach(b => b.addEventListener("click", (e) => {
      e.stopPropagation();
      decideApproval(a.id, "deny");
    }));
  }

  // Paint or smoothly morph the single inline approval card for this turn.
  function _paintInlineApprovalCard(card, a, queuedCount, animateMorph) {
    clearTimeout(card._settleTimer);
    card._settleTimer = 0;
    delete card.dataset.decision;
    card.classList.remove("iac-dismissing");
    window.Acc.steady?.stop(card);   // it was folding away: the next question takes it over
    card.dataset.approvalId = String(a.id);
    let stage = card.querySelector(":scope > .iac-stage");
    if (!stage) {
      stage = document.createElement("div");
      stage.className = "iac-stage";
      card.innerHTML = "";
      card.appendChild(stage);
    }
    const apply = () => {
      card.classList.toggle("from-log", !!a.details?.from_log);
      stage.innerHTML = _inlineApprovalStageHtml(a, queuedCount);
      _wireInlineApprovalStage(card, a);
      if (animateMorph && !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) {
        stage.classList.remove("iac-morph-out");
        stage.classList.remove("iac-morph-in");
        void stage.offsetWidth;
        stage.classList.add("iac-morph-in");
      }
    };
    if (animateMorph && !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) {
      stage.classList.add("iac-morph-out");
      clearTimeout(card._morphTimer);
      card._morphTimer = setTimeout(() => {
        card._morphTimer = 0;
        if (window.Acc.steady) window.Acc.steady.resize(card, apply);
        else apply();
      }, 130);
    } else {
      apply();
    }
  }

  function _buildInlineApprovalCard(a, queuedCount = 0) {
    const card = document.createElement("div");
    card.className = "inline-approval-card";
    card.setAttribute("role", "group");
    card.setAttribute("aria-label", "Waiting for your approval");
    _paintInlineApprovalCard(card, a, queuedCount, false);
    return card;
  }

  function renderApprovals() {
    renderChatList();
    placeApprovals();
    renderStatus();   // a phone says "Waiting for you" under the name
  }

  // Also run whenever the chat is redrawn (opened, reloaded, its live reply put back):
  // that clears the page, and a turn can wait minutes for a card nobody sees.
  function placeApprovals() {
    const deck = $("#revealer-deck");
    if (!deck) return;

    const allApprovals = [...state.approvals.values()];

    // Group desktop active-chat approvals by their turn host so ONE single card
    // handles every gate in that turn, morphing smoothly from one to the next.
    const inlineByHost = new Map();
    const deckApprovals = [];
    allApprovals.forEach(a => {
      const host = _inlineApprovalHost(a);
      if (host) {
        if (!inlineByHost.has(host)) inlineByHost.set(host, []);
        inlineByHost.get(host).push(a);
      } else {
        deckApprovals.push(a);
      }
    });

    // Clean up undecided inline cards that are answered elsewhere, or belong further
    // down by now.
    document.querySelectorAll("#chat-inner .inline-approval-card").forEach(card => {
      if (card.dataset.decision) return; // settled card stays (or morphs below)
      if (!inlineByHost.has(card.parentElement)) card.remove();
    });

    // Mount or morph the single card per host.
    for (const [host, list] of inlineByHost.entries()) {
      const front = list[0];
      let card = host.querySelector(":scope > .inline-approval-card");
      if (!card) {
        card = _buildInlineApprovalCard(front, list.length);
      } else if (card.dataset.approvalId === String(front.id) && !card.dataset.decision) {
        // Same gate still pending: only refresh the count without touching open details.
        const titleRow = card.querySelector(".iac-title-row");
        let count = card.querySelector(".iac-queue");
        if (list.length > 1) {
          if (!count && titleRow) {
            count = document.createElement("span");
            count.className = "iac-queue";
            titleRow.appendChild(count);
          }
          if (count) count.textContent = `1 of ${list.length}`;
        } else if (count) {
          count.remove();
        }
      } else {
        // Smoothly morph the existing card into the next gated approval!
        _paintInlineApprovalCard(card, front, list.length, true);
      }
      _dockInlineCard(host, card);
    }
    window.Acc.syncPlanState?.();
    window.Acc.makeRoomForApproval?.([...inlineByHost.values()].flat().map(a => String(a.id)));

    const approvals = deckApprovals;
    const deckIds = new Set(approvals.map(a => String(a.id)));
    deck.classList.toggle("has-approval", approvals.length > 0);
    const existing = new Map();
    deck.querySelectorAll(".revealer-card.permissions").forEach(card => {
      if (deckIds.has(card.dataset.approvalId)) existing.set(card.dataset.approvalId, card);
      else card.remove();
    });
    if (!approvals.length) {
      if (deck.children.length === 0) deck.innerHTML = "";
      return;
    }
    const newestIndex = approvals.length - 1;
    approvals.forEach((a, index) => {
      const depth = newestIndex - index;
      const depthClass = depth === 0 ? "approval-front"
        : depth === 1 ? "approval-depth-1"
          : depth === 2 ? "approval-depth-2" : "approval-depth-hidden";
      const prior = existing.get(String(a.id));
      if (prior) {
        // Reconcile in place: never rebuild a card the user is reading, so an
        // expanded card and its scroll position survive polls and pushes.
        prior.classList.remove("approval-front", "approval-depth-1", "approval-depth-2", "approval-depth-hidden");
        prior.classList.add(depthClass);
        const head = prior.querySelector(".revealer-card-head");
        const grow = head?.querySelector(".grow");
        let count = head?.querySelector(".approval-stack-count");
        if (depth === 0 && approvals.length > 1) {
          if (!count && grow) {
            count = document.createElement("span");
            count.className = "approval-stack-count";
            grow.after(count);
          }
          if (count) count.textContent = `${approvals.length} pending`;
        } else if (count) {
          count.remove();
        }
        return;
      }
      const card = document.createElement("div");
      const log = a.details?.from_log;
      card.className = `revealer-card permissions collapsed ${log ? "from-log " : ""}${depthClass}`;
      card.dataset.cardType = "permissions";
      card.dataset.approvalId = a.id;
      
      const checklistHtml = !log ? renderPermissionsChecklist(a) : `<div class="permission-item">
          <span class="permission-item-icon"><i class="ph ph-terminal-window"></i></span>
          <span class="permission-item-text">Command: <code>${_markAddress(String(a.command || ""), log.address)}</code></span>
        </div>${_logLineHtml(log)}${renderPermissionsChecklist(a, true)}`;
      // Soft mode says why it stopped; the first reason rides in the header so
      // it reads without expanding the card.
      const softReasons = !log && Array.isArray(a.details?.soft_reasons) ? a.details.soft_reasons.map(String) : [];
      const statsHtml = softReasons.length
        ? `<span class="revealer-card-stats perm-soft-reason" title="${esc(softReasons.join("\n"))}">Asks because it ${esc(softReasons[0])}${softReasons.length > 1 ? ` (+${softReasons.length - 1} more)` : ""}</span>`
        : `<span class="revealer-card-stats">${esc(askedIn(a))}</span>`;
      const reasonsHtml = softReasons.length
        ? `<div class="permissions-soft-reasons">
            <div class="permissions-soft-reasons-title">Why it asked</div>
            ${softReasons.map(r => `<div class="permission-item">
              <span class="permission-item-icon warning"><i class="ph ph-warning"></i></span>
              <span class="permission-item-text">It ${esc(r)}</span>
            </div>`).join("")}
          </div>`
        : "";

      card.innerHTML = `
        <div class="revealer-card-head">
          <span class="revealer-card-icon">${log ? '<i class="ph ph-warning-octagon"></i>' : approvalIconSvg(a)}</span>
          <span class="revealer-card-title">${esc(askTitle(a))}</span>
          ${statsHtml}
          <span class="grow"></span>
          ${depth === 0 && approvals.length > 1 ? `<span class="approval-stack-count">${approvals.length} pending</span>` : ""}
          <div class="perm-head-actions">
            <button class="perm-quick perm-quick-deny" data-act="deny" type="button" title="${log ? "Don't run" : "Don't allow"}">${log ? "Don't run" : "Don't allow"}</button>
            ${a.details && a.details.critical
              ? `<button class="perm-quick perm-btn-hold" type="button" title="Press and hold to ${log ? "run once" : "allow"}"><span class="hold-fill"></span><span class="hold-label">Hold to ${log ? "run once" : "allow"}</span></button>`
              : `<button class="perm-quick perm-quick-approve" data-act="approve" type="button" title="Allow once">Allow once</button>`}
          </div>
          <button class="revealer-card-toggle" type="button"><i class="ph ph-caret-down"></i></button>
        </div>
        <div class="revealer-card-body">
          ${reasonsHtml}
          ${log ? `<p class="permissions-note">${esc(a.details.critical_note || "")}</p>` : `<div class="permissions-intro">What it wants to do</div>`}
          <div class="permissions-checklist">
            ${checklistHtml}
          </div>
          ${a.details && a.details.critical && !log ? `<div class="permissions-critical"><i class="ph ph-warning-octagon"></i> ${esc(a.details.critical_note || "Protected action. This can change Windows itself. Press and hold to confirm.")}</div>` : ``}
          ${a.details && a.details.allow_always ? `<div class="permissions-options">
            <label class="permission-option-label">
              <input type="checkbox" id="perm-remember-session">
              <span class="custom-checkbox"></span>
              <span>${esc(a.details.allow_always_label || "Remember this action for this session")}</span>
            </label>
          </div>` : ``}
          <div class="permissions-actions">
            <button class="perm-btn perm-btn-cancel" data-act="deny">${log ? "Don't run" : "Don't allow"}</button>
            ${a.details && a.details.critical
              ? `<button class="perm-btn perm-btn-hold" type="button"><span class="hold-fill"></span><span class="hold-label">Hold to ${log ? "run once" : "allow"}</span></button>`
              : `<button class="perm-btn perm-btn-continue" data-act="approve">Allow once</button>`}
          </div>
        </div>
      `;
      
      const head = card.querySelector(".revealer-card-head");
      head.addEventListener("click", () => card.classList.toggle("collapsed"));
      
      // Critical (protected) approvals: approve is press-and-HOLD (1.5s) so a
      // single mis-click can't push through a registry/System32 change. One
      // hold button sits on the strip's line and one in the open details.
      _bindHoldButtons(card, a.id);
      // Bind both the head quick-actions and the body buttons; stopPropagation
      // keeps a head click from toggling the card's collapse. With "remember this
      // action for this session" ticked, approve with always=true so the bridge
      // session-allows this action kind.
      card.querySelectorAll('[data-act="approve"]').forEach(b => b.addEventListener("click", (e) => {
        e.stopPropagation();
        const remember = !!card.querySelector("#perm-remember-session")?.checked;
        decideApproval(a.id, "approve", remember);
      }));
      card.querySelectorAll('[data-act="deny"]').forEach(b => b.addEventListener("click", (e) => {
        e.stopPropagation();
        decideApproval(a.id, "deny");
      }));

      deck.appendChild(card);
    });
  }

  // A new approval can arrive twice (the turn's own stream and the shared
  // one); only the first draws the card and plays the sound. One already
  // decided here never comes back.
  const decidedApprovals = new Set();
  function receiveApproval(approval) {
    const id = approval.id;
    if (state.approvals.has(id) || decidedApprovals.has(id)) return;
    state.approvals.set(id, approval);
    if (document.visibilityState === "visible") sendPresence();   // on screen here: no need for the lock screen
    reflectApprovalInLiveTurn(approval, "pending");
    renderApprovals();
    notifyApproval({ ...approval, title: askTitle(approval) });
  }

  async function decideApproval(id, decision, always) {
    const resolved = state.approvals.get(id);
    if (resolved) reflectApprovalInLiveTurn(resolved, decision);
    const normDec = decision === "approve" ? "approved" : "denied";
    document.querySelectorAll(`#chat-inner .inline-approval-card[data-approval-id="${CSS.escape(String(id))}"]`).forEach(card => {
      card.dataset.decision = normDec;
      const status = card.querySelector(".iac-status");
      if (status) { status.textContent = normDec === "approved" ? "Allowed" : "Not allowed"; status.hidden = false; }
      card.querySelector(".iac-actions")?.remove();
      card.querySelector(".iac-queue")?.remove();
      // Briefly show Approved / Denied, then collapse cleanly out of chat if no
      // next approval morphs into this card (never leave a settled summary bar).
      clearTimeout(card._settleTimer);
      card._settleTimer = setTimeout(() => {
        card._settleTimer = 0;
        if (!card.dataset.decision) return;
        if (!card.isConnected) { card.remove(); return; }   // answered, then another chat was opened
        card.classList.add("iac-dismissing");
        const gone = () => { if (card.classList.contains("iac-dismissing")) card.remove(); };
        if (window.Acc.steady) window.Acc.steady.close(card, gone);
        else gone();
      }, 600);
    });
    decidedApprovals.add(id);
    state.approvals.delete(id);
    renderApprovals();
    await fetch("/api/approvals/decide", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, decision, always: !!always }),
    });
  }

  let approvalLoadPromise = null;
  async function loadApprovals({ announceNew = false } = {}) {
    if (approvalLoadPromise) return approvalLoadPromise;
    approvalLoadPromise = (async () => {
      const r = await api("/api/approvals");
      const pending = Array.isArray(r.pending) ? r.pending : [];
      const known = new Set(state.approvals.keys());
      state.approvals.clear();
      // Clicking Approve in a window that wasn't focused also fires the focus
      // resync below; its list can come back before the decision lands, so an
      // approval answered here must not be drawn again from it.
      for (const approval of pending) {
        if (!decidedApprovals.has(approval.id)) state.approvals.set(approval.id, approval);
      }
      renderApprovals();
      if (announceNew) {
        for (const approval of pending) {
          if (known.has(approval.id)) continue;
          reflectApprovalInLiveTurn(approval, "pending");
          notifyApproval({ ...approval, title: askTitle(approval) });
        }
      }
    })();
    try {
      return await approvalLoadPromise;
    } finally {
      approvalLoadPromise = null;
    }
  }

  // The strip above the box carries what used to pop up inside it (approvals,
  // notices, the edit banner, running work, queued updates, the goal), one
  // line at a time, so the box never changes size. Each row is still drawn
  // where it always was (the deck, the goal row, the queue); this only picks
  // which one takes the line, keeps the rest behind "+N more", and opens
  // details as a card over the chat. Classes, not :has(): Safari doesn't
  // always re-check :has() when children arrive later (on a Mac an approval
  // card once sat hidden until something else restyled it).
  //
  // Progress cards (red-team and research) are too big for a line, so each
  // gets a short line of its own here and the card opens above it.
  const STRIP_CARDS = {
    "attack-rail": [".ar-kicker", ".ar-target-title", ".ar-state-text"],
    "osint-card": [".oc-kicker", ".oc-target-title", ".oc-live-text"],
    "secret-rail": [".sr-kicker", ".sr-target", ".sr-state"],
    "research-rail": [".research-rail-label", ".research-rail-topic", ".research-rail-activity"],
  };
  const STRIP_CLASSES = ["strip-front", "strip-queued", "strip-open", "strip-card", "strip-shown", "tray-first", "tray-last"];

  function watchComposerInbox() {
    const inbox = document.querySelector(".composer-inbox");
    const stack = inbox?.querySelector(".strip-stack");
    const deck = document.getElementById("revealer-deck");
    if (!inbox || !stack || !deck) return;
    const strip = inbox.closest(".composer-projects");
    const more = inbox.querySelector(".strip-more");
    const lines = new Map();   // progress card -> its line in the strip
    const opened = new Set();  // progress cards opened from the strip
    let updatesHidden = false; // your waiting updates show until you press Hide
    let managed = new Set();
    let trayOpen = false;
    let aside = null;          // what was open when an approval in the chat needed the room
    let askedFor = "";
    let pinned = null;         // a row picked from the list holds the line while its details are open
    let restTimer = 0;

    const setClass = (el, name, on) => {
      if (el.classList.contains(name) !== on) el.classList.toggle(name, on);
    };
    const setOrder = (el, order) => {
      if (el.style.order !== order) el.style.order = order;
    };
    const setText = (el, text) => {
      if (el && el.textContent !== text) el.textContent = text;
    };
    const visible = (el) => !el.classList.contains("hidden") && el.style.display !== "none"
      && (el.children.length > 0 || el.textContent.trim() !== "");

    function cardLine(card) {
      let line = lines.get(card);
      if (!line) {
        line = document.createElement("div");
        line.className = "strip-line strip-card-line";
        line.innerHTML = '<span class="strip-card-label"></span><span class="strip-card-text"></span>'
          + '<button type="button" class="strip-card-toggle"></button>';
        line._card = card;
        lines.set(card, line);
        stack.appendChild(line);
      }
      const kind = Object.keys(STRIP_CARDS).find(k => card.classList.contains(k));
      const [labelSel, ...textSels] = STRIP_CARDS[kind] || [];
      const pick = (sel) => (sel && card.querySelector(sel)?.textContent.trim()) || "";
      const text = textSels.map(pick).filter(Boolean).join(" · ")
        || card.textContent.replace(/\s+/g, " ").trim().slice(0, 90);
      setText(line.children[0], pick(labelSel) || "Working");
      setText(line.children[1], text);
      setText(line.children[2], opened.has(card) ? "Hide" : "Show");
      return line;
    }

    // Most urgent first: an approval the agent is waiting on, then a notice,
    // the edit banner, running work, queued updates and the goal.
    function describe(el) {
      const head = el.querySelector(":scope > .revealer-card-head");
      const body = el.querySelector(":scope > .revealer-card-body");
      if (el.classList.contains("permissions")) return { el, rank: 0, line: head, body, open: !el.classList.contains("collapsed") };
      if (el.classList.contains("notifications")) return { el, rank: 1, line: el.querySelector(":scope > .status-tab-primary") || el };
      if (el.classList.contains("bubble-editing-banner")) return { el, rank: 2, line: el };
      if (head) return { el, rank: 3, line: head, body, open: !el.classList.contains("collapsed") };
      if (el.id === "message-queue") {
        return { el, rank: 4, line: el.querySelector(":scope > .message-queue-head"), open: !updatesHidden };
      }
      if (el.id === "composer-goal") return { el, rank: 5, line: el };
      return { el, rank: 3, card: true, open: opened.has(el) };
    }

    function sync() {
      const rows = [];
      for (const child of stack.children) {
        if (child === deck) rows.push(...deck.children);
        else if (!child.classList.contains("strip-card-line")) rows.push(child);
      }
      const items = rows.filter(visible).map((el, i) => ({ ...describe(el), i }))
        .sort((a, b) => (b.el === pinned) - (a.el === pinned) || a.rank - b.rank || a.i - b.i);
      if (pinned && items[0]?.el !== pinned) pinned = null;
      const waiting = items.length - 1;
      if (waiting < 1) trayOpen = false;
      const next = new Set();
      items.forEach((item, n) => {
        const front = n === 0;
        const host = item.card ? cardLine(item.el) : item.el;
        // The line sits at the bottom of the strip; the "+N more" list stacks
        // above it with the most urgent nearest, so the order runs backwards.
        const order = front ? 1000 : 2 * (100 - n);
        setClass(host, "strip-front", front);
        setClass(host, "strip-queued", !front);
        setClass(host, "tray-first", n === items.length - 1 && !front);
        setClass(host, "tray-last", n === 1);
        setOrder(host, String(order));
        if (item.line) setClass(item.line, "strip-line", true);
        if (item.body) setClass(item.body, "strip-body", true);
        setClass(host, "strip-open", !!item.open && !item.card);
        if (item.card) {
          setClass(item.el, "strip-card", true);
          setClass(item.el, "strip-shown", !!item.open && front);
          setOrder(item.el, String(order - 1));
          next.add(item.el);
        }
        next.add(host);
      });
      for (const el of managed) {
        if (next.has(el)) continue;
        STRIP_CLASSES.forEach(name => setClass(el, name, false));
        if (el.style.order) el.style.order = "";
      }
      for (const [card, line] of lines) {
        if (next.has(card)) continue;
        line.remove();
        lines.delete(card);
        opened.delete(card);
      }
      if (!next.has(document.getElementById("message-queue"))) updatesHidden = false;
      managed = next;

      const on = items.length > 0;
      setClass(inbox, "has-items", on);
      setClass(inbox, "has-more", waiting > 0);
      setClass(inbox, "tray-open", trayOpen);
      if (more) {
        if (more.hidden !== !(waiting > 0)) more.hidden = !(waiting > 0);
        setText(more, waiting > 0 ? `+${waiting} more` : "");
        if (more.getAttribute("aria-expanded") !== String(trayOpen)) more.setAttribute("aria-expanded", String(trayOpen));
      }
      if (strip) {
        if (strip.classList.contains("inbox-on") && !on) {
          // The folder, branch and context come back in as the last row leaves.
          clearTimeout(restTimer);
          strip.classList.add("strip-rest-in");
          restTimer = setTimeout(() => strip.classList.remove("strip-rest-in"), 320);
        }
        setClass(strip, "inbox-on", on);
      }
    }

    // Anything open (the list, details, a progress card) closes on a click
    // outside the strip, like a menu.
    function closeAll() {
      trayOpen = false;
      pinned = null;
      aside = null;
      opened.clear();
      deck.querySelectorAll(":scope > .revealer-card:not(.collapsed)").forEach(card => {
        if (card.querySelector(":scope > .revealer-card-body")) card.classList.add("collapsed");
      });
      sync();
    }
    // An open card lies over the end of the chat, right where an approval shows up.
    // It folds to its line when a new one arrives and opens again once it's answered,
    // as it already does for an approval in the strip. Opening it meanwhile is up to the user.
    function makeRoomForApproval(ids) {
      const now = ids[0] || "";
      if (now === askedFor) return;
      askedFor = now;
      if (now) {
        if (!opened.size && !trayOpen) return;
        aside = new Set([...(aside || []), ...opened]);
        opened.clear();
        trayOpen = false;
        pinned = null;
      } else {
        if (!aside) return;
        aside.forEach(el => { if (stack.contains(el)) opened.add(el); });
        aside = null;
      }
      sync();
    }
    more?.addEventListener("click", () => {
      trayOpen = !trayOpen;
      sync();
    });
    // Show (a progress card) and View (your updates) open details. A row
    // picked from the list takes the line with its details open (an
    // approval's head click has already opened its own), and the list closes.
    stack.addEventListener("click", (e) => {
      const cardLineEl = e.target.closest(".strip-card-line");
      const queueHead = e.target.closest("#message-queue > .message-queue-head");
      const target = cardLineEl?._card || (queueHead && queueHead.parentElement);
      const fromList = trayOpen && e.target.closest(".strip-queued");
      if (target) {
        aside = null;
        if (queueHead) updatesHidden = !fromList && !updatesHidden;
        else if (fromList || !opened.has(target)) opened.add(target);
        else opened.delete(target);
      }
      if (fromList) {
        const picked = target || e.target.closest(".revealer-card:not(.collapsed)");
        const hasDetails = picked && (target || picked.querySelector(":scope > .revealer-card-body"));
        if (!hasDetails) return;
        pinned = picked;
        trayOpen = false;
      }
      if (target || fromList) sync();
    });
    document.addEventListener("pointerdown", (e) => {
      if (inbox.contains(e.target)) return;
      const anyOpen = trayOpen || opened.size > 0
        || deck.querySelector(":scope > .revealer-card:not(.collapsed) > .revealer-card-body");
      if (anyOpen) closeAll();
    }, true);

    new MutationObserver(sync).observe(stack, {
      childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["class", "style", "hidden"],
    });
    // Opening another chat changes which approval belongs to the box, with no
    // change in the strip itself: renderMessages calls this.
    window.Acc.syncComposerInbox = sync;
    window.Acc.makeRoomForApproval = makeRoomForApproval;
    sync();
  }

  let approvalSyncStarted = false;
  function startApprovalSync() {
    if (approvalSyncStarted) return;
    approvalSyncStarted = true;
    watchComposerInbox();
    // SSE `approval:new` / `approval:decided` is the primary path. These
    // catch-ups cover a push missed while the tab was backgrounded or the
    // connection was down: resync the pending list when the tab is visible again.
    window.addEventListener("focus", () => {
      loadApprovals({ announceNew: true }).catch(error => console.warn("approval sync failed", error));
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        loadApprovals({ announceNew: true }).catch(error => console.warn("approval sync failed", error));
      }
    });
  }
  return {
    fileIconFor, folderLeafName, fetchFolderListing, fileExt, relPathFromRoot, renderTreeNode,
    renderWorkspace, addWorkspaceFolder, fmtToolDuration, executionTarget, executionActivity,
    appendExecutionText, buildWritesCardHtml, buildCommandsCardHtml, buildMcpCardHtml,
    reflectApprovalInLiveTurn, renderApprovals, placeApprovals, decidedApprovals, receiveApproval, decideApproval,
    loadApprovals, startApprovalSync,
  };
};
