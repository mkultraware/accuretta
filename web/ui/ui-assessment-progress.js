/* SPDX-License-Identifier: AGPL-3.0-only */
/* security assessment progress: app.js calls this where the section used to be,
   passing in the names it uses and taking back the ones it shares. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["assessment-progress"] = ({
  isFrontendSecretAudit, isPassiveOsint, stepCard,
}) => {
  const TOOLS = new Set([
    "http_request", "observe_response", "rt_browser", "rt_access_check", "jwt_tool", "sql_injection", "fuzz",
    "batch_probe", "tcp_send", "cors_probe", "encode_decode", "scan_js_secrets", "validate_finding",
    "review_finding", "compare_evidence", "record_finding", "sandbox_sqlmap", "sandbox_nmap", "rt_generate_report",
    // its own scripts and lookups during a test are steps too
    "run_python", "powershell", "sandbox_shell", "web_fetch", "web_search",
  ]);
  const shows = (name) => !!name && (TOOLS.has(name) || name.startsWith("recon_"));

  const SEVERITY = ["critical", "high", "medium", "low", "info"];
  const CONFIRMED = new Set(["validated", "reproduced"]);
  const serious = (f) => SEVERITY.indexOf(f.severity) < 3;
  const LIST_MAX = 8;

  function isAttackRailEnabled(row) {
    return row?._attackRailEnabled === true;
  }
  const railOf = (row) => row?.querySelector(".attack-rail") || document.querySelector("#revealer-deck .attack-rail");
  const cardOf = (row) => railOf(row)?._card || null;

  function ensureAttackRail(row, mission = {}) {
    if (!row || !isAttackRailEnabled(row)) return null;
    const made = cardOf(row);
    if (made) {
      made.who(mission.target);
      return made;
    }
    const card = stepCard.create({
      name: "attack-rail", kind: "Security assessment", who: mission.target || "Authorized engagement",
      parts: { kind: "ar-kicker", who: "ar-target-title", state: "ar-state-text" },
    });
    card.findings = new Map();
    card.access = 0;
    card.state("In progress");
    const deck = document.getElementById("revealer-deck");
    const toolStack = row.querySelector(".tool-stack");
    if (deck) {
      card.el.classList.add("revealer-card");
      deck.appendChild(card.el);
    } else if (toolStack?.parentNode) toolStack.parentNode.insertBefore(card.el, toolStack);
    else row.appendChild(card.el);
    return card;
  }

  // Confirmed ones count as findings; the rest wait for proof and say so.
  function findingRow(f) {
    const sure = CONFIRMED.has(f.status);
    return { text: f.title, strong: sure, result: sure ? f.severity : "unconfirmed",
      tone: sure ? (serious(f) ? "hot" : "") : "warm" };
  }
  function count(card) {
    const all = [...card.findings.values()];
    const sure = all.filter(f => CONFIRMED.has(f.status));
    if (sure.length) card.sum(stepCard.plural(sure.length, "finding"), sure.some(serious) ? "hot" : "");
    else card.sum(all.length ? `${all.length} unconfirmed` : "", "warm");
  }
  function finding(card, result) {
    const f = result?.finding;
    if (!f?.id || !f.title) return;
    const before = card.findings.get(f.id);
    const now = { title: String(f.title), severity: String(f.severity || "info"), status: String(f.status || "candidate") };
    if (now.status === "false_positive" || now.status === "mitigated") {
      card.findings.delete(f.id);
      card.note(now.title, { result: now.status === "mitigated" ? "fixed" : "false alarm" });
    } else {
      card.findings.set(f.id, now);
      if (!before || before.status !== now.status || before.severity !== now.severity) card.note(now.title, findingRow(now));
    }
    count(card);
  }

  function settle(card, last, state) {
    const rank = (f) => (CONFIRMED.has(f.status) ? 0 : 10) + Math.max(0, SEVERITY.indexOf(f.severity));
    const found = [...card.findings.values()].sort((a, b) => rank(a) - rank(b));
    const rows = found.slice(0, LIST_MAX).map(findingRow);
    if (found.length > LIST_MAX) rows.push({ text: `And ${found.length - LIST_MAX} more`, result: "in the report" });
    if (card.access) rows.unshift({ text: "Access confirmed", strong: true, tone: "hot", result: card.access > 1 ? `${card.access} times` : "" });
    if (!rows.length) rows.push({ text: "No confirmed findings" });
    card.settle([...rows, last], state);
  }

  function attackRailToolStart(row, name, args, callId) {
    if (!isAttackRailEnabled(row) || !shows(name) || isPassiveOsint(row) || isFrontendSecretAudit(row)) return;
    const card = ensureAttackRail(row);
    if (!card || name === "record_finding") return;
    card.start(stepCard.describe(name, args), { key: callId, tool: name });
    card.state("In progress");
  }
  function attackRailToolResult(row, name, result, callId) {
    if (!isAttackRailEnabled(row) || !shows(name) || isFrontendSecretAudit(row)) return;
    const card = cardOf(row);
    if (!card) return;
    if (name === "record_finding") { finding(card, result); return; }
    card.finish(stepCard.outcome(name, result), { key: callId, tool: name });
    if (result?.scope_blocked) card.state("Blocked by scope rules");
    if (name === "rt_generate_report" && result?.mission_status === "closed") {
      const open = Math.max(0, Number(result.unresolved_planned_checks) || 0);
      settle(card, { text: "Report ready", result: open ? `${stepCard.plural(open, "check")} unresolved` : "" }, "Report ready");
    }
  }
  function attackRailMission(row, mission) {
    if (!isAttackRailEnabled(row)) return;
    const closed = mission?.status === "closed";
    if (closed && !cardOf(row)) return;       // a talk about a finished run needs no card
    const card = ensureAttackRail(row, mission || {});
    if (closed) settle(card, { text: mission.report ? "Report ready" : "Closed" }, mission.report ? "Report ready" : "Closed");
  }
  function attackRailFinalize(row) {
    if (!isAttackRailEnabled(row)) return;
    const card = cardOf(row);
    if (card && !card.done) settle(card, { text: "Stopped before report" }, "Stopped before report");
  }
  function attackRailBreach(row, stage) {
    if (!isAttackRailEnabled(row)) return;
    const card = cardOf(row);
    if (!card) return;
    card.access = Math.max(card.access, parseInt(stage, 10) || 1);
    card.note("Access confirmed", { strong: true, tone: "hot", result: "" });
  }
  function attackRailNote(row, text) {
    ensureAttackRail(row)?.note(text);
  }
  return {
    isAttackRailEnabled, attackRailToolStart, attackRailToolResult,
    attackRailMission, attackRailFinalize, attackRailBreach, attackRailNote,
  };
};
