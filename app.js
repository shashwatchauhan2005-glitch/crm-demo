const $ = s => document.querySelector(s);
// Customer messages are untrusted text, so everything is escaped before display.
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const when = t => new Date(t * 1000).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const clock = t => new Date(t * 1000).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
const mobile = () => matchMedia("(max-width: 820px)").matches;
let S = null, selected = null, msgs = [], tab = "overview", newName = "", busy = false, playing = false;
const done = new Set();

// Browser storage can be unavailable, so it is only a convenience.
const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (e) { } }
};

async function api(path, method = "GET", body) {
  const r = await fetch("/api" + path, {
    method, headers: { "X-CRM": "1", "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please check what you entered.");
  return data;
}
function toast(text) {
  $("#toast").textContent = text;
  $("#toast").classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => $("#toast").classList.remove("show"), 3500);
}
async function act(fn, doneText) {
  if (busy) return false;
  busy = true;
  let ok = false;
  try { await fn(); ok = true; if (doneText) toast(doneText); } catch (e) { toast(e.message); }
  busy = false;
  await refresh();
  return ok;
}
// Only redraw what changed, and never while someone is typing in it.
function draw(sel, html, force) {
  const el = $(sel);
  if (el.dataset.html === html && !force) return false;
  if (!force && el.contains(document.activeElement) && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return false;
  el.innerHTML = html;
  el.dataset.html = html;
  return true;
}
const person = () => S.contacts.find(c => c.id === selected);
const options = (list, value) => list.map(x => `<option ${x === value ? "selected" : ""}>${esc(x)}</option>`).join("");
const slug = s => "st-" + s.toLowerCase().replace(/\s+/g, "-");
const stageTag = s => `<span class="tag stage ${slug(s)}">${esc(s)}</span>`;
function avatar(name, cls = "") {
  const parts = String(name || "?").trim().split(/\s+/);
  const initials = (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
  let h = 0;
  for (const ch of String(name)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return `<span class="avatar ${cls} av${h % 6}" aria-hidden="true">${esc(initials)}</span>`;
}
function duration(sec) {
  if (sec == null) return "–";
  if (sec < 60) return "Under 1 min";
  if (sec < 3600) return Math.round(sec / 60) + " min";
  const h = sec / 3600;
  return (h < 10 ? h.toFixed(1).replace(".0", "") : Math.round(h)) + " hr";
}

async function refresh(force) {
  try {
    const next = await api("/state");
    S = next;
    if (!newName && !person()) selected = S.contacts[0]?.id ?? null;
    const id = selected;
    const list = id ? await api(`/contacts/${id}/messages`) : [];
    if (id !== selected) return;
    msgs = list;
    render(force);
  } catch (e) { toast("Can't reach the CRM server. Check it is still running."); }
}

function render(force) {
  $("#business").textContent = S.business + " CRM";
  const sim = S.mode === "simulate";
  $("#demo").hidden = $("#phone").hidden = !sim;
  $("#mtabs [data-view=phone]").hidden = !sim;
  $("#clock").textContent = "Demo time: " + when(S.now);
  for (const b of document.querySelectorAll("#nav button")) b.classList.toggle("on", b.dataset.tab === tab);
  for (const m of document.querySelectorAll("main")) m.hidden = m.id !== tab;
  for (const li of document.querySelectorAll("#guide li")) li.classList.toggle("done", done.has(li.dataset.step));
  ({ overview: renderOverview, inbox: renderInbox, pipeline: renderPipeline, followups: renderFollowups, campaigns: renderCampaigns, answers: renderAnswers })[tab](force);
}

// --- Overview ---

function renderOverview(force) {
  const cs = S.contacts, o = S.overview;
  const week = o.days.reduce((n, d) => n + d.count, 0);
  const reached = cs.filter(c => c.visit_at || ["Quote sent", "Won"].includes(c.stage)).length;
  const waiting = cs.filter(c => c.needs_human).length;
  $("#overviewlead").textContent = waiting ? `${waiting} ${waiting === 1 ? "chat is" : "chats are"} waiting for your team.` : "Every chat has been answered.";
  const tile = (n, label) => `<div class="tile"><b>${n}</b><span>${label}</span></div>`;
  draw("#tiles", tile(week, "New leads in the last 7 days") + tile(duration(o.avg_reply), "Average time to first reply") +
    tile(waiting, "Waiting for your team") + tile(cs.length ? Math.round(reached / cs.length * 100) + "%" : "–", "Reached a site visit or quote") +
    tile(o.by_bot == null ? "–" : o.by_bot + "%", "Chats handled without staff"), force);

  const stages = S.stages.map(s => ({ label: s, count: cs.filter(c => c.stage === s).length }));
  draw("#daychart", columnChart(o.days), force);
  draw("#stagechart", barChart(stages), force);
  draw("#numbers", `<div class="scroll"><table><tr><th>Day</th><th>New leads</th></tr>${o.days.map(d => `<tr><td>${d.label}</td><td>${d.count}</td></tr>`).join("")}</table></div>
    <div class="scroll" style="margin-top:10px"><table><tr><th>Stage</th><th>Leads</th></tr>${stages.map(s => `<tr><td>${s.label}</td><td>${s.count}</td></tr>`).join("")}</table></div>`, force);
}

function ticks(max) {
  const top = Math.max(2, Math.ceil(max / 2) * 2);
  return { top, list: [0, top / 2, top] };
}

// Columns for leads per day: one colour, rounded top, value on today's column, hover for the rest.
function columnChart(days) {
  const W = 460, H = 210, L = 28, B = 26, T = 18, band = (W - L) / days.length, bw = Math.min(24, band * .5);
  const { top, list } = ticks(Math.max(...days.map(d => d.count)));
  const y = v => T + (H - T - B) * (1 - v / top);
  let svg = list.map(t => `<line class="grid" x1="${L}" x2="${W}" y1="${y(t)}" y2="${y(t)}"/><text x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${t}</text>`).join("");
  days.forEach((d, i) => {
    const x = L + band * i + (band - bw) / 2, h = y(0) - y(d.count), r = Math.min(4, h);
    const path = d.count ? `M${x},${y(0)} V${y(d.count) + r} Q${x},${y(d.count)} ${x + r},${y(d.count)} H${x + bw - r} Q${x + bw},${y(d.count)} ${x + bw},${y(d.count) + r} V${y(0)} Z` : "";
    const tip = `${d.label}: ${d.count} new ${d.count === 1 ? "lead" : "leads"}`;
    svg += `<rect class="hit" x="${L + band * i}" y="${T}" width="${band}" height="${H - T}" data-tip="${tip}" tabindex="0" aria-label="${tip}"/>`;
    svg += `<path class="bar" d="${path}"/>`;
    svg += `<text x="${L + band * i + band / 2}" y="${H - 6}" text-anchor="middle">${d.label.split(" ")[0]}</text>`;
    if (i === days.length - 1 && d.count) svg += `<text class="val" x="${x + bw / 2}" y="${y(d.count) - 6}" text-anchor="middle">${d.count}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="New leads per day for the last 7 days">${svg}</svg>`;
}

// Horizontal bars for leads by stage, value at the tip.
function barChart(rows) {
  const W = 460, L = 86, R = 30, row = 30, bh = 16, H = rows.length * row + 4;
  const max = Math.max(1, ...rows.map(r => r.count)), x = v => (W - L - R) * v / max;
  let svg = `<line class="grid" x1="${L}" x2="${L}" y1="0" y2="${H}"/>`;
  rows.forEach((r, i) => {
    const y = i * row + (row - bh) / 2, w = x(r.count), rr = Math.min(4, w);
    const path = r.count ? `M${L},${y} H${L + w - rr} Q${L + w},${y} ${L + w},${y + rr} V${y + bh - rr} Q${L + w},${y + bh} ${L + w - rr},${y + bh} H${L} Z` : "";
    const tip = `${r.label}: ${r.count} ${r.count === 1 ? "lead" : "leads"}`;
    svg += `<rect class="hit" x="0" y="${i * row}" width="${W}" height="${row}" data-tip="${tip}" tabindex="0" aria-label="${tip}"/>`;
    svg += `<path class="bar" d="${path}"/>`;
    svg += `<text x="${L - 8}" y="${y + bh - 3}" text-anchor="end">${r.label}</text>`;
    svg += `<text class="val" x="${L + w + 6}" y="${y + bh - 3}">${r.count}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Leads by pipeline stage">${svg}</svg>`;
}

// --- Inbox ---

function setView(v) {
  $("#inbox").dataset.view = v;
  for (const b of document.querySelectorAll("#mtabs button")) b.classList.toggle("on", b.dataset.view === v);
}

function renderInbox(force) {
  setView($("#inbox").dataset.view || "chat");
  draw("#list", S.contacts.map(c => `<button class="person ${c.id === selected ? "on" : ""}" data-act="open" data-id="${c.id}">${avatar(c.name)}
    <div><span class="row"><b>${esc(c.name)}</b>${c.needs_human ? `<span class="tag warn">${esc(c.human_reason)}</span>` : stageTag(c.stage)}</span>
    <p>${esc(c.last_body)}</p></div></button>`).join("") || `<p class="empty">No customers yet. New WhatsApp messages appear here.</p>`, force);
  const c = person(), bot = S.llm ? "AI" : "Bot";
  const name = c?.name || newName || "Customer";
  // The phone belongs to the customer, so its chat header shows the business.
  const tmp = document.createElement("div");
  tmp.innerHTML = avatar(S.business, "sm");
  $("#phoneavatar").className = tmp.firstChild.className;
  $("#phoneavatar").textContent = tmp.firstChild.textContent;
  $("#phonename").textContent = S.business;
  $("#phonewho").textContent = `You are ${name}. Simulated WhatsApp.`;
  $("#phonetime").textContent = clock(S.now);
  if (!c) {
    draw("#chathead", newName ? `<div class="who">${avatar(newName)}<div><b>${esc(newName)}</b><br><small>Waiting for their first message. Type on the phone.</small></div></div>` : "", true);
    for (const s of ["#composer", "#details", "#thread", "#phonethread"]) draw(s, "", true);
  } else {
    draw("#chathead", `<div class="row"><div class="who">${avatar(c.name)}<div><b>${esc(c.name)}</b><br><small>${c.ai_enabled ? bot + " is replying" : bot + " paused, your team is replying"}</small></div></div>
      <div><button class="detailsbtn" data-act="details">Details</button> <button data-act="ai" data-on="${c.ai_enabled ? 0 : 1}">${c.ai_enabled ? "Take over" : "Return to " + bot.replace("B", "b")}</button></div></div>`, force);
    const who = { customer: "Customer", ai: bot, staff: "Team", automation: "Automatic" };
    const bubble = m => `<div class="msg ${m.direction === "out" ? "mine" : ""}">${esc(m.body)}<small>${who[m.sender]}${m.kind === "template" ? " template" : ""} · ${when(m.created_at)}${m.status === "failed" ? ` · <span class="err">Not sent: ${esc(m.error)}</span>` : ""}</small></div>`;
    if (draw("#thread", msgs.map(bubble).join(""), force)) $("#thread").scrollTop = 1e9;
    let lastDay = "";
    const phoneBubble = m => {
      const day = new Date(m.created_at * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
      const stamp = day !== lastDay ? `<div class="daystamp">${day}</div>` : "";
      lastDay = day;
      const mine = m.direction === "in";
      return `${stamp}<div class="msg ${mine ? "mine" : ""}">${esc(m.body)}<small>${clock(m.created_at)}${mine ? '<span class="ticks" aria-label="Read">✓✓</span>' : ""}</small></div>`;
    };
    if (draw("#phonethread", msgs.filter(m => m.status !== "failed").map(phoneBubble).join(""), force)) $("#phonethread").scrollTop = 1e9;
    draw("#composer", c.window_open
      ? `<form data-form="reply"><input name="text" aria-label="Reply as your team" placeholder="Reply as your team" autocomplete="off" maxlength="2000" required><button class="primary">Send</button></form>`
      : `<p>The 24-hour reply window is closed, so only an approved template can be sent.</p><form data-form="template"><select name="template" aria-label="Template">${Object.entries(S.templates).filter(([k]) => k !== "visit_reminder").map(([k, t]) => `<option value="${k}">${esc(t.label)} (${t.category})</option>`).join("")}</select><button class="primary">Send</button></form>`, force);
    draw("#details", `<div class="row detailsbar"><b>Customer details</b><button class="detailsbtn" data-act="details">Close</button></div><form data-form="details">
      <label>Stage<select name="stage">${options(S.stages, c.stage)}</select></label>
      <label>Project<input name="property" maxlength="100" value="${esc(c.property)}"></label>
      <label>Budget<input name="budget" maxlength="100" value="${esc(c.budget)}"></label>
      <label>Notes<textarea name="notes" maxlength="2000">${esc(c.notes)}</textarea></label>
      <button>Save details</button></form>
      <form class="visit" data-form="visit"><b>Site visit</b>
      ${c.visit_at ? `<p>Booked: ${when(c.visit_at)}</p>` : c.preferred_visit ? `<p>Customer asked for: “${esc(c.preferred_visit)}”</p>` : ""}
      <label>Date and time<input type="datetime-local" name="at" required></label><button class="primary">${c.visit_at ? "Change visit" : "Confirm visit"}</button></form>
      <div class="visit"><b>Offers</b><p>${c.stopped ? "Opted out" : c.opt_in ? "Opted in" : "Not opted in"}</p></div>`, force);
  }
  draw("#chips", SCRIPT.concat(["OFFERS", "STOP"]).map(t => `<button data-act="chip" data-text="${t}">${t}</button>`).join(""));
}

// --- Pipeline ---

function renderPipeline(force) {
  const cs = S.contacts, visits = cs.filter(c => c.visit_at || ["Quote sent", "Won"].includes(c.stage)).length;
  const stat = (n, label) => `<div><b>${n}</b><span>${label}</span></div>`;
  draw("#stats", stat(cs.filter(c => !["Won", "Lost"].includes(c.stage)).length, "Open leads") +
    stat(cs.filter(c => c.needs_human).length, "Waiting for your team") +
    stat(cs.length ? Math.round(visits / cs.length * 100) + "%" : "–", "Reached a visit or quote") +
    stat(`${S.nudges.replied} of ${S.nudges.total}`, "Follow-ups that got a reply"), force);
  draw("#board", S.stages.map(s => {
    const deals = cs.filter(c => c.stage === s);
    return `<section class="col ${slug(s)}" data-stage="${s}"><h2>${s}<span>${deals.length}</span></h2>${deals.map(c => `<div class="deal" draggable="true" data-id="${c.id}">
      <div class="who">${avatar(c.name, "sm")}<button data-act="open" data-id="${c.id}">${esc(c.name)}</button></div><small>${esc([c.property, c.budget].filter(Boolean).join(", ") || "No details yet")}</small>
      ${c.needs_human ? `<span class="tag warn">${esc(c.human_reason)}</span>` : ""}
      <select data-move="${c.id}" aria-label="Stage for ${esc(c.name)}">${options(S.stages, s)}</select></div>`).join("")}</section>`;
  }).join(""), force);
}

// --- Follow-ups, campaigns, answers ---

const tagClass = { sent: "good", delivered: "good", read: "good", failed: "bad", pending: "warn", queued: "warn" };
const tag = s => `<span class="tag ${tagClass[s] || ""}">${s[0].toUpperCase() + s.slice(1)}</span>`;
function renderFollowups(force) {
  const kind = { nudge_1: "First nudge", nudge_2: "Second nudge", visit_reminder: "Visit reminder" };
  draw("#followuplist", S.followups.length ? `<div class="scroll"><table><tr><th>Customer</th><th>Message</th><th>Due</th><th>Status</th><th>Reason</th></tr>${S.followups.map(f =>
    `<tr><td>${esc(f.name)}</td><td>${kind[f.kind]}</td><td>${when(f.due_at)}</td><td>${tag(f.status)}</td><td>${esc(f.reason)}</td></tr>`).join("")}</table></div>` : `<p class="empty">No follow-ups scheduled.</p>`, force);
}

function renderCampaigns(force) {
  const f = $("#campaignform");
  if (!f.template.options.length) {
    f.template.innerHTML = Object.entries(S.templates).filter(([, t]) => t.category === "marketing").map(([k, t]) => `<option value="${k}">${esc(t.label)}</option>`).join("");
    f.audience.innerHTML = options(["All", ...S.stages], "All");
  }
  preview();
  draw("#campaignlist", S.campaigns.map(c => `<div class="card"><h3>${esc(c.name)}</h3><small>${esc(S.templates[c.template].label)}, sent to ${esc(c.audience)}, ${when(c.created_at)}</small>
    <table>${c.recipients.map(r => `<tr><td>${esc(r.name)}</td><td>${tag(r.status)}</td><td>${esc(r.error)}</td></tr>`).join("")}</table></div>`).join(""), force);
}
async function preview() {
  const f = $("#campaignform");
  try {
    const p = await api(`/campaigns/preview?template=${f.template.value}&audience=${encodeURIComponent(f.audience.value)}`);
    draw("#preview", `<p>“${esc(S.templates[f.template.value].body.replace("{{1}}", "Riya"))}”</p>
      <p><b>Will receive it (${p.eligible.length}):</b> ${esc(p.eligible.join(", ") || "nobody")}</p>
      ${p.skipped.length ? `<p><b>Skipped (${p.skipped.length}):</b> ${esc(p.skipped.map(s => `${s.name}, ${s.reason.toLowerCase()}`).join("; "))}</p>` : ""}
      <p>Estimated WhatsApp cost: ₹${p.cost.toFixed(2)} before GST</p>`, true);
    f.querySelector("button").disabled = !p.eligible.length;
  } catch (e) { toast(e.message); }
}

function renderAnswers(force) {
  $("#aimode").textContent = S.llm ? "The AI writes replies using only these answers. If they don't cover a question, the chat goes to your team."
    : "No AI model is connected, so the bot picks from these answers by keyword. Anything it can't match goes to your team.";
  draw("#answerlist", S.knowledge.map(k => `<form class="card answer" data-id="${k.id}"><label>Topic<input name="question" maxlength="200" required value="${esc(k.question)}"></label>
    <label>Keywords, separated by commas<input name="keywords" maxlength="300" required value="${esc(k.keywords)}"></label>
    <label>Approved answer<textarea name="answer" maxlength="700" required>${esc(k.answer)}</textarea></label>
    <div><button>Save</button><button type="button" data-act="delanswer" data-id="${k.id}">Delete</button></div></form>`).join(""), force);
}

// --- Demo actions ---

const SCRIPT = ["Hi", "3 BHK", "What does it cost?", "12 lakh", "Saturday morning"];
const NAMES = ["Karan Shah", "Meera Iyer", "Dev Patil", "Aisha Khan", "Rohan Das", "Tara Menon", "Kabir Joshi"];

function startCustomer() {
  newName = NAMES.find(n => !S.contacts.some(c => c.name === n)) || "New customer";
  selected = null; msgs = []; tab = "inbox";
  setView(mobile() ? "phone" : "chat");
  render(true);
}
async function sendAsCustomer(text) {
  const id = selected, name = newName;
  return act(async () => {
    const r = await api("/sim/message", "POST", id ? { contact_id: id, text } : { name: name || "New customer", text });
    if (!id) { selected = r.contact_id; newName = ""; }
  });
}
const pause = ms => new Promise(r => setTimeout(r, ms));
async function playChat() {
  if (playing) return;
  playing = true;
  startCustomer();
  for (const text of SCRIPT) {
    await pause(900);
    if (!(await sendAsCustomer(text))) break;
  }
  playing = false;
  done.add("1");
  if (mobile()) setView("details");
  else if (matchMedia("(max-width: 1250px)").matches) $("#inbox").classList.add("showdetails");
  render(true);
  toast("Now pick a visit date in Details and click Confirm visit");
}

function openGuide(show) {
  $("#guide").hidden = !show;
  if (!show) store.set("crm-guide-closed", "1");
}

// --- Events ---

document.addEventListener("click", async e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.tab) {
    tab = b.dataset.tab;
    if (tab === "campaigns" && b.closest("#guide")) done.add("5");
    return refresh(true);
  }
  if (b.dataset.view) { setView(b.dataset.view); return render(true); }
  const a = b.dataset.act;
  if (a === "open") {
    selected = +b.dataset.id; newName = ""; tab = "inbox";
    if (mobile()) setView("chat");
    refresh(true);
  }
  if (a === "ai") act(() => api(`/contacts/${selected}/ai`, "POST", { enabled: b.dataset.on === "1" }));
  if (a === "chip") sendAsCustomer(b.dataset.text);
  if (a === "newcustomer") { startCustomer(); $("#phoneform input").focus(); }
  if (a === "details") $("#inbox").classList.toggle("showdetails");
  if (a === "opendetails") {
    tab = "inbox";
    if (mobile()) setView("details"); else $("#inbox").classList.add("showdetails");
    refresh(true);
  }
  if (a === "advance") { if (b.closest("#guide")) done.add("4"); act(() => api("/sim/advance", "POST", { hours: +b.dataset.hours }), "Moved ahead 24 hours"); }
  if (a === "reset") { selected = null; newName = ""; done.clear(); act(() => api("/sim/reset", "POST"), "Demo reset"); }
  if (a === "delanswer") { b.blur(); act(() => api(`/knowledge/${b.dataset.id}`, "DELETE"), "Answer deleted"); }
  if (a === "guide") openGuide($("#guide").hidden);
  if (a === "closeguide") openGuide(false);
  if (a === "play") playChat();
  if (a === "discount") {
    startCustomer();
    if (await sendAsCustomer("Can I get a discount?")) { done.add("3"); if (mobile()) setView("chat"); render(true); }
  }
});

document.addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target, d = Object.fromEntries(new FormData(f));
  if (f.id === "phoneform") { if (d.text.trim() && await sendAsCustomer(d.text.trim())) f.reset(); f.text.focus(); return; }
  if (f.id === "campaignform") { if (await act(() => api("/campaigns", "POST", d), "Campaign started")) f.elements.name.value = ""; return; }
  if (f.classList.contains("answer")) {
    const id = f.dataset.id;
    document.activeElement.blur();
    if (await act(() => api("/knowledge" + (id ? "/" + id : ""), id ? "PUT" : "POST", d), "Answer saved") && !id) f.reset();
    return;
  }
  const base = `/contacts/${selected}`;
  if (f.dataset.form === "reply" && await act(() => api(base + "/reply", "POST", d))) f.reset();
  if (f.dataset.form === "template") act(() => api(base + "/template", "POST", d), "Template sent");
  if (f.dataset.form === "details") { document.activeElement.blur(); act(() => api(base, "PATCH", d), "Details saved"); }
  if (f.dataset.form === "visit") {
    document.activeElement.blur();
    if (await act(() => api(base + "/visit", "POST", { at: new Date(d.at).getTime() / 1000 }), "Visit confirmed")) { done.add("2"); $("#inbox").classList.remove("showdetails"); render(true); }
  }
});

const move = (id, stage) => act(() => api(`/contacts/${id}`, "PATCH", { stage }), `Moved to ${stage}`);
document.addEventListener("change", e => {
  if (e.target.dataset.move) { const t = e.target; t.blur(); move(t.dataset.move, t.value); }
  else if (e.target.closest("#campaignform")) preview();
});
$("#board").addEventListener("dragstart", e => e.dataTransfer.setData("text/plain", e.target.dataset.id));
$("#board").addEventListener("dragover", e => { const c = e.target.closest(".col"); if (c) { e.preventDefault(); c.classList.add("over"); } });
$("#board").addEventListener("dragleave", e => e.target.closest(".col")?.classList.remove("over"));
$("#board").addEventListener("drop", e => { const c = e.target.closest(".col"); if (c) { e.preventDefault(); c.classList.remove("over"); move(e.dataTransfer.getData("text/plain"), c.dataset.stage); } });

// Chart tooltips, for mouse hover and keyboard focus.
function showTip(el, x, y) {
  const tip = $("#tip");
  tip.textContent = el.dataset.tip;
  tip.hidden = false;
  tip.style.left = Math.min(x + 12, innerWidth - tip.offsetWidth - 8) + "px";
  tip.style.top = Math.max(8, y - tip.offsetHeight - 10) + "px";
}
document.addEventListener("pointermove", e => { const el = e.target.closest?.("[data-tip]"); if (el) showTip(el, e.clientX, e.clientY); else $("#tip").hidden = true; });
document.addEventListener("focusin", e => { const el = e.target.closest?.("[data-tip]"); if (el) { const r = el.getBoundingClientRect(); showTip(el, r.left + r.width / 2, r.top + 20); } });
document.addEventListener("focusout", () => { $("#tip").hidden = true; });

refresh(true).then(() => { if (S?.mode === "simulate" && !store.get("crm-guide-closed")) openGuide(true); });
setInterval(() => { if (!busy && !playing && !document.hidden) refresh(); }, 3000);
