"use strict";
const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const n = v => Math.round(v).toLocaleString("en-US");
const usd = v => "$" + n(v);
const date = d => new Date(+String(d).slice(0, 4), +String(d).slice(4, 6) - 1, +String(d).slice(6))
  .toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
const clock = t => t.slice(11, 16);
const many = (c, w) => `${n(c)} ${w}${c === 1 ? "" : "s"}`;
const LOGO = `<span class="logo"><svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="8" fill="#FFC145"/><path d="M9 17l5 5 10-12" fill="none" stroke="#123C69" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/></svg>PayRight</span>`;
const PLAIN = { MUE: "Quantity too high", PTP: "Already included", CUSTOM: "Our own rule" };
const STATUS = { review: "Needs review", clear: "Clear", decided: "Decided", waiting: "Waiting for rules" };
const CHOICE = { pay: "Pay", deny: "Don't pay", ask: "Ask the doctor" };
const VIEWS = { reviewer: [["review", "Review desk"]], rules: [["rules", "Rules"]],
  it: [["system", "Rules and connection"], ["speed", "Speed and accuracy"]] };

let me, page, source, timer;
const ui = { list: "review", open: null, seen: new Set() };

async function api(path, options = {}) {
  if (options.json) options = { method: "POST", ...options, headers: { "Content-Type": "application/json" }, body: JSON.stringify(options.json) };
  let r;
  try { r = await fetch("/api/" + path, options); }
  catch { throw Error("PayRight isn't answering. Check that server.py is still running."); }
  const body = await r.json().catch(() => ({}));
  if (r.status === 401 && me && path !== "login") { stop(); login(); }
  if (!r.ok) throw Error(typeof body.detail === "string" ? body.detail : "Something in the form isn't filled in correctly.");
  return body;
}
function toast(text) {
  const t = $("#toast"); t.textContent = text; t.classList.add("show");
  clearTimeout(timer); timer = setTimeout(() => t.classList.remove("show"), 3500);
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };
function stop() { source?.close(); source = null; me = null; }

/* ---------- sign in ---------- */
const ROLES = { reviewer: "Claims reviewer", rules: "Rules manager", it: "IT team" };
async function login() {
  const paper = `<div class="paper" style="width:min(430px,100%);transform:rotate(-2deg)" aria-hidden="true">
    <header><div><h2>Bill B204518</h2></div><span class="pill review">Needs review</span></header>
    <div class="item"><div class="top"><span class="code">Surgery</span><span>1 unit</span><span class="amt num">$900</span></div></div>
    <div class="item flagged"><div class="top"><span class="code">Stitching</span><span>1 unit</span><span class="amt num">$150</span></div><p class="why">Already included in surgery</p></div>
    <div class="item"><div class="top"><span class="code">X-ray</span><span>2 units</span><span class="amt num">$240</span></div></div>
    <div class="sum"><span>Held <b class="num">$150</b></span><span>Total <b class="num">$1,290</b></span></div></div>`;
  app.innerHTML = `<div class="login"><form>${LOGO}<h1>Pay every bill once, and pay it right.</h1>
    <label class="new" hidden>Your name<input name="fullname" autocomplete="name"></label>
    <label class="new" hidden>Working role<select name="role">${Object.entries(ROLES).map(([k, t]) => `<option value="${k}">${t}</option>`).join("")}</select></label>
    <label>Username<input name="username" autocomplete="username" required></label>
    <label>Password<input name="password" type="password" autocomplete="current-password" required></label>
    <button class="btn main">Sign in</button><p class="error" role="alert"></p>
    <p><span class="ask">New here?</span> <button type="button" class="link">Create an account</button></p><div class="demo"></div></form><aside>${paper}</aside></div>`;
  const form = $("form"), go = async (username, password) => {
    try { me = await api("login", { json: { username, password } }); start(); }
    catch (e) { $(".error").textContent = e.message; }
  };
  let creating = false;
  form.querySelector(".link").onclick = () => {
    creating = !creating;
    form.querySelectorAll(".new").forEach(l => l.hidden = !creating);
    form.fullname.required = creating;
    form.password.autocomplete = creating ? "new-password" : "current-password";
    form.querySelector(".main").textContent = creating ? "Create account" : "Sign in";
    form.querySelector(".ask").textContent = creating ? "Already have an account?" : "New here?";
    form.querySelector(".link").textContent = creating ? "Sign in" : "Create an account";
    $(".error").textContent = "";
  };
  form.onsubmit = async e => {
    e.preventDefault();
    if (!creating) return go(form.username.value, form.password.value);
    try {
      me = await api("register", { json: { name: form.fullname.value, username: form.username.value, password: form.password.value, role: form.role.value } });
      start();
    } catch (e) { $(".error").textContent = e.message; }
  };
  const users = await api("demo-users").catch(() => []);
  $(".demo").innerHTML = `<b>Demo accounts</b>` + users.map((u, i) => `<button type="button" class="btn" data-i="${i}"><span>${esc(u.name)}</span><span class="soft">${ROLES[u.role]}</span></button>`).join("");
  $(".demo").onclick = e => { const b = e.target.closest("button"); if (b) { const u = users[b.dataset.i]; go(u.username, u.password); } };
}

/* ---------- frame ---------- */
async function start() {
  me = await api("me");
  page = VIEWS[me.role][0][0];
  app.innerHTML = `<div class="bar">${LOGO}<nav></nav><span class="live"><i></i><span></span></span><span>${esc(me.name)}, ${ROLES[me.role]}</span><button class="out">Sign out</button></div><div class="demo-note" hidden>Demo rules with made-up codes. Not CMS data.</div><main></main>`;
  $("nav").innerHTML = VIEWS[me.role].map(([k, t]) => `<button data-p="${k}">${t}</button>`).join("");
  $("nav").onclick = e => { if (e.target.dataset.p) { page = e.target.dataset.p; show(); } };
  $(".out").onclick = guard(async () => { await api("logout", { method: "POST" }); stop(); login(); });
  status(me); show();
  source = new EventSource("/api/events");
  let busy = false, again = false;
  source.onmessage = async e => {
    status(JSON.parse(e.data));
    if (busy) { again = true; return; }
    busy = true;
    do { again = false; try { await PAGES[page].refresh?.(); } catch { } } while (again && me);
    busy = false;
  };
  source.onerror = () => status({ lost: true });
}
function status(s) {
  const el = $(".live"); if (!el) return;
  el.classList.toggle("off", !!s.lost || !s.feeding);
  el.lastElementChild.textContent = s.lost ? "Reconnecting" : s.feeding ? "Test bills arriving" : "Listening for bills";
  if (!s.lost) $(".demo-note").hidden = !s.demo;
}
function show() {
  document.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-current", b.dataset.p === page));
  guard(PAGES[page].draw)();
}

/* ---------- review desk ---------- */
const review = {
  async draw() {
    $("main").innerHTML = `<div class="strip"></div><div class="desk"><section class="box list"><div class="tabs" role="tablist">
      ${[["review", "To review"], ["decided", "Decided"], ["clear", "Clear"], ["waiting", "Waiting"]].map(([k, t]) => `<button role="tab" data-v="${k}">${t}</button>`).join("")}</div>
      <div class="rows"></div><footer><button class="btn" id="up">Upload bills (CSV)</button><input type="file" accept=".csv" hidden></footer></section><section id="bill"></section></div>`;
    $(".tabs").onclick = e => { if (e.target.dataset.v) { ui.list = e.target.dataset.v; ui.open = null; ui.seen.clear(); guard(review.refresh)(); } };
    $(".rows").onclick = e => { const b = e.target.closest("button"); if (b) { ui.open = b.dataset.id; review.mark(); guard(review.bill)(); } };
    const file = $("input[type=file]");
    $("#up").onclick = () => file.click();
    file.onchange = guard(async () => {
      const f = new FormData(); f.append("file", file.files[0]); file.value = "";
      const r = await api("upload", { method: "POST", body: f });
      toast(`${many(r.bills, "bill")} received and checked`);
    });
    ui.seen.clear(); await review.refresh();
  },
  async refresh() {
    const list = ui.list, d = await api("queue?view=" + list), x = d.numbers;
    if (page !== "review" || list !== ui.list || !$(".strip")) return;
    $(".strip").innerHTML = [[n(x.to_review), "bills to review"], [usd(x.held), "on hold"], [usd(x.stopped), "stopped by your team"], [x.ms.toFixed(1) + " ms", `to check a bill, ${n(x.bills)} so far`]]
      .map(([a, b]) => `<div><b class="num">${a}</b><span class="soft">${b}</span></div>`).join("");
    document.querySelectorAll(".tabs button").forEach(b => b.setAttribute("aria-selected", b.dataset.v === list));
    const first = !ui.seen.size;
    if (!ui.open && d.items.length) ui.open = d.items[0].id;
    $(".rows").innerHTML = d.items.map(b => `<button data-id="${esc(b.id)}" class="${!first && !ui.seen.has(b.id) ? "new" : ""}"><b>${esc(b.id)}</b><b class="num">${usd(list === "review" ? b.held : b.total)}</b><span class="soft">${esc(b.provider)}, ${many(b.n, "line")}</span><span class="soft">${clock(b.received_at)}</span></button>`).join("")
      || `<p class="empty">${{ review: "Nothing to review. New bills appear here as they arrive.", decided: "No decisions yet.", clear: "No clear bills yet.", waiting: "No bills are waiting for rules." }[list]}</p>`;
    d.items.forEach(b => ui.seen.add(b.id));
    review.mark();
    if (ui.drawn !== ui.open || !$("#bill").innerHTML) await review.bill();
  },
  mark() { document.querySelectorAll(".rows button").forEach(b => b.setAttribute("aria-current", b.dataset.id === ui.open)); },
  async bill(data) {
    ui.drawn = ui.open;
    const el = $("#bill");
    if (!ui.open) { el.innerHTML = `<div class="box empty">Choose a bill from the list.</div>`; return; }
    const b = data || await api("bills/" + encodeURIComponent(ui.open));
    if (b.id !== ui.open || !el.isConnected) return;
    const l0 = b.lines[0], sum = f => b.lines.filter(f).reduce((s, l) => s + l.amount, 0);
    el.innerHTML = `<article class="paper"><header><div><h2>Bill ${esc(b.id)}</h2><span class="soft">Received ${clock(b.received_at)} by ${esc(b.source)}</span></div><span><span class="pill ${b.status}">${STATUS[b.status]}</span></span></header>
      <div class="facts"><span>Patient <b>${esc(l0.patient)}</b></span><span>Doctor <b>${esc(l0.provider)}</b></span><span>Service date <b>${date(l0.day)}</b></span>${b.related.length ? `<span>Same visit as <b>${b.related.map(esc).join(", ")}</b></span>` : ""}</div>
      ${b.lines.map(l => {
        const open = l.state === "flagged" && !l.decision;
        return `<div class="item ${open ? "flagged" : l.decision ? "done " + l.decision : ""}" data-line="${l.id}"><div class="top"><span><span class="code">${esc(l.code)}</span> <span class="soft">line ${l.line_no}${l.mods ? ", modifier " + esc(l.mods) : ""}</span></span><span class="num">${many(l.units, "unit")}</span><span class="amt num">${usd(l.amount)}</span></div>
        ${l.flags.map(f => `<p class="why">${f.rule === "PTP" ? "" : PLAIN[f.rule] + ". "}${esc(f.reason)}</p><p class="ref">Rule ${esc(f.rule_id)}, table ${esc(f.version)}</p>`).join("")}
        ${open ? `<div class="acts"><button class="btn no" data-d="deny">Don't pay</button><button class="btn" data-d="pay">Pay</button><button class="btn" data-d="ask">Ask the doctor</button><input placeholder="Note (optional)" aria-label="Note for line ${l.line_no}" maxlength="500"></div>` : ""}
        ${l.decision ? `<p style="margin-top:7px"><span class="pill ${l.decision}">${CHOICE[l.decision]}</span> ${esc(l.decided_by)} at ${clock(l.decided_at)}${l.note ? `: ${esc(l.note)}` : ""} <button class="link" data-undo>Undo</button></p>` : ""}</div>`;
      }).join("")}
      <div class="sum"><span>On hold <b class="num">${usd(sum(l => l.state === "flagged" && !l.decision || l.decision === "ask"))}</b></span><span>To pay <b class="num">${usd(sum(l => l.state === "ok" || l.decision === "pay"))}</b></span></div></article>`;
    el.onclick = guard(async e => {
      const row = e.target.closest("[data-line]"); if (!row) return;
      const d = e.target.dataset.d, path = `lines/${row.dataset.line}/decision`;
      if (d) {
        const r = await api(path, { json: { decision: d, note: $("input", row).value } });
        if (r.status !== "review" && ui.list === "review") { toast(`Bill ${r.id} is finished`); ui.open = null; await review.refresh(); }
        else await review.bill(r);
      } else if ("undo" in e.target.dataset) await review.bill(await api(path, { method: "DELETE" }));
    });
  }
};

/* ---------- rules manager ---------- */
const rules = {
  edit: null,
  async draw() {
    $("main").innerHTML = `<div class="two"><section class="box pad"><div class="head"><h2 id="mode">New rule</h2><button class="link" id="cancel" hidden>Write a new rule instead</button></div>
      <textarea class="write" rows="2" aria-label="Rule in plain English" maxlength="300"></textarea><div class="result"></div></section>
      <section class="box pad"><h2>Rules in use</h2><div id="rules"></div></section></div>`;
    const box = $(".write"); let wait;
    box.oninput = () => { clearTimeout(wait); wait = setTimeout(rules.preview, 350); };
    $("#cancel").onclick = () => { rules.pick(null, ""); box.focus(); };
    $("#rules").onclick = guard(async e => {
      const { edit, off, back, v } = e.target.dataset;
      if (edit) rules.pick(edit, rules.data.find(r => r.id === edit).text);
      if (off) { await api(`rules/${off}/off`, { method: "POST" }); toast(`${off} is switched off`); }
      if (back) { await api(`rules/${back}/restore?version=${v}`, { method: "POST" }); toast(`${back} is back to version ${v}`); }
      if (off || back) await rules.refresh();
    });
    rules.edit = null; await rules.refresh();
    box.value = rules.examples[0]; await rules.preview();
  },
  pick(id, text) {
    rules.edit = id; $("#mode").textContent = id ? `New version of ${id}` : "New rule"; $("#cancel").hidden = !id;
    $(".write").value = text; rules.preview();
  },
  async preview() {
    const text = $(".write").value.trim(), out = $(".result");
    if (!text) { out.innerHTML = `<p class="soft">Try: ${rules.examples.map(esc).join("<br>")}</p>`; return; }
    let p;
    try { p = await api("rules/preview", { json: { text, rule_id: rules.edit } }); }
    catch (e) { if ($(".write")?.value.trim() === text) out.innerHTML = `<p class="note">${esc(e.message)}</p>`; return; }
    if ($(".write")?.value.trim() !== text) return;
    out.innerHTML = `<p><b>${esc(p.meaning)}</b></p>
      <p class="impact"><b class="num">${n(p.new)}</b><span>more ${p.new === 1 ? "line" : "lines"} flagged, worth ${usd(p.amount)}, out of ${n(p.checked)} ${p.kind}</span></p>
      ${p.clashes.length ? p.clashes.map(([k, t]) => `<p class="note">${esc(k)}: ${esc(t)}</p>`).join("") : `<p class="note fine">No clash with other rules</p>`}
      ${p.examples.length ? `<table><tr><th>Bill</th><th>Reason</th><th class="r">Amount</th></tr>${p.examples.map(x => `<tr><td>${esc(x.claim)}, line ${x.line}</td><td>${esc(x.reason)}</td><td class="r num">${usd(x.amount)}</td></tr>`).join("")}</table>` : ""}
      <div><button class="btn main" id="pub">Publish ${rules.edit ? "new version" : "rule"}</button></div>`;
    $("#pub").onclick = guard(async () => {
      const r = await api("rules", { json: { text, rule_id: rules.edit } });
      toast(`${r.id} version ${r.version} is live for new bills`); rules.pick(null, ""); await rules.refresh();
    });
  },
  async refresh() {
    const d = await api("rules"); if (page !== "rules" || !$("#rules")) return;
    rules.data = d.rules; rules.examples = d.examples;
    const opened = new Set([...document.querySelectorAll("#rules details[open]")].map(x => x.dataset.id));
    $("#rules").innerHTML = d.rules.map(r => `<div class="rule"><div class="row"><div><b>${esc(r.id)}</b> <span class="pill ${r.active ? "ok" : "off"}">${r.active ? "Live" : "Off"}</span><p>${esc(r.meaning)}</p></div>
      ${r.active ? `<div class="acts" style="margin:0;flex-wrap:nowrap"><button class="btn" data-edit="${esc(r.id)}">Edit</button><button class="btn no" data-off="${esc(r.id)}">Switch off</button></div>` : ""}</div>
      <details data-id="${esc(r.id)}" ${opened.has(r.id) ? "open" : ""}><summary>${many(r.history.length, "version")}</summary><table>${r.history.map((h, i) => `<tr><td>v${h.version}</td><td>${esc(h.meaning)}<br><span class="soft">${esc(h.action)} at ${clock(h.saved_at)}</span></td><td class="r">${i || !r.active ? `<button class="link" data-back="${esc(r.id)}" data-v="${h.version}">Use this</button>` : ""}</td></tr>`).join("")}</table></details></div>`).join("")
      || `<p class="empty">No rules of your own yet. The official quarterly rules are always checked.</p>`;
  }
};

/* ---------- IT team ---------- */
const system = {
  async draw() {
    $("main").innerHTML = `<div class="two"><div class="stack"><section class="box pad"><h2>Quarterly rules</h2><div id="tables"></div></section>
      <section class="box pad"><h2 style="margin-bottom:14px">Load a quarter</h2><form class="fields"><label>Quarter<input name="quarter" placeholder="2027Q1" pattern="20[0-9]{2}[Qq][1-4]" title="Write it like 2027Q1" required></label>
      <label>PTP files, all parts<input name="ptp" type="file" accept=".zip,.txt,.csv" multiple required></label><label>MUE file<input name="mue" type="file" accept=".zip,.txt,.csv" multiple required></label>
      <div><button class="btn main">Load rules</button></div></form></section></div>
      <div class="stack"><section class="box pad"><h2 style="margin-bottom:14px">Connection for incoming bills</h2><div class="fields"><div><b>Send bills to</b><div class="copy"><code id="url"></code><button class="btn" data-c="url">Copy</button></div></div>
      <div><b>API key</b><div class="copy"><code id="key">Hidden</code><button class="btn" id="reveal">Show</button><button class="btn" data-c="key">Copy</button></div></div>
      <div class="head" style="margin:4px 0 0"><div><b>Test feed</b><br><span class="soft" id="feedtext"></span></div><button class="btn" id="feed"></button></div></div></section>
      <section class="box pad"><h2>Activity</h2><div class="log"></div></section></div></div>`;
    const form = $("form");
    form.onsubmit = e => { e.preventDefault(); guard(async () => {
      const b = $("button", form), f = new FormData(form); f.set("quarter", form.quarter.value.toUpperCase());
      b.disabled = true; b.textContent = "Loading, bills are still being checked";
      try { const r = await api("quarters", { method: "POST", body: f }); toast(`${r.version} is live with ${n(r.pairs)} pairs`); form.reset(); }
      finally { b.disabled = false; b.textContent = "Load rules"; }
    })(); };
    $("#feed").onclick = guard(async () => { await api("feed/" + (system.data.feeding ? "off" : "on"), { method: "POST" }); });
    $("#reveal").onclick = e => { system.shown = !system.shown; $("#key").textContent = system.shown ? system.data.key : "Hidden"; e.target.textContent = system.shown ? "Hide" : "Show"; };
    system.shown = false;
    document.querySelectorAll("[data-c]").forEach(b => b.onclick = guard(async () => { await navigator.clipboard.writeText(system.data[b.dataset.c]); toast("Copied"); }));
    await system.refresh();
  },
  async refresh() {
    const d = system.data = await api("system"); if (page !== "system" || !$("#tables")) return;
    $("#tables").innerHTML = `<table><tr><th>Quarter</th><th>Version</th><th class="r">Pairs</th><th class="r">Limits</th></tr>${d.tables.map(t => `<tr><td><b>${t.quarter}</b></td><td>${t.version}</td><td class="r num">${n(t.pairs)}</td><td class="r num">${n(t.limits)}</td></tr>`).join("")}</table>`;
    $("#url").textContent = d.url;
    $("#feed").textContent = d.feeding ? "Stop" : "Start";
    $("#feedtext").textContent = d.feeding ? "Sending made-up bills every few seconds" : "Off";
    $(".log").innerHTML = `<table>${d.log.map(l => `<tr><td class="num soft">${clock(l.at)}</td><td><b>${esc(l.who)}</b></td><td>${esc(l.what)}</td></tr>`).join("")}</table>`;
  }
};
const speed = {
  async draw() {
    $("main").innerHTML = `<div class="two"><section class="box pad"><div class="head"><h2>Speed test</h2><div class="acts" style="margin:0"><select aria-label="Bill lines" style="width:auto"><option value="1000000">1,000,000 lines</option><option value="500000">500,000 lines</option><option value="100000">100,000 lines</option></select><button class="btn main" id="run">Start</button></div></div>
      <p class="soft">Made-up bills. A new quarter's rules load while they are being checked.</p><div id="speed"></div></section>
      <section class="box pad"><h2>Accuracy</h2><div id="acc"></div></section></div>`;
    $("#run").onclick = guard(async () => { await api("speed?n=" + $("select").value, { method: "POST" }); });
    speed.refresh();
    const a = await api("accuracy"), pct = v => Math.round(v * 100) + "%";
    if ($("#acc")) $("#acc").innerHTML = `<p><b>${a.cases.filter(c => c.ok).length} of ${a.cases.length}</b> hand-written test bills pass. Precision ${pct(a.precision)}, recall ${pct(a.recall)}.</p><p class="soft">Our own test bills, not real hospital bills.</p><div class="cases">${a.cases.map(c => `<p><span class="pill ${c.ok ? "ok" : "deny"}">${c.ok ? "Pass" : "Fail"}</span> ${esc(c.name)}</p>`).join("")}</div>`;
  },
  async refresh() {
    const s = (await api("system")).speed; if (page !== "speed" || !$("#speed")) return;
    $("#run").disabled = s.running;
    if (!s.stage) { $("#speed").innerHTML = ""; return; }
    if (s.error) { $("#speed").innerHTML = `<p class="note">The test failed: ${esc(s.error)}</p>`; return; }
    const cut = s.switch ?? s.done;
    $("#speed").innerHTML = `<div class="meter"><i style="width:${cut * 100}%"></i><i class="after" style="left:${cut * 100}%;width:${(s.done - cut) * 100}%"></i></div>
      <p class="key"><span><i style="background:#8FB2D6"></i>Before the new rules</span><span><i style="background:#123C69"></i>After they went live</span></p>
      ${s.stage === "Done" ? `<table style="margin-top:12px"><tr><td>Time</td><td class="r num"><b>${s.seconds.toFixed(1)} seconds</b></td></tr><tr><td>Speed</td><td class="r num">${n(s.per_second)} lines per second</td></tr><tr><td>Lines checked</td><td class="r num">${n(s.checked)}</td></tr><tr><td>Lines dropped</td><td class="r num"><b>${n(s.dropped)}</b></td></tr></table>`
        : `<p style="margin-top:12px"><b>${esc(s.stage)}</b>, ${Math.round(s.done * 100)}%</p>`}`;
  }
};
const PAGES = { review, rules, system, speed };

(async () => { try { me = await api("me"); await start(); } catch { stop(); login(); } })();
