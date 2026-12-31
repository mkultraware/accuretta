/* SPDX-License-Identifier: AGPL-3.0-only */
/* "Get a model" in Settings > Model: a short, hand-checked catalogue of GGUF
   models (with their drafters and picture readers), downloaded by the bridge
   (/api/models/catalog). A stopped download resumes. Desktop only: the row is
   hidden under 600px and this section does nothing there. "Search for more"
   opens Hugging Face in the default browser. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["get-a-model"] = ({ api, confirmModal, refreshModels, toast }) => {
  const byId = (id) => document.getElementById(id);
  const isMobile = () => window.matchMedia("(max-width: 599px)").matches;
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  const gb = (bytes) => `${((Number(bytes) || 0) / 1e9).toFixed(1)} GB`;
  const running = (job) => job && (job.status === "downloading" || job.status === "checking");
  let last = null;
  let pollTimer = 0;

  function fitText(entry, st) {
    const card = st.gpu?.total_gb ? Math.round(st.gpu.total_gb) : 0;
    if (entry.fits_vram === false || !card) return `Needs a ${entry.min_vram_gb} GB card`;
    if (entry.fits_ram === false) return `Needs ${entry.min_ram_gb} GB of RAM`;
    return `Fits your ${card} GB card`;
  }

  function pct(job) {
    return job.bytes_total ? Math.floor((100 * (job.bytes_written || 0)) / job.bytes_total) : 0;
  }

  function hintText(st) {
    const job = st.job || {};
    if (job.status === "downloading") {
      return `Downloading ${job.name || ""} · ${job.file || ""} · ${pct(job)}%${job.speed ? ` · ${job.speed}` : ""}`;
    }
    if (job.status === "checking") return `Checking ${job.name || ""} · ${job.file || ""} · ${pct(job)}%`;
    if (st.offline) return "Offline mode is on.";
    if (st.error) return st.error;
    const free = st.free_bytes == null ? "" : ` · ${gb(st.free_bytes)} free`;
    return st.models_dir ? `Downloads to ${st.models_dir}, one folder per model${free}.` : "Choose a models folder first.";
  }

  function actionButton(entry, st) {
    const job = st.job || {};
    if (entry.installed) return `<button type="button" class="btn sm" disabled>Downloaded</button>`;
    if (running(job) && job.entry_id === entry.id) {
      return `<button type="button" class="btn sm" data-gam-cancel="1">Stop</button>`;
    }
    const off = running(job) || st.offline ? " disabled" : "";
    const label = entry.started ? "Resume" : "Download";
    return `<button type="button" class="btn sm" data-gam-download="${esc(entry.id)}"${off}>${label}</button>`;
  }

  function render(st) {
    last = st;
    const list = byId("get-a-model-list");
    const hint = byId("get-a-model-hint");
    const searchBtn = byId("btn-get-a-model-search");
    if (!list || !hint || !searchBtn) return;
    const job = st.job || {};
    searchBtn.disabled = !!st.offline;
    hint.textContent = hintText(st);
    const failed = job.status === "failed" && job.error;
    hint.classList.toggle("err", !!failed);
    if (failed) hint.textContent = job.error;
    list.innerHTML = (st.entries || []).map((entry) => {
      const busy = running(job) && job.entry_id === entry.id;
      const files = entry.files > 1 ? ` · ${entry.files} files` : "";
      return `<div class="gam-row" data-gam-id="${esc(entry.id)}">`
        + `<div class="gam-main"><strong>${esc(entry.name)}</strong>`
        + `<span>${esc(entry.blurb)}</span></div>`
        + `<div class="gam-meta"><span>${esc(entry.maker)} · ${esc(entry.license)}</span>`
        + `<span>${gb(entry.size)}${files}</span>`
        + `<span class="gam-fit${entry.fits === false ? " no-fit" : ""}">${esc(fitText(entry, st))}</span>`
        + (entry.best ? `<span class="gam-fit">Recommended for this PC</span>` : "")
        + `</div>`
        + actionButton(entry, st)
        + (busy ? `<div class="gam-progress"><span style="width:${pct(job)}%"></span></div>` : "")
        + `</div>`;
    }).join("");
  }

  async function refresh() {
    try {
      const st = await api("/api/models/catalog");
      if (st && typeof st === "object") render(st);
      return st;
    } catch {
      return null;
    }
  }

  function watchJob() {
    if (pollTimer) return;
    pollTimer = setInterval(async () => {
      const st = await refresh();
      if (!st || running(st.job)) return;
      clearInterval(pollTimer);
      pollTimer = 0;
      const job = st.job || {};
      // The first-run setup shows its own download, and refreshes when it's closed.
      if (document.documentElement.hasAttribute("data-setup")) return;
      if (job.status === "done") {
        toast(job.message || "Model downloaded.", "ok", 10000, "get-a-model");
        try { await refreshModels(); } catch {}
      } else if (job.status === "failed") {
        toast(job.error || "Download failed.", "err", 15000, "get-a-model");
      } else if (job.status === "cancelled") {
        toast(job.message || "Download stopped.", "info", 6000, "get-a-model");
      }
    }, 1000);
  }

  async function download(entry) {
    const left = Math.max(0, (entry.size || 0) - (entry.have || 0));
    const what = entry.files_left > 1 ? `${entry.files_left} files` : "one file";
    const free = last?.free_bytes == null ? "" : ` Free space: ${gb(last.free_bytes)}.`;
    const ok = await confirmModal({
      title: `${entry.started ? "Resume" : "Download"} ${entry.name}?`,
      message: `This downloads ${what} (${gb(left)}) from Hugging Face into ${entry.folder_path}.${free} `
        + "Files are verified against their published checksums. When the download finishes, the model is listed under Chat model.",
      confirmText: entry.started ? "Resume" : "Download",
      icon: "ph-download-simple",
    });
    if (!ok) return;
    const res = await api("/api/models/catalog/download", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: entry.id }),
    }).catch(() => null);
    if (!res?.ok) {
      toast(res?.error || "Couldn't start the download.", "warn", 10000, "get-a-model");
      return;
    }
    await refresh();
    watchJob();
  }

  const row = byId("get-a-model-row");
  if (!row || isMobile()) return {};
  refresh().then((st) => { if (running(st?.job)) watchJob(); });
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      refresh().then((st) => { if (running(st?.job)) watchJob(); });
    }).observe(row);
  }
  byId("get-a-model-list")?.addEventListener("click", async (event) => {
    if (event.target.closest("[data-gam-cancel]")) {
      await api("/api/models/catalog/cancel", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
      }).catch(() => null);
      return;
    }
    const btn = event.target.closest("[data-gam-download]");
    if (!btn) return;
    const entry = (last?.entries || []).find((e) => e.id === btn.dataset.gamDownload);
    if (entry) download(entry);
  });
  byId("btn-get-a-model-search")?.addEventListener("click", async () => {
    const res = await api("/api/models/catalog/search", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    }).catch(() => null);
    if (!res?.ok) toast(res?.error || "Couldn't open your browser.", "warn", 8000, "get-a-model");
  });
  return {};
};
