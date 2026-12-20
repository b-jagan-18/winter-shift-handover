// Page logic with no DOM: which handover Share sends, which refresh wins, and which issue a report
// joins. Kept apart from app.js so it can be tested with Node's built-in test runner (frontend/tests).
"use strict";
(function (root) {
  // ---------- handover refreshes ----------
  // Cards first, then the AI summary. Only the newest refresh may change what is shown or shared: an
  // older answer that arrives late is dropped. What Share sends is always what the screen shows.
  function createHandoverLoader({ fetchCards, fetchSummary, onCards, onSummary, onSummaryFailed, onCardsFailed }) {
    let seq = 0;
    let current = null; // the handover on screen; Share sends exactly this

    async function load(...args) {
      const mine = ++seq;
      let cards;
      try {
        cards = await fetchCards(...args);
      } catch (err) {
        if (mine !== seq) return "stale";
        // The screen keeps the last handover. If its summary was still being written by a refresh
        // that this one replaced, that summary will never arrive: say so instead of spinning forever.
        if (current && current.summary_pending) {
          current = { ...current, summary_pending: false, summary: null, summary_failed: true };
          onSummaryFailed?.(current);
        }
        onCardsFailed?.(err, current);
        return "cards-failed";
      }
      if (mine !== seq) return "stale";
      current = { ...cards, summary: null, summary_pending: true };
      onCards?.(current);
      let full;
      try {
        full = await fetchSummary(...args);
      } catch (err) {
        if (mine !== seq) return "stale";
        current = { ...current, summary_pending: false, summary_failed: true };
        onSummaryFailed?.(current, err);
        return "summary-failed";
      }
      if (mine !== seq) return "stale";
      current = { ...full, summary_pending: false };
      onSummary?.(current);
      return "done";
    }
    return { load, shareable: () => current };
  }

  // ---------- share text ----------
  // The summary is included only once it has arrived for these cards; until then the list alone.
  function handoverText(h, { icons = {}, labels = {}, when = (s) => s, from = "", hours = "", url = "" } = {}) {
    const checks = (id) => (h.suggested_checks || []).filter((c) => c.issue_id === id);
    const lines = ["❄️ *Shift handover* · Pine Ridge Campus", `${when(h.generated_at)} · from ${from}`, ""];
    if (h.summary && !h.summary_pending && !h.summary_failed) lines.push(h.summary, "");
    const open = h.unresolved || [];
    if (open.length) {
      lines.push(`*Still needs attention (${open.length})*`);
      open.forEach((i, n) => {
        lines.push(`${n + 1}. ${icons[i.category] || "📝"} *${i.title}*: ${i.location_name} (${labels[i.status] || i.status}, reported ${i.report_count}×)`);
        if (i.last_action) lines.push(`   Latest action: ${i.last_action}`);
        if (i.last_concern) lines.push(`   ⚠️ Concern: ${i.last_concern}`);
        checks(i.issue_id).forEach((c) => lines.push(`   ➜ ${c.check}`));
      });
    } else lines.push("✅ Nothing open.");
    const n = (h.recent_changes || []).length;
    lines.push("", `${n} update${n === 1 ? "" : "s"} in the last ${hours} h.`, `Full history: ${url}`);
    return lines.join("\n");
  }

  // ---------- which issue a report joins ----------
  // One rule for the first draft and for a location chosen by hand. An issue is chosen for the worker
  // only on evidence: the duplicate check says it's likely or possibly the same problem, or the report
  // says a resolved problem is back. A matching category alone never chooses an issue. Only issues at
  // the chosen place count. keepNew: the worker chose "A new issue" by hand, and that stays.
  const escHtml = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const AGAIN_RE = /\b(again|back|returned|came back|phir se|fir se)\b/i;

  function linkChoice({ dupe = null, links = [], placeName = "", sourceText = "", keepNew = false }, esc = escHtml) {
    const here = placeName ? links.filter((l) => l.location_name === placeName) : [];
    const same = here.filter((l) => l.same_category && !l.would_reopen);
    const reopen = here.find((l) => l.same_category && l.would_reopen);
    const chosenNew = ` You chose "A new issue": choose it under "Add to" if it's the same.`;
    if (dupe && placeName && here.some((l) => l.issue_id === dupe.issue_id)) {
      const pct = Math.round(dupe.similarity * 100);
      const why = `${pct}% ${dupe.method === "ai" ? "AI check" : "match"}: ${esc(dupe.reason)}`;
      const title = `<b>${esc(dupe.title)}</b>`;
      if (dupe.decision === "new") {
        return { preselect: "", note: `Looks like a <b>different problem</b> from ${esc(dupe.title)} (${why}), so it will start a new issue. Choose that issue under "Add to" if it's the same.` };
      }
      if (keepNew) return { preselect: "", note: `${dupe.decision === "likely" ? "Looks like" : "Might be"} the same problem as ${title} (${why}).${chosenNew}` };
      if (dupe.clears) {
        return { preselect: dupe.issue_id, note: `This says the problem in ${title} has cleared (${why}). It will be added to that issue's history: set the status to Resolved if it's fixed. Choose "A new issue" if it's something else.` };
      }
      if (dupe.decision === "likely") return { preselect: dupe.issue_id, note: `Same problem as ${title} (${why}). It will be added to that issue's history.` };
      return { preselect: dupe.issue_id, note: `Might be the same problem as ${title} (${why}). Check "Add to": choose "A new issue" if it's different.` };
    }
    if (same.length) return { preselect: "", note: `${esc(placeName)} already has <b>${esc(same[0].title)}</b> open. If this is the same problem, choose it under "Add to".` };
    if (!placeName) {
      const elsewhere = links.find((l) => l.same_category && !l.would_reopen);
      if (elsewhere) return { preselect: "", note: `If it's ${esc(elsewhere.location_name)}, this may be a follow-up to <b>${esc(elsewhere.title)}</b>: choose it under "Add to".` };
      return { preselect: "", note: "" };
    }
    if (reopen && AGAIN_RE.test(sourceText) && !keepNew) {
      return { preselect: reopen.issue_id, note: `You said it's back, so this will <b>reopen "${esc(reopen.title)}"</b> and keep its history. Choose "A new issue" if it's something different.` };
    }
    if (reopen) return { preselect: "", note: `A resolved issue of this kind exists here (<b>${esc(reopen.title)}</b>). Choose it under "Add to" to reopen it, or keep "A new issue".` };
    return { preselect: "", note: "" };
  }

  const api = { createHandoverLoader, handoverText, linkChoice };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WSH = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
