/* SPDX-License-Identifier: AGPL-3.0-only */
/* frontend exposure rail: app.js calls this where the section used to be, passing in
   the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["exposure-rail"] = ({ stepCard }) => {
  // A frontend audit is one read-only pass: one step while it runs, then what it found.
  // File names only: a key's value is never put on the card.
  const cardOf = (row) => (row?.querySelector(".secret-rail") || document.querySelector("#revealer-deck .secret-rail"))?._card || null;

  function isFrontendSecretAudit(row) {
    return row?._rtEngagement === "frontend_secrets"
      || document.querySelector("#revealer-deck")?.dataset.rtEngagement === "frontend_secrets";
  }
  function ensureSecretRail(row, mission = {}) {
    if (!row) return null;
    const made = cardOf(row);
    if (made) {
      made.who(mission.target);
      return made;
    }
    const card = stepCard.create({
      name: "secret-rail", kind: "Frontend audit", who: mission.target || "Authorized page",
      parts: { kind: "sr-kicker", who: "sr-target", state: "sr-state" }, single: true,
    });
    card.state("Ready");
    const deck = document.querySelector("#revealer-deck");
    const toolStack = row.querySelector(".tool-stack");
    if (deck) {
      card.el.classList.add("revealer-card");
      deck.appendChild(card.el);
    } else if (toolStack?.parentNode) toolStack.parentNode.insertBefore(card.el, toolStack);
    else row.appendChild(card.el);
    return card;
  }
  function secretRailToolStart(row, name) {
    if (name !== "scan_js_secrets" || !isFrontendSecretAudit(row)) return;
    const card = ensureSecretRail(row);
    if (!card) return;
    card.start({ text: "Reading scripts, chunks and source maps" }, { tool: name });
    card.state("Reading the site's scripts");
  }
  // The list can hold uncertain ones too: only files with a real key are named.
  const SURE = new Set(["verified_structure", "high_confidence"]);
  function fileNames(findings) {
    const names = [...new Set((Array.isArray(findings) ? findings : []).filter(f => SURE.has(f?.confidence)).map(f => {
      const file = String(f?.source || "").split(/[?#]/)[0].split("/").filter(Boolean).pop() || "";
      return file.replace(/:\d+$/, "");
    }).filter(Boolean))];
    return names.length > 2 ? `${names.slice(0, 2).join(", ")} +${names.length - 2}` : names.join(", ");
  }
  function secretRailToolResult(row, name, result) {
    if (name !== "scan_js_secrets" || !isFrontendSecretAudit(row)) return;
    const card = ensureSecretRail(row);
    if (!card || card.done) return;
    if (!result || result.error) {
      card.settle([{ text: "The scan didn't finish", result: "no result", tone: "warm" }], "Incomplete");
      return;
    }
    const n = (value) => Math.max(0, Number(value) || 0);
    const keys = n(result.verified_structure_count) + n(result.high_confidence_count);
    const maybe = result.candidates_included ? n(result.candidate_count) : 0;
    const files = n(result.files_scanned);
    const endpoints = n(result.endpoint_count);
    const rows = [keys
      ? { text: "Keys anyone can read", result: fileNames(result.findings) || String(keys), tone: "hot", strong: true }
      : { text: "No exposed keys" }];
    if (maybe) rows.push({ text: "Possible keys to check yourself", result: String(maybe), tone: "warm" });
    const extra = (text, value, tone) => { if (n(value)) rows.push({ text, result: String(n(value)), tone }); };
    extra("Public ids, meant to be seen", result.public_identifier_count);
    extra("Source files rebuilt from maps", result.source_map_reconstruction?.recovered_file_count);
    extra("Files that didn't load", Array.isArray(result.fetch_errors) ? result.fetch_errors.length : 0, "warm");
    rows.push(endpoints
      ? { text: `Endpoints mapped, from ${stepCard.plural(files, "file")}`, result: String(endpoints) }
      : { text: "Files read", result: String(files) });
    card.sum(keys ? stepCard.plural(keys, "exposed key") : "", "hot");
    card.settle(rows, keys ? stepCard.plural(keys, "exposed key") : maybe ? `${maybe} to check` : "No exposed keys");
  }
  const stop = (card) => card.settle([{ text: "Stopped before the scan finished", result: "no result" }], "Stopped");
  function secretRailMission(row, mission) {
    if (!row || mission?.engagement !== "frontend_secrets") return;
    row._rtEngagement = "frontend_secrets";
    const deck = document.querySelector("#revealer-deck");
    if (deck) deck.dataset.rtEngagement = "frontend_secrets";
    if (mission.status !== "closed") { ensureSecretRail(row, mission); return; }
    const card = cardOf(row);
    if (card && !card.done) stop(card);
  }
  function secretRailFinalize(row) {
    const card = cardOf(row);
    if (card && !card.done) stop(card);
  }
  return {
    isFrontendSecretAudit, secretRailToolStart, secretRailToolResult, secretRailMission,
    secretRailFinalize,
  };
};
