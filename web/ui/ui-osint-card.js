/* SPDX-License-Identifier: AGPL-3.0-only */
/* OSINT recon card (passive intel gathering): app.js calls this where the section used
   to be, passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["osint-card"] = ({ stepCard }) => {
  // Only passive lookups summon this card. It counts what each kind of source gave.
  const OSINT_CATS = [
    { key: "registry", label: "Registry", tools: ["recon_rdap"] },
    { key: "dns", label: "Mail and name servers", tools: ["recon_dns"] },
    { key: "certs", label: "Certificates", tools: ["recon_subdomains"] },
    { key: "records", label: "Public record",
      tools: ["recon_web_archive", "recon_shodan", "recon_cve_match", "web_search"] },
  ];
  function osintCatForTool(name) {
    if (!name) return null;
    if (name.startsWith("mcp_osint")) return "records";
    for (const c of OSINT_CATS) if (c.tools.includes(name)) return c.key;
    return null;
  }
  // The card lives in #revealer-deck while the turn runs, then in the chat row.
  const cardOf = (row) => (row?.querySelector(".osint-card") || document.querySelector("#revealer-deck .osint-card"))?._card || null;
  // Best-effort "how much did this source return": biggest array or a count-ish
  // number in the result. Falls back to 1 (one source queried, nothing counted).
  function osintFindingCount(res) {
    if (!res || typeof res !== "object" || res.error) return 0;
    let best = 0, counted = false;
    for (const k of ["count", "total", "found", "matches", "hits", "records"]) {
      if (typeof res[k] === "number") { best = Math.max(best, res[k]); counted = true; }
    }
    for (const v of Object.values(res)) if (Array.isArray(v)) best = Math.max(best, v.length);
    return best > 0 || counted ? best : 1;
  }
  function isPassiveOsint(row) {
    return row?._rtEngagement === "passive_osint"
      || document.querySelector("#revealer-deck")?.dataset.rtEngagement === "passive_osint";
  }
  function ensureOsintCard(row, mission = {}) {
    if (!row) return null;
    const made = cardOf(row);
    if (made) {
      made.who(mission.target);
      return made;
    }
    const card = stepCard.create({
      name: "osint-card", kind: "Passive intelligence", who: mission.target || "Public sources",
      parts: { kind: "oc-kicker", who: "oc-target-title", state: "oc-live-text" },
    });
    card.counts = new Map();      // source kind -> records, once it was asked
    card.state("Collecting");
    const deck = document.getElementById("revealer-deck");
    const toolStack = row.querySelector(".tool-stack");
    if (deck) {
      card.el.classList.add("revealer-card");
      deck.appendChild(card.el);
    } else if (toolStack?.parentNode) toolStack.parentNode.insertBefore(card.el, toolStack);
    else row.appendChild(card.el);
    return card;
  }
  function osintCardToolStart(row, name, args, callId) {
    if (!isPassiveOsint(row) || !osintCatForTool(name)) return;
    ensureOsintCard(row)?.start(stepCard.describe(name, args), { key: callId, tool: name });
  }
  function osintCardToolResult(row, name, res, callId) {
    const cat = osintCatForTool(name);
    const card = cat && cardOf(row);
    if (!card || card.done) return;
    const failed = !!(res?.error || res?.ok === false);
    const n = failed ? 0 : osintFindingCount(res);
    card.finish(failed ? stepCard.outcome(name, res) : { text: n ? stepCard.plural(n, "record") : "nothing" }, { key: callId, tool: name });
    card.counts.set(cat, (card.counts.get(cat) || 0) + n);
    const total = [...card.counts.values()].reduce((a, b) => a + b, 0);
    card.sum(total ? stepCard.plural(total, "record") : "");
  }
  function osintCardFinalize(row) {
    const card = cardOf(row);
    if (!card || card.done) return;
    const rows = OSINT_CATS.filter(c => card.counts.has(c.key))
      .map(c => ({ text: c.label, n: card.counts.get(c.key) }))
      .sort((a, b) => b.n - a.n)
      .map(({ text, n }) => ({ text, result: n ? String(n) : "nothing" }));
    card.settle(rows.length ? rows : [{ text: "Stopped before any source answered" }], rows.length ? "Done" : "Stopped");
  }

  function passiveIntelMission(row, mission) {
    if (!row || mission?.engagement !== "passive_osint") return;
    row._rtEngagement = "passive_osint";
    const deck = document.querySelector("#revealer-deck");
    if (deck) deck.dataset.rtEngagement = "passive_osint";
    if (mission.status === "closed") osintCardFinalize(row);
    else ensureOsintCard(row, mission);
  }
  return {
    isPassiveOsint, osintCardToolStart, osintCardToolResult, osintCardFinalize, passiveIntelMission,
  };
};
