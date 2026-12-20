"use strict";
const API = window.WSH_API || "/api";
const CATEGORIES = {
  slippery_surface: "Slippery surface (ice, frost, wet floor)", low_visibility: "Low visibility (fog)",
  heating: "Heating / hot water", plumbing: "Pipes and taps (frozen, burst, leaking)", supplies: "Supplies running low",
  lighting: "Lighting", other: "Other",
};
const CATEGORY_ICON = {
  slippery_surface: "🧊", low_visibility: "☁️", heating: "🔥", plumbing: "🚰", supplies: "📦", lighting: "💡", other: "📝",
};
const STATUS_LABEL = { open: "Open", monitoring: "Monitoring", resolved: "Resolved" };
const ENGINE_LABEL = { bedrock: "Amazon Bedrock", gemini: "Google Gemini" };
const engineName = (e) => ENGINE_LABEL[e] || (e && e !== "rules" ? e : "");

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : `r-${Date.now()}-${Math.random().toString(16).slice(2)}`);

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) + " IST";
}
function ago(iso) {
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const m = Math.max(0, Math.round((Date.now() - t) / 60000));
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} days ago`;
}
const badge = (s) => `<span class="badge ${esc(s)}">${esc(STATUS_LABEL[s] || s)}</span>`;

let locations = [];
let draft = null;
let issuePick = ""; // what the worker chose under "Add to" by hand: "new", "issue", or "" (nothing yet)
let placeSeq = 0; // location checks: only the newest may change the form
let issueFilter = "";

// ---------- network ----------
const TIMEOUT_MS = 25000;
class ApiError extends Error {
  constructor(message, { status = 0, unsure = false } = {}) { super(message); this.status = status; this.unsure = unsure; }
}
async function api(method, path, body) {
  let res;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  try {
    res = await fetch(API + path, {
      method, headers: { "content-type": "application/json" }, signal: ctrl.signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    // unsure: the server may have done the work even though we never heard back
    if (err.name === "AbortError") throw new ApiError("The server is taking too long. Try again.", { unsure: true });
    $("#offline").hidden = false;
    throw new ApiError("Can't reach the server. Check your connection and try again.", { unsure: true });
  } finally { clearTimeout(timer); }
  $("#offline").hidden = true;
  const data = await res.json().catch(() => ({}));
  if (res.ok) return data;
  const s = res.status;
  if (s === 429) throw new ApiError("Too many requests right now. Wait a few seconds and try again.", { status: s });
  if (s === 503 || s === 504) throw new ApiError("The server took too long to answer. Try again.", { status: s, unsure: true });
  if (s >= 500) throw new ApiError("The server hit a problem. Try again in a moment.", { status: s, unsure: true });
  throw new ApiError(data.error ? capitalise(data.error) + "." : `Something went wrong (${s}). Try again.`, { status: s });
}
window.addEventListener("offline", () => { $("#offline").hidden = false; });
window.addEventListener("online", () => { $("#offline").hidden = true; loadHandover(); });
const capitalise = (s) => s.charAt(0).toUpperCase() + s.slice(1);

let toastTimer;
function toast(msg, bad) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = bad ? "show bad" : "show";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.className = ""), bad ? 5000 : 3000);
}
async function busy(btn, fn) {
  if (btn.disabled) return;
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = `<span class="spin" aria-hidden="true"></span>${btn.dataset.busy || "Working…"}`;
  try { return await fn(); } finally { btn.disabled = false; btn.innerHTML = label; }
}

// ---------- name (kept on this device) ----------
try { const saved = localStorage.getItem("wsh-author"); if (saved) $("#author").value = saved; } catch { /* private mode */ }
$("#author").addEventListener("change", () => { try { localStorage.setItem("wsh-author", $("#author").value.trim()); } catch { /* ignore */ } });
const author = () => $("#author").value.trim() || "Anonymous";

// ---------- tabs ----------
function showTab(name) {
  $$(".tabs button").forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === name));
  if (name === "issues") loadIssues();
  if (name === "handover") loadHandover();
  window.scrollTo({ top: 0 });
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------- shared rendering ----------
function updateLine(u) {
  const kind = u.kind === "status" ? "✔️" : "📝";
  return `<li>
    <div><span aria-hidden="true">${kind}</span> <b>${esc(u.location_name || "")}</b>${u.location_name ? " · " : ""}${esc(u.observation)}</div>
    ${u.action_taken ? `<div class="muted">Action: ${esc(u.action_taken)}${u.action_time ? ` (${esc(u.action_time)})` : ""}</div>` : ""}
    ${u.remaining_concern ? `<div class="warn">Concern: ${esc(u.remaining_concern)}</div>` : ""}
    <div class="meta">${esc(u.author)} · ${when(u.created_at)} · ${badge(u.status_after)}</div></li>`;
}

function statusButtons(i) {
  const btns = [`<button type="button" class="ghost" data-open="${esc(i.issue_id)}">History</button>`];
  if (i.status === "open") btns.push(`<button type="button" class="ghost" data-status="${esc(i.issue_id)}" data-to="monitoring" data-title="${esc(i.title)}">Checked, keep watching</button>`);
  if (i.status !== "resolved") btns.push(`<button type="button" class="ok" data-status="${esc(i.issue_id)}" data-to="resolved" data-title="${esc(i.title)}">Resolved</button>`);
  else btns.push(`<button type="button" class="ghost" data-status="${esc(i.issue_id)}" data-to="open" data-title="${esc(i.title)}">Reopen</button>`);
  return `<div class="row actions">${btns.join("")}</div>`;
}

// ---------- start of shift ----------
// Cards first (a fraction of a second), then the AI summary. The loader (logic.js) drops any answer
// from an older refresh, and what Share sends is always the handover on screen.
const handover = WSH.createHandoverLoader({
  fetchCards: (hours) => api("POST", "/handover", { hours, summary: false }),
  fetchSummary: (hours) => api("POST", "/handover", { hours }),
  onCards: (h) => { $("#handover-out").dataset.loaded = "1"; $("#share-handover").hidden = false; renderHandover(h); setOpenCount(h.unresolved.length); },
  onSummary: (h) => { renderHandover(h); setOpenCount(h.unresolved.length); },
  onSummaryFailed: () => {
    const box = $("#handover-out .summary");
    if (box) {
      box.classList.remove("pending");
      box.innerHTML = `<div class="label">Summary for the incoming crew</div><span class="muted">The summary isn't available right now. The list below is up to date.</span>`;
    }
  },
  onCardsFailed: (err) => {
    const out = $("#handover-out");
    if (!out.dataset.loaded) {
      out.innerHTML = `<div class="empty">Couldn't load the handover. ${esc(err.message)}
        <div><button type="button" class="ghost" data-reload="handover">Try again</button></div></div>`;
    }
    toast(out.dataset.loaded ? `${err.message} Showing the last handover you loaded.` : err.message, true);
  },
});
function loadHandover() {
  const out = $("#handover-out");
  if (!out.dataset.loaded) out.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div>`;
  return handover.load(Number($("#hours").value));
}

function renderHandover(h) {
  const checks = (id) => h.suggested_checks.filter((c) => c.issue_id === id);
  const hours = esc($("#hours").value);
  $("#handover-out").innerHTML = `
    <div class="summary${h.summary_pending ? " pending" : ""}"><div class="label">Summary for the incoming crew${engineName(h.engine) ? ` · AI: ${esc(engineName(h.engine))}` : ""}</div>${h.summary_pending
      ? `<span class="muted"><span class="spin" aria-hidden="true"></span>Writing the summary… the list below is already up to date.</span>`
      : h.summary_failed ? `<span class="muted">The summary isn't available right now. The list below is up to date.</span>` : esc(h.summary)}</div>
    <h3>Still needs attention <span class="muted">(${h.unresolved.length})</span></h3>
    ${h.unresolved.map((i) => `<article class="card cat-${esc(i.category)}">
      <div class="card-head"><span class="cat" aria-hidden="true">${CATEGORY_ICON[i.category] || "📝"}</span>
        <div><b>${esc(i.title)}</b><div class="muted small">${esc(i.location_name)} · reported ${i.report_count}× · updated ${ago(i.updated_at)}</div></div>
        ${badge(i.status)}</div>
      ${i.last_action ? `<div>Latest action: ${esc(i.last_action)}</div>` : ""}
      ${i.last_concern ? `<div class="warn">Concern: ${esc(i.last_concern)}</div>` : ""}
      ${checks(i.issue_id).length ? `<ul class="checks">${checks(i.issue_id).map((c) => `<li>${esc(c.check)}</li>`).join("")}</ul>` : ""}
      ${statusButtons(i)}
    </article>`).join("") || `<div class="empty">✅ Nothing open. Enjoy the quiet shift.</div>`}
    <details ${h.recent_changes.length ? "open" : ""}><summary>Changes in the last ${hours} hours (${h.recent_changes.length})</summary>
      <ul class="updates">${h.recent_changes.map(updateLine).join("") || "<li class='muted'>No changes in this window.</li>"}</ul></details>
    <details><summary>Earlier history of open issues (${h.relevant_history.length})</summary>
      <ul class="updates">${h.relevant_history.map(updateLine).join("") || "<li class='muted'>No earlier history.</li>"}</ul></details>
    <p class="muted small">Generated ${when(h.generated_at)}.</p>`;
}

$("#make-handover").addEventListener("click", (e) => busy(e.currentTarget, loadHandover));

// ---------- share the handover (crews pass it on in their WhatsApp group) ----------
const handoverText = (h) => WSH.handoverText(h, {
  icons: CATEGORY_ICON, labels: STATUS_LABEL, when, from: author(), hours: $("#hours").value,
  url: `${location.origin}${location.pathname}`,
});
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall back below */ }
  const ta = Object.assign(document.createElement("textarea"), { value: text });
  ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.append(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove();
  return ok;
}
$("#share-handover").addEventListener("click", async () => {
  const h = handover.shareable();
  if (!h) return;
  const text = handoverText(h);
  if (navigator.share && matchMedia("(pointer: coarse)").matches) {
    try { await navigator.share({ title: "Shift handover", text }); return; }
    catch (err) { if (err.name === "AbortError") return; } // closed the share sheet: nothing to do
  }
  if (await copyText(text)) toast("Handover copied. Paste it into your crew's group chat.");
  else toast("Couldn't copy here. Select the summary and copy it by hand.", true);
});
$("#hours").addEventListener("change", loadHandover);

function setOpenCount(n) {
  const c = $("#open-count");
  c.textContent = n;
  c.hidden = !n;
}

// ---------- status changes (dialog, not a browser pop-up) ----------
// One question at a time. The answer is cleared on every open, so closing the dialog with Esc,
// a tap outside or Cancel can never reuse an earlier "Save" and change an issue by mistake.
let statusAnswer = null;
$("#status-dialog").addEventListener("close", () => {
  const dlg = $("#status-dialog"), answer = statusAnswer;
  statusAnswer = null;
  answer?.(dlg.returnValue === "ok" ? $("#status-note").value.trim() : null);
});
function askStatus(title, to) {
  const dlg = $("#status-dialog");
  statusAnswer?.(null); // a question left open earlier counts as cancelled
  statusAnswer = null;
  dlg.returnValue = "";
  $("#status-title").textContent = to === "resolved" ? "Mark as resolved" : to === "open" ? "Reopen issue" : "Checked: keep watching";
  $("#status-issue").textContent = title;
  $("#status-note").value = "";
  $("#status-ok").textContent = to === "resolved" ? "Mark resolved" : to === "open" ? "Reopen" : "Save";
  return new Promise((resolve) => {
    statusAnswer = resolve;
    if (!dlg.open) dlg.showModal();
    $("#status-note").focus();
  });
}

document.addEventListener("click", async (e) => {
  const reload = e.target.closest("[data-reload]");
  if (reload) return reload.dataset.reload === "issues" ? loadIssues() : loadHandover();
  const open = e.target.closest("[data-open]");
  if (open) { open.dataset.busy = "Loading…"; return busy(open, () => showIssue(open.dataset.open)); }
  const st = e.target.closest("[data-status]");
  if (!st) return;
  const note = await askStatus(st.dataset.title, st.dataset.to);
  if (note === null) return;
  await busy(st, async () => {
    try {
      await api("POST", `/issues/${encodeURIComponent(st.dataset.status)}/status`,
        { status: st.dataset.to, note, author: author(), request_id: uuid() });
      toast(st.dataset.to === "resolved" ? "Marked resolved" : st.dataset.to === "open" ? "Reopened" : "Saved: keep watching");
    } catch (err) {
      toast(err.unsure ? `${err.message} Check the issue before changing it again.` : err.message, true);
    }
  });
  loadHandover();
  if ($("#issues").classList.contains("active")) loadIssues();
});

async function showIssue(id) {
  try {
    const d = await api("GET", `/issues/${encodeURIComponent(id)}`);
    const i = d.issue;
    $("#issue-detail").innerHTML = `<h2 id="issue-title">${CATEGORY_ICON[i.category] || ""} ${esc(i.title)} ${badge(i.status)}</h2>
      <p class="muted">${esc(i.location_name)} · ${esc(CATEGORIES[i.category] || i.category)} · reported ${i.report_count}×</p>
      <ol class="timeline">${d.timeline.map(updateLine).join("") || "<li class='muted'>No updates yet.</li>"}</ol>`;
    $("#issue-dialog").showModal();
  } catch (err) { toast(err.message, true); }
}

// ---------- issues ----------
async function loadIssues() {
  const list = $("#issue-list");
  if (!list.dataset.loaded) list.innerHTML = `<div class="skeleton"></div>`;
  try {
    const all = await api("GET", "/issues");
    list.dataset.loaded = "1";
    setOpenCount(all.filter((i) => i.status !== "resolved").length);
    const shown = issueFilter ? all.filter((i) => i.status === issueFilter) : all;
    list.innerHTML = shown.map((i) => `<article class="card cat-${esc(i.category)}">
      <div class="card-head"><span class="cat" aria-hidden="true">${CATEGORY_ICON[i.category] || "📝"}</span>
        <div><b>${esc(i.title)}</b><div class="muted small">${esc(i.location_name)} · reported ${i.report_count}× · updated ${ago(i.updated_at)}</div></div>
        ${badge(i.status)}</div>
      ${statusButtons(i)}</article>`).join("") || `<div class="empty">No ${issueFilter ? esc(STATUS_LABEL[issueFilter].toLowerCase()) + " " : ""}issues.</div>`;
  } catch (err) {
    if (list.dataset.loaded) toast(`${err.message} Showing the last list you loaded.`, true);
    else list.innerHTML = `<div class="empty">Couldn't load issues. ${esc(err.message)}
      <div><button type="button" class="ghost" data-reload="issues">Try again</button></div></div>`;
  }
}
$$(".seg button").forEach((b) => b.addEventListener("click", () => {
  $$(".seg button").forEach((x) => x.classList.toggle("on", x === b));
  issueFilter = b.dataset.filter;
  loadIssues();
}));

// ---------- report ----------
function fillSelect(sel, items, value) {
  sel.innerHTML = items.map(([v, label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
  if (value !== undefined) sel.value = value;
}

// A draft belongs to the text it was made from. If the report text changes afterwards (typing, an
// example button or the mic), the old draft is cleared so an outdated record can't be saved.
function dropStaleDraft() {
  if (!draft || $("#report-text").value.trim() === draft.source_text.trim()) return;
  draft = null;
  $("#review").hidden = true;
  $("#mic-status").textContent = "Report changed: tap Draft record again to check the new version.";
}
$("#report-text").addEventListener("input", dropStaleDraft);

$$("[data-example]").forEach((b) => b.addEventListener("click", () => {
  $("#report-text").value = b.dataset.example;
  dropStaleDraft();
  $("#report-text").focus();
}));

$("#draft").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const text = $("#report-text").value.trim();
  if (!text) { toast("Write or say what you saw first.", true); $("#report-text").focus(); return; }
  try {
    if (!locations.length) locations = await api("GET", "/locations");
    draft = await api("POST", "/reports/draft", { text });
    draft.request_id = uuid(); // one id per draft: pressing Save twice can't save twice
    renderDraft();
  } catch (err) { toast(err.message, true); }
}));

function renderDraft() {
  if ($("#mic-status").textContent.startsWith("Report changed")) $("#mic-status").textContent = "";
  const ex = draft.extraction, loc = draft.location;
  const ai = !ex.fallback && engineName(ex.engine || (draft.llm === "bedrock" ? "bedrock" : ""));
  $("#engine").textContent = ai ? `AI draft · ${ai}` : "Draft by rules";
  $("#engine").className = ai ? "tag ai" : "tag";
  const notes = [];
  if (ex.fallback) notes.push("The AI didn't answer, so simple rules made this draft. Check every field.");
  const remembered = draft.remembered_places || [];
  if (remembered.length) {
    const r = remembered[0];
    notes.push(`🧠 Remembered: crews called <b>"${esc(r.phrase)}"</b> the <b>${esc(r.name)}</b> before` +
      `${r.last_by ? ` (confirmed by ${esc(r.last_by)}${r.times > 1 ? `, ${r.times} times` : ""})` : ""}. Check the location below.`);
  } else if (loc.status === "unknown") notes.push("No known place found in your report. Choose the location.");
  if (loc.status === "ambiguous" && !remembered.length) {
    const sugg = loc.candidates.find((c) => c.location_id === draft.suggested_location_id);
    notes.push(sugg
      ? `Looks like <b>${esc(sugg.name)}</b> (you wrote "${esc(sugg.matched)}"). It's selected below: check it.`
      : `This could be ${loc.candidates.map((c) => `<b>${esc(c.name)}</b>`).join(" or ")}. Choose the right location.`);
  }
  const placeId = loc.location_id || draft.suggested_location_id || "";
  issuePick = ""; // a fresh draft: nothing chosen by hand yet
  const choice = WSH.linkChoice({ dupe: placeId ? draft.duplicate : null, links: draft.link_candidates,
    placeName: locations.find((l) => l.location_id === placeId)?.name || "", sourceText: draft.source_text }, esc);
  const preselect = choice.preselect;
  // Low supplies are part of the same story (the concern, and a handover check), so they need no separate report.
  const others = (ex.also_mentions || []).filter((c) => c !== ex.category && c !== "supplies" && CATEGORIES[c]);
  if (others.length) notes.push(`Your report also mentions <b>${others.map((c) => esc(CATEGORIES[c].toLowerCase())).join(", ")}</b>. Save this one, then report that separately so each problem keeps its own history.`);
  $("#review-notes").innerHTML = notes.map((n) => `<p class="note">${n}</p>`).join("");
  setLinkNote(choice.note);

  fillSelect($("#f-location"), [["", "Choose a location…"], ...locations.map((l) => [l.location_id, l.name])],
    loc.location_id || draft.suggested_location_id || "");
  // Unrecognised place name: let the worker teach it (only for names the agent doesn't already know).
  const teach = !loc.location_id && !remembered.length && !!draft.place_phrase;
  $("#phrase-row").hidden = !teach;
  $("#f-phrase").value = teach ? draft.place_phrase : "";
  fillSelect($("#f-issue"), issueOptions(draft.link_candidates), preselect);
  fillSelect($("#f-category"), Object.entries(CATEGORIES), ex.category in CATEGORIES ? ex.category : "other");
  const linked = draft.link_candidates.find((l) => l.issue_id === preselect);
  if (linked && linked.category in CATEGORIES) $("#f-category").value = linked.category; // a follow-up keeps its issue's type
  $("#f-observation").value = ex.observation || "";
  $("#f-action").value = ex.action_taken || "";
  $("#f-time").value = ex.action_time || "";
  $("#f-concern").value = ex.remaining_concern || "";
  $("#f-status").value = ex.suggested_status in STATUS_LABEL ? ex.suggested_status : "open";
  $("#review").hidden = false;
  $("#review").scrollIntoView({ behavior: "smooth", block: "start" });
}

$("#f-issue").addEventListener("change", () => {
  issuePick = $("#f-issue").value ? "issue" : "new"; // chosen by hand: a later location check won't undo it
  const link = draft?.link_candidates.find((l) => l.issue_id === $("#f-issue").value);
  if (!link) return;
  const loc = locations.find((l) => l.name === link.location_name);
  if (loc) $("#f-location").value = loc.location_id;
  $("#f-category").value = link.category;
});

function issueOptions(links) {
  return [["", "A new issue"], ...links.map((l) =>
    [l.issue_id, `${l.title} (${STATUS_LABEL[l.status] || l.status}${l.would_reopen ? ", will reopen" : ""})`])];
}
function setLinkNote(html, muted) {
  $("#link-note")?.remove();
  if (html) $("#review-notes").insertAdjacentHTML("beforeend", `<p class="note${muted ? " muted" : ""}" id="link-note">${html}</p>`);
}

// The worker picked the place by hand: run the same duplicate check as the draft for that place, with the
// report as edited. Until it answers, the old place's suggestion is gone and nothing is chosen for them.
$("#f-location").addEventListener("change", async () => {
  if (!draft) return;
  const forDraft = draft, mine = ++placeSeq;
  const locId = $("#f-location").value;
  const loc = locations.find((l) => l.location_id === locId);
  if (issuePick === "issue") issuePick = ""; // an issue chosen at another place doesn't apply here
  draft.duplicate = null;
  draft.link_candidates = [];
  fillSelect($("#f-issue"), issueOptions([]), "");
  if (!loc) { setLinkNote(""); return; }
  setLinkNote(`Checking the issues at ${esc(loc.name)}…`, true);
  let res;
  try {
    res = await api("POST", "/reports/place", {
      text: forDraft.source_text, location_id: locId, category: $("#f-category").value,
      observation: $("#f-observation").value.trim(), remaining_concern: $("#f-concern").value.trim(),
    });
  } catch (err) {
    if (mine !== placeSeq || draft !== forDraft || $("#f-location").value !== locId) return;
    setLinkNote(`Couldn't check the issues at ${esc(loc.name)}. ${esc(err.message)} Choose the location again to retry; otherwise this saves as a new issue.`);
    return;
  }
  // A newer choice, a new draft or a different place since: this answer is out of date.
  if (mine !== placeSeq || draft !== forDraft || $("#f-location").value !== locId) return;
  draft.link_candidates = res.link_candidates;
  draft.duplicate = res.duplicate;
  const choice = WSH.linkChoice({ dupe: res.duplicate, links: res.link_candidates, placeName: loc.name,
    sourceText: forDraft.source_text, keepNew: issuePick === "new" }, esc);
  fillSelect($("#f-issue"), issueOptions(res.link_candidates), choice.preselect);
  setLinkNote(choice.note);
});

$("#discard").addEventListener("click", () => { $("#review").hidden = true; draft = null; });

$("#review").addEventListener("submit", (e) => {
  e.preventDefault();
  const now = $("#report-text").value.trim();
  if (!draft || (now && now !== draft.source_text.trim())) { // last line of defence against an outdated draft
    dropStaleDraft(); toast("The report changed. Tap Draft record again.", true); return;
  }
  if (!$("#f-location").value) { toast("Choose a location.", true); $("#f-location").focus(); return; }
  if (!$("#f-observation").value.trim()) { toast("Say what you saw.", true); $("#f-observation").focus(); return; }
  const btn = e.submitter || $("#review button[type=submit]");
  btn.dataset.busy = "Saving…";
  return busy(btn, async () => {
    try {
      const saved = await api("POST", "/updates", {
        request_id: draft.request_id, issue_id: $("#f-issue").value || null,
        location_id: $("#f-location").value, category: $("#f-category").value,
        observation: $("#f-observation").value.trim(), action_taken: $("#f-action").value.trim(),
        action_time: $("#f-time").value.trim(), remaining_concern: $("#f-concern").value.trim(),
        status: $("#f-status").value, author: author(), source_text: draft.source_text,
        title: draft.extraction.title || "", // the AI's short title for a new issue
        place_phrase: $("#phrase-row").hidden ? "" : $("#f-phrase").value.trim(),
      });
      toast(saved.learned
        ? `Saved. 🧠 The agent will now recognise "${saved.learned.phrase}" as ${saved.learned.location_name}.`
        : `Saved to "${saved.issue.title}"`);
      $("#review").hidden = true; $("#report-text").value = ""; draft = null;
      loadHandover();
    } catch (err) {
      toast(err.unsure ? `${err.message} Your report is still here: tap Save again. It won't be saved twice.` : err.message, true);
    }
  });
});

// ---------- voice reporting (browser speech recognition, where available) ----------
(function setUpVoice() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return; // button stays hidden; typing still works
  const mic = $("#mic"), status = $("#mic-status"), box = $("#report-text");
  const rec = new SR();
  rec.lang = "en-IN";
  rec.interimResults = true;
  rec.continuous = true;
  let listening = false, base = "";
  mic.hidden = false;

  const stop = () => { listening = false; mic.classList.remove("live"); mic.setAttribute("aria-pressed", "false"); };
  mic.addEventListener("click", () => {
    if (listening) { rec.stop(); return; }
    base = box.value.trim() ? box.value.trim() + " " : "";
    try { rec.start(); } catch { return; }
    listening = true;
    mic.classList.add("live");
    mic.setAttribute("aria-pressed", "true");
    status.textContent = "Listening… tap the mic again when you're done.";
  });
  rec.onresult = (ev) => {
    let text = "";
    for (const r of ev.results) text += r[0].transcript;
    box.value = (base + text.trim()).slice(0, 2000);
    dropStaleDraft();
  };
  rec.onerror = (ev) => {
    stop();
    status.textContent = ev.error === "not-allowed" || ev.error === "service-not-allowed"
      ? "Microphone access is blocked. Allow it in the browser, or type instead."
      : ev.error === "no-speech" ? "Didn't hear anything. Tap the mic and try again." : "Voice input stopped. You can type instead.";
  };
  rec.onend = () => {
    if (!listening) return;
    stop();
    status.textContent = box.value.trim() ? "Got it. Check the text, then tap Draft record." : "";
  };
})();

// ---------- ask ----------
$("#ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#question").value.trim();
  if (!q) { $("#question").focus(); return; }
  return busy($("#ask-btn"), async () => {
    try {
      const a = await api("POST", "/ask", { question: q });
      $("#answer").innerHTML = a.grounded
        ? `<div class="answer">${esc(a.answer).replace(/\n/g, "<br>")}</div>
           <h3>Based on these reports${engineName(a.engine) ? ` <span class="muted small">(answered by ${esc(engineName(a.engine))})</span>` : ""}</h3><ul class="updates">${a.sources.map(updateLine).join("")}</ul>`
        : a.all_clear
          ? `<div class="answer clear">✅ ${esc(a.answer)}<div class="muted small">Based on the saved reports: none of them mention this.</div></div>`
          : `<div class="answer none">🤷 ${esc(a.answer)}<div class="muted small">Nothing in the saved reports answers this, so the agent won't guess.</div></div>`;
    } catch (err) {
      $("#answer").innerHTML = `<div class="answer none">⚠️ Couldn't get an answer. ${esc(err.message)}</div>`;
    }
  });
});
$$("[data-question]").forEach((b) => b.addEventListener("click", () => {
  $("#question").value = b.dataset.question;
  $("#ask-form").requestSubmit();
}));

// ---------- start ----------
$("#retry").addEventListener("click", () => { loadHandover(); api("GET", "/locations").then((l) => (locations = l)).catch(() => {}); });
api("GET", "/locations").then((l) => (locations = l)).catch(() => {});
loadHandover();
