const API = window.WSH_API || "/api";
const CATEGORIES = {
  slippery_surface: "Slippery surface (ice, frost)", low_visibility: "Low visibility (fog)",
  heating: "Heating / hot water", plumbing: "Frozen or burst pipes", supplies: "Supplies running low",
  lighting: "Lighting", other: "Other",
};
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }) + " IST" : "";
const badge = (s) => `<span class="badge ${esc(s)}">${esc(s)}</span>`;
let locations = [];
let draft = null;

async function api(method, path, body) {
  const res = await fetch(API + path, {
    method, headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function toast(msg, bad) {
  const t = $("#toast");
  t.textContent = msg; t.className = bad ? "show bad" : "show";
  setTimeout(() => (t.className = ""), 3500);
}

function busy(btn, on) { btn.disabled = on; btn.dataset.label ??= btn.textContent; btn.textContent = on ? "Working…" : btn.dataset.label; }

// ---------- tabs ----------
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("nav button, .tab").forEach((e) => e.classList.remove("active"));
  b.classList.add("active"); $("#" + b.dataset.tab).classList.add("active");
  if (b.dataset.tab === "issues") loadIssues();
}));

// ---------- handover ----------
function updateLine(u) {
  return `<li><b>${esc(u.location_name)}</b> · ${esc(u.observation)}
    ${u.action_taken ? `<br><span class="muted">Action: ${esc(u.action_taken)} ${esc(u.action_time)}</span>` : ""}
    ${u.remaining_concern ? `<br><span class="warn">Concern: ${esc(u.remaining_concern)}</span>` : ""}
    <br><span class="muted">${esc(u.author)} · ${when(u.created_at)} · ${badge(u.status_after)}</span></li>`;
}

$("#make-handover").addEventListener("click", async (e) => {
  busy(e.target, true);
  try {
    const h = await api("POST", "/handover", { hours: Number($("#hours").value) });
    const checks = (id) => h.suggested_checks.filter((c) => c.issue_id === id).map((c) => `<li>${esc(c.check)}</li>`).join("");
    $("#handover-out").innerHTML = `
      <p class="summary">${esc(h.summary)}</p>
      <h3>Unresolved (${h.unresolved.length})</h3>
      ${h.unresolved.map((i) => `<div class="card">
        <div class="row"><b>${esc(i.title)}</b> ${badge(i.status)} <span class="muted">${esc(i.location_name)} · reported ${i.report_count}×</span></div>
        ${i.last_action ? `<div>Latest action: ${esc(i.last_action)}</div>` : ""}
        ${i.last_concern ? `<div class="warn">Still a concern: ${esc(i.last_concern)}</div>` : ""}
        ${checks(i.issue_id) ? `<ul class="checks">${checks(i.issue_id)}</ul>` : ""}
        <div class="row"><button data-open="${esc(i.issue_id)}">History</button>
          <button data-status="${esc(i.issue_id)}" data-to="monitoring">Checked, monitoring</button>
          <button data-status="${esc(i.issue_id)}" data-to="resolved" class="primary">Resolved</button></div>
      </div>`).join("") || "<p>Nothing open.</p>"}
      <h3>Changes in the last ${esc($("#hours").value)} hours</h3>
      <ul class="updates">${h.recent_changes.map(updateLine).join("") || "<li class='muted'>None</li>"}</ul>
      <h3>Earlier history of open issues</h3>
      <ul class="updates">${h.relevant_history.map(updateLine).join("") || "<li class='muted'>None</li>"}</ul>
      <p class="muted">Generated ${when(h.generated_at)}. The app knows only what workers report; it does not monitor anything live.</p>`;
  } catch (err) { toast(err.message, true); }
  busy(e.target, false);
});

document.addEventListener("click", async (e) => {
  const open = e.target.closest("[data-open]");
  if (open) return showIssue(open.dataset.open);
  const st = e.target.closest("[data-status]");
  if (st) {
    const note = prompt(`Note for marking this ${st.dataset.to} (optional):`, "");
    if (note === null) return;
    try {
      await api("POST", `/issues/${encodeURIComponent(st.dataset.status)}/status`,
        { status: st.dataset.to, note, author: $("#author").value, request_id: crypto.randomUUID() });
      toast(`Marked ${st.dataset.to}`);
      $("#make-handover").click(); loadIssues();
    } catch (err) { toast(err.message, true); }
  }
});

async function showIssue(id) {
  try {
    const d = await api("GET", `/issues/${encodeURIComponent(id)}`);
    $("#issue-detail").innerHTML = `<h2>${esc(d.issue.title)} ${badge(d.issue.status)}</h2>
      <p class="muted">${esc(d.issue.location_name)} · ${esc(CATEGORIES[d.issue.category] || d.issue.category)}</p>
      <ol class="timeline">${d.timeline.map(updateLine).join("")}</ol>`;
    $("#issue-dialog").showModal();
  } catch (err) { toast(err.message, true); }
}

// ---------- issues ----------
async function loadIssues() {
  try {
    const status = $("#issue-filter").value;
    const list = await api("GET", "/issues" + (status ? `?status=${status}` : ""));
    $("#issue-list").innerHTML = list.map((i) => `<div class="card row">
      <b>${esc(i.title)}</b> ${badge(i.status)} <span class="muted">${esc(i.location_name)} · updated ${when(i.updated_at)}</span>
      <button data-open="${esc(i.issue_id)}">History</button></div>`).join("") || "<p class='muted'>No issues.</p>";
  } catch (err) { toast(err.message, true); }
}
$("#issue-filter").addEventListener("change", loadIssues);

// ---------- report ----------
function fillSelect(sel, items, value) {
  sel.innerHTML = items.map(([v, label]) => `<option value="${esc(v)}">${esc(label)}</option>`).join("");
  if (value !== undefined) sel.value = value;
}

$("#draft").addEventListener("click", async (e) => {
  const text = $("#report-text").value.trim();
  if (!text) return toast("Write what you saw first.", true);
  busy(e.target, true);
  try {
    draft = await api("POST", "/reports/draft", { text });
    const ex = draft.extraction, loc = draft.location;
    const notes = [];
    if (ex.fallback) notes.push("The AI model was unavailable, so this draft came from simple rules. Check it carefully.");
    if (loc.status === "unknown") notes.push("No known location found. Pick one below.");
    if (loc.status === "ambiguous") notes.push(`This could be: ${loc.candidates.map((c) => esc(c.name)).join(" or ")}. Pick the right one.`);
    if (draft.link_candidates.length) notes.push("Earlier reports exist for this place. Choose whether this adds to one of them.");
    $("#review-notes").innerHTML = notes.map((n) => `<p class="warn">${n}</p>`).join("");
    fillSelect($("#f-location"), [["", "Choose…"], ...locations.map((l) => [l.location_id, l.name])], loc.location_id || "");
    const links = draft.link_candidates;
    fillSelect($("#f-issue"), [["", "A new issue"], ...links.map((l) =>
      [l.issue_id, `${l.title} (${l.location_name}, ${l.status}${l.would_reopen ? ", will reopen" : ""})`])],
      links.find((l) => l.same_category && !l.would_reopen)?.issue_id || "");
    fillSelect($("#f-category"), Object.entries(CATEGORIES), ex.category);
    $("#f-observation").value = ex.observation || "";
    $("#f-action").value = ex.action_taken || "";
    $("#f-time").value = ex.action_time || "";
    $("#f-concern").value = ex.remaining_concern || "";
    $("#f-status").value = ex.suggested_status || "open";
    $("#review").hidden = false;
  } catch (err) { toast(err.message, true); }
  busy(e.target, false);
});

$("#f-issue").addEventListener("change", () => {
  const link = draft?.link_candidates.find((l) => l.issue_id === $("#f-issue").value);
  if (link) { $("#f-location").value = locations.find((l) => l.name === link.location_name)?.location_id || ""; }
});

$("#discard").addEventListener("click", () => { $("#review").hidden = true; draft = null; });

$("#review").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!$("#f-location").value) return toast("Choose a location.", true);
  const btn = e.submitter; busy(btn, true);
  try {
    const saved = await api("POST", "/updates", {
      request_id: crypto.randomUUID(), issue_id: $("#f-issue").value || null,
      location_id: $("#f-location").value, category: $("#f-category").value,
      observation: $("#f-observation").value, action_taken: $("#f-action").value,
      action_time: $("#f-time").value, remaining_concern: $("#f-concern").value,
      status: $("#f-status").value, author: $("#author").value, source_text: draft?.source_text,
    });
    toast(`Saved to "${saved.issue.title}"`);
    $("#review").hidden = true; $("#report-text").value = ""; draft = null;
  } catch (err) { toast(err.message, true); }
  busy(btn, false);
});

// ---------- ask ----------
async function ask() {
  const q = $("#question").value.trim();
  if (!q) return;
  const btn = $("#ask-btn"); busy(btn, true);
  try {
    const a = await api("POST", "/ask", { question: q });
    $("#answer").innerHTML = `<p class="${a.grounded ? "" : "muted"}">${esc(a.answer).replace(/\n/g, "<br>")}</p>
      ${a.sources.length ? `<h3>Based on these reports</h3><ul class="updates">${a.sources.map(updateLine).join("")}</ul>` : ""}`;
  } catch (err) { toast(err.message, true); }
  busy(btn, false);
}
$("#ask-btn").addEventListener("click", ask);
$("#question").addEventListener("keydown", (e) => e.key === "Enter" && ask());

api("GET", "/locations").then((l) => (locations = l)).catch((err) => toast("Cannot reach the API: " + err.message, true));
