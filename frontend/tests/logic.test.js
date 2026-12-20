// Run with:  node --test frontend/tests   (no packages needed; also run by backend/tests/test_frontend_logic.py)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { createHandoverLoader, handoverText, linkChoice } = require("../logic.js");

// ---------- helpers ----------
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const issue = (id, title, extra = {}) => ({ issue_id: id, title, location_name: "North Entrance", category: "slippery_surface",
  status: "open", report_count: 1, ...extra });
const cards = (...titles) => ({ unresolved: titles.map((t, n) => issue(`i${n}-${t}`, t)), recent_changes: [],
  suggested_checks: [], relevant_history: [], generated_at: "2026-12-20T00:00:00Z", summary: null, summary_pending: true });
const full = (summary, ...titles) => ({ ...cards(...titles), summary, summary_pending: false });

function loader() {
  const calls = { cards: [], summary: [] };
  const events = [];
  const l = createHandoverLoader({
    fetchCards: () => { const d = deferred(); calls.cards.push(d); return d.promise; },
    fetchSummary: () => { const d = deferred(); calls.summary.push(d); return d.promise; },
    onCards: (h) => events.push(["cards", h]),
    onSummary: (h) => events.push(["summary", h]),
    onSummaryFailed: (h) => events.push(["summary-failed", h]),
    onCardsFailed: (e) => events.push(["cards-failed", e]),
  });
  return { l, calls, events };
}
const tick = () => new Promise((r) => setImmediate(r));
const titles = (h) => h.unresolved.map((i) => i.title);

// ---------- Issue 2: Share always sends the handover on screen ----------
test("fresh cards replace what Share sends, even after an earlier handover was shared", async () => {
  const { l, calls } = loader();
  const first = l.load();
  calls.cards[0].resolve(cards("Ice")); await tick();
  calls.summary[0].resolve(full("Old summary", "Ice")); await first;
  assert.equal(l.shareable().summary, "Old summary");

  const second = l.load(); // refresh: a new issue appeared
  calls.cards[1].resolve(cards("Ice", "Fog")); await tick();
  assert.deepEqual(titles(l.shareable()), ["Ice", "Fog"], "Share uses the new cards straight away");
  assert.equal(l.shareable().summary, null, "and never the summary written for the older list");
  assert.ok(!handoverText(l.shareable()).includes("Old summary"));
  calls.summary[1].resolve(full("New summary", "Ice", "Fog")); await second;
  assert.equal(l.shareable().summary, "New summary");
});

test("while the summary is still being written, Share sends the current cards without a summary", async () => {
  const { l, calls } = loader();
  l.load();
  calls.cards[0].resolve(cards("Ice")); await tick();
  const h = l.shareable();
  assert.ok(h.summary_pending);
  const text = handoverText(h, { from: "Meena", hours: 12 });
  assert.match(text, /\*Ice\*/);
  assert.match(text, /Still needs attention \(1\)/);
});

test("a slow summary from an older refresh never replaces newer cards", async () => {
  const { l, calls, events } = loader();
  const a = l.load();
  calls.cards[0].resolve(cards("Ice")); await tick();
  const b = l.load();
  calls.cards[1].resolve(cards("Ice", "Fog")); await tick();
  calls.summary[0].resolve(full("Stale summary", "Ice")); // the first refresh's summary arrives late
  assert.equal(await a, "stale");
  assert.deepEqual(titles(l.shareable()), ["Ice", "Fog"]);
  assert.ok(!events.some(([k, h]) => k === "summary" && h.summary === "Stale summary"), "never shown");
  calls.summary[1].resolve(full("Fresh summary", "Ice", "Fog"));
  assert.equal(await b, "done");
  assert.equal(l.shareable().summary, "Fresh summary");
});

test("older cards arriving after newer ones are dropped", async () => {
  const { l, calls } = loader();
  const a = l.load();
  const b = l.load();
  calls.cards[1].resolve(cards("Ice", "Fog")); await tick();
  calls.cards[0].resolve(cards("Ice"));
  assert.equal(await a, "stale");
  assert.deepEqual(titles(l.shareable()), ["Ice", "Fog"]);
  calls.summary[0].resolve(full("S", "Ice", "Fog")); await b;
});

test("a failed summary keeps the current cards for Share, with no summary", async () => {
  const { l, calls, events } = loader();
  const p = l.load();
  calls.cards[0].resolve(cards("Ice", "Fog")); await tick();
  calls.summary[0].reject(new Error("AI busy"));
  assert.equal(await p, "summary-failed");
  const h = l.shareable();
  assert.deepEqual(titles(h), ["Ice", "Fog"]);
  assert.ok(h.summary_failed && !h.summary_pending);
  assert.ok(!handoverText(h).includes("null"));
  assert.equal(events.at(-1)[0], "summary-failed");
});

test("failed summary after an earlier good one doesn't bring the old summary back", async () => {
  const { l, calls } = loader();
  const a = l.load();
  calls.cards[0].resolve(cards("Ice")); await tick();
  calls.summary[0].resolve(full("Ice only", "Ice")); await a;
  const b = l.load();
  calls.cards[1].resolve(cards("Ice", "Fog")); await tick();
  calls.summary[1].reject(new Error("timeout")); await b;
  assert.ok(!handoverText(l.shareable()).includes("Ice only"));
  assert.deepEqual(titles(l.shareable()), ["Ice", "Fog"]);
});

test("if a refresh fails, the handover on screen stays shareable and stops waiting for its summary", async () => {
  const { l, calls, events } = loader();
  l.load();
  calls.cards[0].resolve(cards("Ice")); await tick(); // summary still pending
  const b = l.load();
  calls.cards[1].reject(new Error("offline"));
  assert.equal(await b, "cards-failed");
  const h = l.shareable();
  assert.deepEqual(titles(h), ["Ice"]);
  assert.ok(!h.summary_pending && h.summary_failed, "no endless spinner");
  assert.ok(events.some(([k]) => k === "cards-failed"));
  calls.summary[0].resolve(full("Late", "Ice")); await tick(); // the replaced refresh's summary is ignored
  assert.notEqual(l.shareable().summary, "Late");
});

test("share text keeps its format", () => {
  const h = full("All quiet except the steps.", "Ice on North Entrance steps");
  h.unresolved[0].last_action = "Salted at 6";
  h.suggested_checks = [{ issue_id: h.unresolved[0].issue_id, check: "Check the steps at 7" }];
  h.recent_changes = [{}];
  const text = handoverText(h, { icons: { slippery_surface: "🧊" }, labels: { open: "Open" }, from: "Meena", hours: 12, url: "https://x/" });
  assert.equal(text, [
    "❄️ *Shift handover* · Pine Ridge Campus", "2026-12-20T00:00:00Z · from Meena", "",
    "All quiet except the steps.", "",
    "*Still needs attention (1)*",
    "1. 🧊 *Ice on North Entrance steps*: North Entrance (Open, reported 1×)",
    "   Latest action: Salted at 6", "   ➜ Check the steps at 7", "",
    "1 update in the last 12 h.", "Full history: https://x/"].join("\n"));
});

// ---------- Issue 3: which issue a report joins ----------
const link = (id, title, place, extra = {}) => ({ issue_id: id, title, location_name: place, status: "open",
  category: "slippery_surface", same_category: true, would_reopen: false, ...extra });
const dupe = (id, title, decision, similarity, reason, extra = {}) => ({ issue_id: id, title, decision, similarity, reason, method: "similarity", ...extra });

test("a likely duplicate at the chosen place is selected, with its evidence", () => {
  const links = [link("ne", "Ice on North Entrance steps", "North Entrance")];
  const c = linkChoice({ dupe: dupe("ne", "Ice on North Entrance steps", "likely", 0.9, "both describe ice"), links, placeName: "North Entrance" });
  assert.equal(c.preselect, "ne");
  assert.match(c.note, /Same problem as <b>Ice on North Entrance steps<\/b> \(90% match: both describe ice\)/);
});

test("a matching category alone never selects an issue", () => {
  const links = [link("ne", "Ice on North Entrance steps", "North Entrance")];
  const c = linkChoice({ dupe: null, links, placeName: "North Entrance" });
  assert.equal(c.preselect, "");
  assert.match(c.note, /choose it under "Add to"/);
});

test("a duplicate for another place (the old location) is never shown or selected", () => {
  const links = [link("ne", "Ice on North Entrance steps", "North Entrance")];
  const old = dupe("fog", "Fog at the loading area", "likely", 0.9, "both describe fog");
  const c = linkChoice({ dupe: old, links, placeName: "North Entrance" });
  assert.equal(c.preselect, "");
  assert.ok(!c.note.includes("loading area"));
});

test("a place with no matching issues: nothing selected and no old explanation", () => {
  const c = linkChoice({ dupe: null, links: [], placeName: "Library" });
  assert.deepEqual(c, { preselect: "", note: "" });
});

test("several candidates: the duplicate check's pick wins, not the first of the type", () => {
  const links = [link("a", "Lamp post dead", "Main Walkway", { category: "lighting" }),
    link("b", "Lights flickering", "Main Walkway", { category: "lighting" })];
  const c = linkChoice({ dupe: dupe("b", "Lights flickering", "possible", 0.6, "both describe flickering"), links, placeName: "Main Walkway" });
  assert.equal(c.preselect, "b");
  assert.match(c.note, /Might be the same problem as <b>Lights flickering<\/b>/);
});

test("a different problem starts a new issue", () => {
  const links = [link("ne", "Ice on North Entrance steps", "North Entrance")];
  const c = linkChoice({ dupe: dupe("ne", "Ice on North Entrance steps", "new", 0.35,
    "this report is about wet floor; that issue is about ice; the report says the ice is gone, so that issue may be resolved"),
  links, placeName: "North Entrance" });
  assert.equal(c.preselect, "");
  assert.match(c.note, /different problem/);
  assert.match(c.note, /the ice is gone/);
});

test("a report that the condition cleared joins the issue as an update and suggests resolving", () => {
  const links = [link("fog", "Fog at the loading area", "Loading Area", { category: "low_visibility" })];
  const c = linkChoice({ dupe: dupe("fog", "Fog at the loading area", "likely", 0.95, "the report says the fog has cleared: an update to that issue", { clears: true }),
    links, placeName: "Loading Area" });
  assert.equal(c.preselect, "fog");
  assert.match(c.note, /has cleared/);
  assert.match(c.note, /Resolved/);
});

test('"A new issue" chosen by hand is kept', () => {
  const links = [link("ne", "Ice on North Entrance steps", "North Entrance")];
  const c = linkChoice({ dupe: dupe("ne", "Ice on North Entrance steps", "likely", 0.9, "both describe ice"), links,
    placeName: "North Entrance", keepNew: true });
  assert.equal(c.preselect, "");
  assert.match(c.note, /You chose "A new issue"/);
});

test("a resolved problem reported back again reopens only with that evidence", () => {
  const links = [link("w", "Frost on the Main Walkway", "Main Walkway", { status: "resolved", would_reopen: true })];
  assert.equal(linkChoice({ links, placeName: "Main Walkway", sourceText: "frost on the walkway again" }).preselect, "w");
  assert.equal(linkChoice({ links, placeName: "Main Walkway", sourceText: "frost on the walkway" }).preselect, "");
  assert.equal(linkChoice({ links, placeName: "Main Walkway", sourceText: "frost again", keepNew: true }).preselect, "");
});

test("notes escape titles and reasons", () => {
  const links = [link("x", "<img src=x>", "North Entrance")];
  const c = linkChoice({ dupe: dupe("x", "<img src=x>", "likely", 0.9, "<b>"), links, placeName: "North Entrance" });
  assert.ok(!c.note.includes("<img"));
});
