"use strict";
/* NetHub UI. DOM is built with h() (textContent only) so API data can never inject markup. */
const $ = (s, e = document) => e.querySelector(s);
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const c of kids.flat(9)) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}
for (const m of ["append", "prepend", "replaceChildren"]) {   // never render stray false/null from `cond && node`
  const orig = Element.prototype[m];
  Element.prototype[m] = function (...k) { return orig.apply(this, k.filter(x => x != null && x !== false)); };
}
const S = { user: null, view: null, timer: null };
async function api(path, method = "GET", body) {
  const r = await fetch("/api" + path, { method, headers: { "Content-Type": "application/json", "X-NetHub": "1" },
    body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401 && path !== "/login" && path !== "/me") { S.user = null; boot(); throw new Error("signed out"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg, bad) { const t = h("div", { class: "toast" + (bad ? " bad" : "") }, msg); document.body.append(t); setTimeout(() => t.remove(), bad ? 6000 : 2800); }
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { if (e.message !== "signed out") toast(e.message, true); } };

const fmt = {
  bps(v) { v = +v || 0; const u = ["bps", "Kbps", "Mbps", "Gbps", "Tbps"]; let i = 0; while (v >= 1000 && i < 4) { v /= 1000; i++; } return (i ? v.toFixed(v < 10 ? 2 : 1) : Math.round(v)) + " " + u[i]; },
  ago(ts) { if (!ts) return "never"; const s = Math.max(0, Date.now() / 1000 - ts); if (s < 90) return Math.round(s) + "s ago"; if (s < 5400) return Math.round(s / 60) + "m ago"; if (s < 129600) return Math.round(s / 3600) + "h ago"; return Math.round(s / 86400) + "d ago"; },
  up(s) { if (s == null) return "–"; const d = Math.floor(s / 86400), hh = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return d ? `${d}d ${hh}h` : hh ? `${hh}h ${m}m` : `${m}m`; },
  time(ts) { return new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }); },
  ms: v => v == null ? "–" : v.toFixed(v < 10 ? 1 : 0) + " ms",
};
const dot = s => h("span", { class: "dot " + (s || "") , title: s });
const pill = (t, c) => h("span", { class: "pill " + (c || t) }, t);

/* ---------- charts ---------- */
function chart(series, { unit = v => v, height = 150 } = {}) {
  const W = 640, H = height, P = { l: 68, r: 8, t: 8, b: 20 };
  const NS = "http://www.w3.org/2000/svg", el = (n, a) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); return e; };
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img" });
  const pts = series.flatMap(s => s.data);
  if (!pts.length) { const t = el("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }); t.textContent = "No data yet"; svg.append(t); return svg; }
  const x0 = Math.min(...pts.map(p => p.t)), x1 = Math.max(...pts.map(p => p.t), x0 + 1), ymax = Math.max(...pts.map(p => p.v), 1e-9) * 1.1;
  const X = t => P.l + (t - x0) / (x1 - x0) * (W - P.l - P.r), Y = v => H - P.b - v / ymax * (H - P.t - P.b);
  for (let i = 0; i <= 3; i++) { const v = ymax * i / 3, y = Y(v); svg.append(el("line", { x1: P.l, x2: W - P.r, y1: y, y2: y, stroke: "var(--line)" })); const t = el("text", { x: P.l - 6, y: y + 3, "text-anchor": "end" }); t.textContent = unit(v); svg.append(t); }
  for (let i = 0; i <= 4; i++) { const t0 = x0 + (x1 - x0) * i / 4, t = el("text", { x: X(t0), y: H - 5, "text-anchor": i == 0 ? "start" : i == 4 ? "end" : "middle" }); t.textContent = new Date(t0 * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); svg.append(t); }
  for (const s of series) { if (!s.data.length) continue;
    const d = s.data.map((p, i) => (i ? "L" : "M") + X(p.t).toFixed(1) + " " + Y(p.v).toFixed(1)).join(" ");
    svg.append(el("path", { d: d + ` L${X(s.data.at(-1).t)} ${H - P.b} L${X(s.data[0].t)} ${H - P.b}Z`, fill: s.color, opacity: .1 }));
    svg.append(el("path", { d, fill: "none", stroke: s.color, "stroke-width": 1.8, "stroke-linejoin": "round" })); }
  return svg;
}
const legend = s => h("div", { class: "mute", style: "display:flex;gap:14px;font-size:12px;margin-top:4px" }, s.map(x => h("span", {}, h("span", { style: `display:inline-block;width:10px;height:10px;border-radius:2px;background:${x.color};margin-right:5px` }), x.name)));
const COL = { in: "var(--in)", out: "var(--out)", lat: "var(--info)", err: "var(--down)" };

/* ---------- modal / forms ---------- */
function modal(title, fields, onSubmit, submitLabel = "Save", extra) {
  const inputs = {};
  const body = fields.map(f => {
    let inp;
    if (f.type === "select") inp = h("select", {}, f.options.map(o => h("option", { value: o.value ?? o, selected: String(o.value ?? o) === String(f.value ?? "") }, o.label ?? o)));
    else if (f.type === "textarea") inp = h("textarea", { rows: f.rows || 5, placeholder: f.placeholder }, f.value || "");
    else if (f.type === "checkbox") inp = h("input", { type: "checkbox", checked: !!f.value, style: "width:auto" });
    else inp = h("input", { type: f.type || "text", value: f.value ?? "", placeholder: f.placeholder, autocomplete: "off" });
    inputs[f.name] = inp;
    return h("div", { class: "fld" }, h("label", {}, f.label), inp, f.hint && h("div", { class: "hint" }, f.hint));
  });
  const close = () => ov.remove();
  const form = h("form", { onsubmit: guard(async e => { e.preventDefault(); const v = {}; for (const f of fields) { const i = inputs[f.name]; v[f.name] = f.type === "checkbox" ? i.checked : i.value; } if (await onSubmit(v) !== false) close(); }) },
    h("h3", {}, title), body, extra, h("div", { class: "bar", style: "margin:14px 0 0;justify-content:flex-end" }, h("button", { type: "button", onclick: close }, "Cancel"), h("button", { class: "pri", type: "submit" }, submitLabel)));
  const ov = h("div", { class: "modal", onmousedown: e => e.target === ov && close() }, h("div", { class: "box" }, form));
  document.body.append(ov); (ov.querySelector("input,select,textarea") || {}).focus?.();
}
const confirmBox = (msg, fn) => modal("Confirm", [], fn, "Yes, do it", h("p", {}, msg));
const table = (cols, rows, opts = {}) => rows.length ? h("div", { class: "tw" }, h("table", {}, h("thead", {}, h("tr", {}, cols.map(c => h("th", { class: c.num ? "num" : "" }, c.h)))),
  h("tbody", {}, rows.map(r => h("tr", { class: opts.click ? "click" : "", onclick: opts.click && (() => opts.click(r)) }, cols.map(c => h("td", { class: (c.num ? "num " : "") + (c.cls || ""), "data-label": c.h || "" }, c.f(r)))))))) : h("div", { class: "empty card" }, opts.empty || "Nothing here yet.");

/* ---------- views ---------- */
/* ---------- adopt: enable SNMP over SSH ---------- */
async function adoptForm(targets) {
  const creds = await api("/credentials"), n = (targets.ids || []).length + (targets.hosts || []).length;
  modal(`Enable SNMP on ${n} device${n == 1 ? "" : "s"}`, [
    { name: "ssh_cred_id", label: "SSH login to use (a credential with username and password)", type: "select", options: [{ value: "", label: "(each device's own credential)" }, ...creds.map(c => ({ value: c.id, label: c.name + (c.username ? ` (${c.username})` : " - no username") }))] },
    { name: "version", label: "SNMP version", type: "select", value: "2c", options: ["2c", "3"] },
    { name: "community", label: "v2c community - leave empty to generate a random one", placeholder: "generate automatically" },
    { name: "snmp_user", label: "v3 user (v3 only)" }, { name: "snmp_auth_pass", label: "v3 auth password, min 8 (v3 only)", type: "password" }, { name: "snmp_priv_pass", label: "v3 privacy password, min 8, optional (v3 only)", type: "password" },
    { name: "location", label: "Location to write on the device", placeholder: "e.g. HQ rack 4" }, { name: "contact", label: "Contact to write on the device", placeholder: "e.g. netops@example.com" },
    { name: "new_cred_name", label: "Name for the saved credential (optional)" },
    { name: "dry_run", label: "Dry run first - show what would be sent and change nothing", type: "checkbox", value: true },
  ], async v => {
    const r = await api("/adopt", "POST", { device_ids: targets.ids || [], hosts: targets.hosts || [], ssh_cred_id: v.ssh_cred_id ? +v.ssh_cred_id : undefined, version: v.version, community: v.community,
      snmp_user: v.snmp_user, snmp_auth_pass: v.snmp_auth_pass, snmp_priv_pass: v.snmp_priv_pass, location: v.location, contact: v.contact, new_cred_name: v.new_cred_name, dry_run: v.dry_run });
    adoptResults(r);
    if (!r.dry_run) route();
  }, "Run", h("div", { class: "mute", style: "font-size:12.5px" }, "NetHub logs in over SSH, backs up the config, adds SNMP, then checks that SNMP answers before saving the credential. The device keeps working throughout; only SNMP lines are added."));
}
function vlanSyncForm(plan) {
  const vals = {}, dry = h("input", { type: "checkbox", checked: true }), inputs = {};
  const box = h("div", {}, plan.map(p => {
    vals[p.vlan_id] = p.proposed;
    inputs[p.vlan_id] = h("input", { value: p.proposed, style: "width:200px", oninput: e => vals[p.vlan_id] = e.target.value });
    return h("div", { class: "card", style: "margin-bottom:8px" }, h("div", { class: "bar", style: "margin:0 0 6px" }, h("b", {}, "VLAN " + p.vlan_id), h("span", { class: "mute" }, "currently: " + (p.options.join(", ") || "-")), h("span", { class: "sp" }), "Name for all devices: ", inputs[p.vlan_id]),
      h("div", { class: "mute" }, p.changes.map(c => `${c.device} (${c.from || "unnamed"})${c.supported ? "" : " - not supported: " + c.reason}`).join(" · ")));
  }));
  const ov = h("div", { class: "modal", onmousedown: e => e.target === ov && ov.remove() }, h("div", { class: "box", style: "width:min(780px,100%)" },
    h("h3", {}, "Make VLAN names match"),
    h("div", { class: "mute", style: "margin-bottom:10px" }, "Pick one name per VLAN (the most common one is pre-filled). NetHub renames it on every device that differs, after backing each one up. UniFi names are changed on the controller."),
    box, h("label", { class: "mute" }, dry, " Dry run (show the commands, change nothing)"),
    h("div", { class: "bar", style: "justify-content:flex-end;margin:10px 0 0" }, h("button", { onclick: () => ov.remove() }, "Cancel"),
      h("button", { class: "pri", onclick: guard(async () => {
        const r = await api("/vlans/sync", "POST", { names: vals, vlans: plan.map(p => p.vlan_id), dry_run: dry.checked });
        ov.remove(); adoptResults(r); if (!r.dry_run) route();
      }) }, "Run"))));
  document.body.append(ov);
}
function nbCell(r) {
  const n = r.neighbors || [];
  if (!n.length) return "";
  return h("span", {}, ...n.flatMap((x, k) => [k ? h("br") : null,
    h("span", { title: [x.proto.toUpperCase(), x.descr, x.chassis].filter(Boolean).join(" · ") }, (x.name || x.chassis || "?") + (x.port ? " (" + x.port + ")" : ""))]));
}
async function lldpPushForm(preset) {
  const devs = (await api("/devices?limit=2000")).items.filter(d => (d.caps || []).includes("lldp_setup"));
  if (!devs.length) return toast("No device with a CLI driver to push LLDP to", true);
  const ov = h("div", { class: "modal", onmousedown: e => e.target === ov && ov.remove() }), boxes = devs.map(d => h("input", { type: "checkbox", style: "width:auto", checked: preset ? preset.includes(d.id) : false, "data-id": d.id }));
  const mode = h("select", {}, h("option", { value: "1" }, "Enable LLDP"), h("option", { value: "0" }, "Disable LLDP")), dry = h("input", { type: "checkbox", checked: true, style: "width:auto" });
  ov.append(h("div", { class: "box", style: "width:min(620px,100%)" }, h("h3", {}, "Push LLDP configuration"),
    h("p", { class: "mute" }, "Turns LLDP on (or off) globally over SSH using each device's own login. Cisco IOS and Aruba CX have a built-in command; other CLI switches need the device variable cli_lldp_lines (the dry run tells you). The config is backed up first and saved after."),
    h("div", { class: "fld" }, h("label", {}, "Action"), mode),
    h("div", { class: "fld" }, h("label", {}, "Devices"), h("div", { style: "max-height:240px;overflow:auto" }, devs.map((d, i) => h("label", { style: "display:flex;gap:8px;padding:2px 0" }, boxes[i], d.name, h("span", { class: "mute" }, d.vendor || ""))))),
    h("label", { style: "display:flex;gap:8px;margin:10px 0" }, dry, "Dry run (show the commands, change nothing)"),
    h("div", { class: "bar", style: "justify-content:flex-end;margin:0" }, h("button", { onclick: () => ov.remove() }, "Cancel"),
      h("button", { class: "pri", onclick: guard(async () => {
        const ids = boxes.filter(b => b.checked).map(b => +b.dataset.id);
        if (!ids.length) return toast("Tick at least one device", true);
        const r = await api("/lldp/push", "POST", { device_ids: ids, enable: mode.value === "1", dry_run: dry.checked });
        ov.remove(); adoptResults(r); if (!r.dry_run) route();
      }) }, "Run"))));
  document.body.append(ov);
}

function adoptResults(r) {
  const close = () => ov.remove(), cls = s => s === "ok" ? "up" : s === "dry" ? "info" : s === "unverified" ? "warning" : "down";
  const ov = h("div", { class: "modal", onmousedown: e => e.target === ov && close() }, h("div", { class: "box", style: "width:min(780px,100%)" },
    h("h3", {}, r.dry_run ? "Dry run - nothing was changed" : (r.title || "Adoption results")),
    r.generated_community && h("div", { class: "warnbar" }, "Generated SNMP community: ", h("b", { class: "mono" }, r.generated_community), " - saved (encrypted) in the new credential and shown only this once."),
    r.dry_run && h("div", { class: "mute", style: "margin-bottom:10px" }, "Review the commands, then run again with the dry-run box unticked."),
    r.results.map(x => h("div", { class: "card", style: "margin-bottom:10px" }, h("div", { class: "bar", style: "margin-bottom:6px" }, h("b", {}, x.device), h("span", { class: "mono mute" }, x.host), pill(x.status === "dry" ? "dry run" : x.status, cls(x.status))),
      x.lines && h("pre", {}, x.lines), x.steps.length > 0 && h("ul", { style: "margin:8px 0 0 18px" }, x.steps.map(t => h("li", {}, t))),
      x.message && h("div", { class: x.status === "ok" || x.status === "dry" ? "mute" : "err", style: "margin-top:6px" }, x.message))),
    h("div", { class: "bar", style: "justify-content:flex-end;margin:0" }, h("button", { class: "pri", onclick: close }, "Close"))));
  document.body.append(ov);
}

const views = {};
views.dashboard = async el => {
  const [s, cfg] = await Promise.all([api("/summary"), api("/settings")]);
  const up = s.status.up || 0, down = s.status.down || 0, unk = (s.status.unknown || 0);
  const stale = s.poller_age == null ? null : Date.now() / 1000 - s.poller_age > Math.max(180, cfg.poll_interval * 3);
  const tr = k => ({ name: k === "in_bps" ? "Inbound" : "Outbound", color: k === "in_bps" ? COL.in : COL.out, data: s.traffic.filter(x => x.key === k).map(x => ({ t: x.t, v: x.v })) });
  const series = [tr("in_bps"), tr("out_bps")], maxv = Math.max(...s.vendors.map(v => v.n), 1);
  el.append(h("h1", {}, "Overview"), h("div", { class: "sub" }, "Live state of every monitored device"),
    stale && h("div", { class: "warnbar" }, "No device has been polled recently - is the nethub-poller service running? (systemctl status nethub-poller)"),
    h("div", { class: "grid g4" },
      kpi(s.total.n, "Devices"), kpi(up, "Up", "ok"), kpi(down, "Down", down ? "bad" : ""), kpi(unk, "Unknown / not polled yet"),
      kpi((s.events.critical || 0), "Critical alerts (24h)", s.events.critical ? "bad" : ""), kpi((s.events.warning || 0), "Warnings (24h)", s.events.warning ? "warn" : ""),
      kpi(fmt.bps(s.total.i), "Inbound now"), kpi(fmt.bps(s.total.o), "Outbound now")),
    h("div", { class: "grid g2", style: "margin-top:14px" },
      h("div", { class: "card" }, h("h2", {}, "Aggregate traffic, 6 h"), chart(series, { unit: fmt.bps }), legend(series)),
      h("div", { class: "card" }, h("h2", {}, "Devices by vendor"), h("div", { class: "bars" }, s.vendors.length ? s.vendors.map(v => h("div", { class: "row" }, h("span", {}, v.vendor),
        h("div", { class: "b" }, h("i", { style: `width:${(v.up || 0) / maxv * 100}%;background:var(--up)` }), h("i", { style: `width:${(v.down || 0) / maxv * 100}%;background:var(--down)` }), h("i", { style: `width:${(v.n - (v.up || 0) - (v.down || 0)) / maxv * 100}%;background:var(--unk)` })),
        h("span", { class: "num mute" }, `${v.up || 0}/${v.n} up`))) : h("div", { class: "empty" }, "No devices yet - add one or run discovery.")))),
    h("div", { class: "grid g2", style: "margin-top:14px" },
      h("div", {}, h("h2", {}, "Down now"), table([{ h: "Device", f: r => r.name }, { h: "Address", f: r => r.host, cls: "mono" }, { h: "Last seen", f: r => fmt.ago(r.last_seen) }], s.down, { click: r => go("device/" + r.id), empty: "Everything is reachable." })),
      h("div", {}, h("h2", {}, "Interfaces with new errors"), table([{ h: "Device", f: r => r.device }, { h: "Port", f: r => r.name }, { h: "New", num: 1, f: r => r.err_delta }, { h: "Total", num: 1, f: r => r.err_total }], s.bad_interfaces, { click: r => go("device/" + r.device_id), empty: "No interface errors in the last poll." }))),
    h("div", { style: "margin-top:14px" }, h("h2", {}, "Latest events"), await eventsTable({ limit: 10 }, true)));
};
const kpi = (v, l, c) => h("div", { class: "card kpi " + (c || "") }, h("div", { class: "v" }, v), h("div", { class: "l" }, l));

async function eventsTable(q, compact) {
  const ev = await api("/events?" + new URLSearchParams(q));
  return table([...(compact ? [] : [{ h: "", f: r => h("input", { type: "checkbox", "data-id": r.id, onclick: e => e.stopPropagation() }) }]),
    { h: "Time", f: r => fmt.time(r.ts) }, { h: "Severity", f: r => pill(r.severity) }, { h: "Device", f: r => r.device || "–" }, { h: "Event", cls: "wrap", f: r => r.message }],
    ev, { empty: "No events match.", click: r => r.device_id && go("device/" + r.device_id) });
}
views.events = async el => {
  const f = S.evf || (S.evf = { severity: "", acked: "0", since: "168" });
  const box = h("div", {});
  const load = guard(async () => { box.replaceChildren(await eventsTable({ ...f, limit: 500 })); });
  const sel = (k, opts) => h("select", { onchange: e => { f[k] = e.target.value; load(); } }, opts.map(([v, l]) => h("option", { value: v, selected: f[k] === v }, l)));
  el.append(h("h1", {}, "Events & errors"), h("div", { class: "sub" }, "Device up/down, link flaps, interface errors, reboots, config changes"),
    h("div", { class: "bar" }, sel("severity", [["", "All severities"], ["critical", "Critical"], ["warning", "Warning"], ["info", "Info"]]),
      sel("acked", [["0", "Unacknowledged"], ["", "All"], ["1", "Acknowledged"]]), sel("since", [["24", "Last 24 h"], ["168", "Last 7 d"], ["720", "Last 30 d"]]), h("span", { class: "sp" }),
      h("button", { onclick: guard(async () => { const ids = [...box.querySelectorAll("input[data-id]:checked")].map(i => +i.dataset.id); if (!ids.length) return toast("Tick the events to acknowledge"); await api("/events/ack", "POST", { ids }); load(); refreshBadge(); }) }, "Acknowledge selected"),
      h("button", { onclick: guard(async () => { await api("/events/ack", "POST", { all: true }); load(); refreshBadge(); }) }, "Acknowledge all")), box);
  await load();
};

views.devices = async el => {
  const f = S.devf || (S.devf = { q: "", status: "", vendor: "" });
  const [drv, creds, groups] = await Promise.all([api("/drivers"), api("/credentials"), api("/groups")]);
  const box = h("div", {});
  const load = guard(async () => {
    const r = await api("/devices?" + new URLSearchParams(Object.fromEntries(Object.entries(f).filter(([, v]) => v))));
    box.replaceChildren(h("div", { class: "mute", style: "margin-bottom:6px" }, `${r.total} device${r.total == 1 ? "" : "s"}`),
      table([{ h: "Name", f: d => h("span", {}, dot(d.status), d.name) }, { h: "Address", cls: "mono", f: d => d.host }, { h: "Vendor / driver", f: d => d.vendor + (d.driver !== "generic" ? " · " + d.driver : "") },
        { h: "Model", f: d => d.model || "–" }, { h: "Site", f: d => d.site || "–" }, { h: "Uptime", num: 1, f: d => fmt.up(d.uptime_s) }, { h: "Latency", num: 1, f: d => fmt.ms(d.latency_ms) },
        { h: "In", num: 1, f: d => fmt.bps(d.in_bps) }, { h: "Out", num: 1, f: d => fmt.bps(d.out_bps) }, { h: "Errors", num: 1, f: d => d.err_delta ? h("span", { class: "err" }, d.err_delta) : 0 }, { h: "Last seen", f: d => fmt.ago(d.last_seen) }],
        r.items, { click: d => go("device/" + d.id), empty: "No devices match. Add one, or use Discovery to scan a subnet." }));
  });
  S.refresh = load;
  const inp = h("input", { type: "search", placeholder: "Search name, address, tag…", value: f.q, oninput: e => { f.q = e.target.value; clearTimeout(S.dt); S.dt = setTimeout(load, 250); } });
  el.append(h("h1", {}, "Devices"), h("div", { class: "sub" }, "Everything under management"),
    h("div", { class: "bar" }, inp, h("select", { onchange: e => { f.status = e.target.value; load(); } }, [["", "Any status"], ["up", "Up"], ["down", "Down"], ["unknown", "Unknown"]].map(([v, l]) => h("option", { value: v, selected: f.status === v }, l))),
      h("select", { onchange: e => { f.vendor = e.target.value; load(); } }, [["", "Any vendor"], ...["Ubiquiti", "Delta", "Quanta", "Netgear", "OpenWrt", "Cisco"].map(v => [v, v])].map(([v, l]) => h("option", { value: v, selected: f.vendor === v }, l))),
      h("span", { class: "sp" }), h("button", { class: "pri", onclick: () => deviceForm(null, drv, creds, groups) }, "+ Add device")), box);
  await load();
};

function deviceForm(d, drv, creds, groups) {
  const vendorOf = k => (drv.find(x => x.key === k) || {}).vendor || "";
  const note = h("div", { class: "hint mute" }, "");
  const upd = k => { const x = drv.find(y => y.key === k); note.textContent = x ? `${x.notes}  Capabilities: ${x.capabilities.join(", ") || "reachability only"}.` : ""; };
  upd(d ? d.driver : drv[0].key);
  modal(d ? "Edit " + d.name : "Add device", [
    { name: "name", label: "Name", value: d?.name }, { name: "host", label: "Address (IP or hostname)", value: d?.host },
    { name: "driver", label: "Driver (platform)", type: "select", value: d?.driver || "snmp", options: drv.map(x => ({ value: x.key, label: `${x.vendor} - ${x.label}` })) },
    { name: "cred_id", label: "Credentials", type: "select", value: d?.cred_id || "", options: [{ value: "", label: "(none)" }, ...creds.map(c => ({ value: c.id, label: c.name }))] },
    { name: "group_id", label: "Group", type: "select", value: d?.group_id || "", options: [{ value: "", label: "(none)" }, ...groups.map(c => ({ value: c.id, label: c.name }))] },
    { name: "site", label: "Site / location", value: d?.site }, { name: "poll_interval", label: "Poll interval in seconds (blank = global default; use 300 for UniFi controllers)", type: "number", value: d?.poll_interval || "" }, { name: "model", label: "Model (optional)", value: d?.model }, { name: "tags", label: "Tags (comma separated)", value: d?.tags },
    { name: "vars", label: "Variables (JSON, used in templates and driver overrides)", type: "textarea", rows: 3, value: JSON.stringify(d?.vars || {}, null, 1) },
  ], async v => {
    let vars; try { vars = JSON.parse(v.vars || "{}"); } catch { throw new Error("Variables must be valid JSON"); }
    const body = { ...v, vars, vendor: vendorOf(v.driver) };
    if (d) { await api("/devices/" + d.id, "PUT", body); toast("Saved"); } else { const r = await api("/devices", "POST", body); toast("Device added"); go("device/" + r.id); return; }
    route();
  }, "Save", note);
  document.querySelectorAll(".modal select")[0]?.addEventListener("change", e => upd(e.target.value));
}

views.device = async (el, id) => {
  const [d, drv, creds, groups] = await Promise.all([api("/devices/" + id), api("/drivers"), api("/credentials"), api("/groups")]);
  const tab = S.tab || "overview";
  const act = (label, fn, cls) => h("button", { class: cls, onclick: guard(fn) }, label);
  el.append(h("div", { class: "bar" }, h("a", { href: "#/devices" }, "← Devices")),
    h("div", { class: "bar" }, h("h1", { style: "margin:0" }, dot(d.status), d.name), pill(d.status, d.status), h("span", { class: "mono mute" }, d.host), h("span", { class: "sp" }),
      act("Poll now", async () => { await api(`/devices/${id}/poll`, "POST"); toast("Polled"); route(); }),
      d.caps.includes("snmp_setup") && act("Enable SNMP…", async () => adoptForm({ ids: [id] })),
      d.caps.includes("lldp_setup") && act("Push LLDP…", async () => lldpPushForm([id])),
      d.caps.includes("backup") && act("Backup config", async () => { const r = await api(`/devices/${id}/backup`, "POST"); toast(r.changed ? "New backup stored" : "No change since last backup"); route(); }),
      d.caps.includes("inventory") && act("Import adopted devices", async () => { const r = await api(`/devices/${id}/inventory-import`, "POST"); toast(`Imported ${r.imported} new, converted ${r.updated || 0} existing (of ${r.total})`); }),
      act("Edit", async () => deviceForm(d, drv, creds, groups)), act("Delete", async () => confirmBox(`Delete ${d.name} and its history?`, guard(async () => { await api("/devices/" + id, "DELETE"); go("devices"); })), "dng")),
    d.last_error && h("div", { class: "warnbar" }, "Last poll problem: " + d.last_error),
    h("div", { class: "tabs" }, ["overview", "interfaces", ...(d.caps.includes("guests") ? ["guests"] : []), "configure", "config", "history"].map(t => h("a", { class: tab === t ? "on" : "", onclick: () => { S.tab = t; route(); } }, t[0].toUpperCase() + t.slice(1)))));
  const body = h("div", {}); el.append(body);
  if (tab === "overview") {
    const m = await api(`/devices/${id}/metrics?hours=${S.hours || 24}`);
    const wan = d.caps.includes("wan") ? await api(`/devices/${id}/wan`).catch(e => ({ error: e.message })) : null;
    const tr = [{ name: "Inbound", color: COL.in, data: m.in_bps.map(p => ({ t: p.t, v: p.v })) }, { name: "Outbound", color: COL.out, data: m.out_bps.map(p => ({ t: p.t, v: p.v })) }];
    const lat = [{ name: "Latency", color: COL.lat, data: m.latency_ms.map(p => ({ t: p.t, v: p.v })) }], er = [{ name: "New errors / poll", color: COL.err, data: m.errors.map(p => ({ t: p.t, v: p.v })) }];
    body.append(h("div", { class: "bar" }, h("span", { class: "mute" }, "Range"), h("select", { onchange: e => { S.hours = +e.target.value; route(); } }, [[1, "1 hour"], [6, "6 hours"], [24, "24 hours"], [168, "7 days"], [720, "30 days"]].map(([v, l]) => h("option", { value: v, selected: (S.hours || 24) === v }, l)))),
      wan && h("div", { class: "card", style: "margin-bottom:14px" }, h("h2", {}, "WAN"), wan.error ? h("div", { class: "mute" }, "Could not read WAN status: " + wan.error)
        : wan.wans.length ? h("div", { class: "grid g2" }, wan.wans.map(w => h("div", {}, h("div", { class: "bar", style: "margin:0 0 6px" }, h("b", {}, w.name), pill(w.up ? "up" : "down", w.up ? "up" : "down"), h("span", { class: "mute" }, (w.ports || []).join(", "))),
          h("dl", { class: "kv" }, ...[["IP address", w.ip || "–"], ["Gateway", w.gateway || "–"], ["DNS", (w.dns || []).join(", ") || "–"], ["Link speed", w.speed_mbps ? w.speed_mbps + " Mb" : "–"], ["Uptime", w.uptime_s ? fmt.up(w.uptime_s) : "–"],
            ["ISP", w.isp || "–"], ["Latency", w.latency_ms != null ? w.latency_ms + " ms" : "–"], ["Last speed test", w.down_mbps != null ? `${w.down_mbps} down / ${w.up_mbps} up Mbps` : "–"]].flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])))))
          : h("div", { class: "mute" }, "The gateway reports no WAN connections.")),
      h("div", { class: "grid g2" }, h("div", { class: "card" }, h("h2", {}, "Traffic"), chart(tr, { unit: fmt.bps }), legend(tr)),
        h("div", { class: "card" }, h("h2", {}, "Details"), h("dl", { class: "kv" },
          ...[["Vendor", d.vendor], ["Driver", d.driver], ["Model", d.model || "–"], ["Firmware", d.firmware || "–"], ["Description", d.sysdescr || "–"], ["Uptime", fmt.up(d.uptime_s)], ["Latency", fmt.ms(d.latency_ms)],
            ["Last seen", fmt.ago(d.last_seen)], ["Group", d.group_name || "–"], ["Credentials", d.cred_name || "–"], ["Site", d.site || "–"], ["Tags", d.tags || "–"]].flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]))),
        h("div", { class: "card" }, h("h2", {}, "Latency"), chart(lat, { unit: v => v.toFixed(0) + "ms" })), h("div", { class: "card" }, h("h2", {}, "Errors"), chart(er, { unit: v => Math.round(v) }))));
  } else if (tab === "guests") {
    body.append(guestTable(await api(`/devices/${id}/guests`), false));
  } else if (tab === "interfaces") {
    const ifs = await api(`/devices/${id}/interfaces`);
    body.append(table([{ h: "Port", f: r => r.name }, { h: "Description", f: r => r.alias || "" }, { h: "Neighbor", cls: "wrap", f: r => nbCell(r) }, { h: "Admin", f: r => r.admin === 1 ? "up" : "down" }, { h: "Link", f: r => h("span", {}, dot(r.oper === 1 ? "up" : r.admin === 1 ? "down" : ""), r.oper === 1 ? "up" : "down") },
      { h: "Speed", num: 1, f: r => r.speed_mbps ? r.speed_mbps + " Mb" : "–" }, { h: "In", num: 1, f: r => fmt.bps(r.in_bps) }, { h: "Out", num: 1, f: r => fmt.bps(r.out_bps) },
      { h: "New errors", num: 1, f: r => r.err_delta ? h("span", { class: "err" }, r.err_delta) : 0 }, { h: "Total errors", num: 1, f: r => r.err_total }, { h: "Discards", num: 1, f: r => r.in_discards + r.out_discards }],
      ifs, { empty: d.caps.includes("interfaces") ? "No interface data yet. Check SNMP credentials, then press Poll now." : "This driver has no interface statistics." }));
  } else if (tab === "configure") {
    const f = await api(`/devices/${id}/features`);
    const wiz = { snmp: () => adoptForm({ ids: [id] }), lldp: () => lldpPushForm([id]), push: () => go("config?device=" + id), vlans: () => go("vlans"), wifi: () => go("wifi"),
      backup: async () => { const r = await api(`/devices/${id}/backup`, "POST"); toast(r.changed ? "New backup stored" : "No change since last backup"); route(); } };
    const formFeature = x => {
      const val = h("input", { placeholder: x.params[0].label }), mode = h("select", {}, h("option", { value: "set" }, x.can_remove ? "Add / set" : "Set"), x.can_remove && h("option", { value: "remove" }, "Remove")),
        dry = h("input", { type: "checkbox", checked: true, style: "width:auto" });
      return h("div", { class: "card", style: "margin-bottom:10px" }, h("div", { class: "bar", style: "margin:0 0 6px" }, h("b", {}, x.label), pill(x.support === "none" ? "needs syntax" : x.support === "override" ? "override" : "built-in", x.support === "none" ? "warning" : "info")),
        h("div", { class: "mute" }, x.desc), h("div", { class: "mute", style: "margin:4px 0 8px" }, x.note),
        x.support !== "none" && h("div", { class: "bar", style: "margin:0" }, val, mode, h("label", { style: "display:flex;gap:6px" }, dry, "Dry run"),
          h("button", { class: "pri", onclick: guard(async () => { const r = await api(`/devices/${id}/features/${x.key}`, "POST", { value: val.value, mode: mode.value, dry_run: dry.checked }); adoptResults(r); if (!r.dry_run) route(); }) }, "Run")));
    };
    body.append(h("div", { class: "mute", style: "margin-bottom:10px" }, `What can be configured on this ${f.driver} device. Changes are dry run first, the config is backed up before a real change, and every run is logged.`),
      h("h2", {}, "Guided"), h("div", { class: "grid g2" }, ...f.wizards.map(w => h("div", { class: "card" }, h("b", {}, w.label), h("div", { class: "mute", style: "margin:4px 0 8px" }, w.desc),
        w.supported ? h("button", { onclick: guard(wiz[w.action]) }, "Open") : h("span", { class: "mute" }, "Not supported by this driver")))),
      h("h2", { style: "margin-top:16px" }, "Quick settings"), ...f.forms.map(formFeature));
    const ar = await api(`/devices/${id}/aruba`).catch(() => null);
    if (ar && ar.supported) {
      const opCard = o => {
        const ins = o.params.map(p => p.type === "select" ? h("select", { title: p.label }, p.options.map(x => h("option", { value: x }, x))) : h("input", { placeholder: p.label, title: p.label, "data-p": p.name }));
        o.params.forEach((p, i) => ins[i].dataset.p = p.name);
        const dry = h("input", { type: "checkbox", checked: true, style: "width:auto" });
        return h("div", { class: "card", style: "margin-bottom:10px" }, h("div", { class: "bar", style: "margin:0 0 4px" }, h("b", {}, o.label), o.risky && pill("can affect connectivity", "warning")), h("div", { class: "mute", style: "margin-bottom:8px" }, o.desc),
          h("div", { class: "bar", style: "margin:0" }, ...ins, h("label", { style: "display:flex;gap:6px" }, dry, "Dry run"),
            h("button", { class: "pri", onclick: guard(async () => { const params = {}; ins.forEach(i => params[i.dataset.p] = i.value); const r = await api(`/devices/${id}/aruba/${o.key}`, "POST", { params, dry_run: dry.checked }); adoptResults(r); if (!r.dry_run) route(); }) }, "Run")));
      };
      body.append(h("h2", { style: "margin-top:22px" }, "Aruba switch configuration"),
        h("div", { class: "mute", style: "margin-bottom:10px" }, `${ar.dialect === "cx" ? "AOS-CX" : "ArubaOS-Switch"} command set. Commands are built from validated fields and have not been verified on real hardware - always read the dry run first. Changes to ports, VLANs, routes or addresses can cut your connection to the switch; there is no automatic rollback (restore from the backup taken before each run).`),
        ...ar.groups.map(g => h("details", { open: g.name === "System", style: "margin-bottom:10px" }, h("summary", { style: "cursor:pointer;font-weight:600;margin:6px 0" }, g.name + ` (${g.ops.length})`), ...g.ops.map(opCard))));
    }
  } else if (tab === "config") {
    const bk = await api(`/devices/${id}/backups`);
    const view = h("div", {});
    body.append(h("div", { class: "bar" }, h("span", { class: "mute" }, d.caps.includes("push") ? "" : "This driver cannot push configuration."), h("span", { class: "sp" }),
      d.caps.includes("push") && h("button", { class: "pri", onclick: () => go("config?device=" + id) }, "Push config…")),
      bk.length ? h("div", { class: "grid g2" }, table([{ h: "Taken", f: r => fmt.time(r.ts) }, { h: "Size", num: 1, f: r => r.size + " B" }, { h: "Hash", cls: "mono", f: r => r.sha.slice(0, 10) }], bk,
        { click: async r => guard(async () => { const i = bk.indexOf(r), prev = bk[i + 1]; const b = await api(`/backups/${r.id}` + (prev ? "?against=" + prev.id : "")); view.replaceChildren(h("div", { class: "bar" }, h("b", {}, fmt.time(r.ts)), prev && h("span", { class: "mute" }, "diff against previous backup")), diffPre(b.diff || b.content)); })() }), view)
        : h("div", { class: "empty card" }, d.caps.includes("backup") ? "No backups yet - press Backup config." : "This driver does not support config backup."));
  } else {
    const jobs = await api(`/jobs?device_id=${id}`), ev = await eventsTable({ device_id: id, limit: 100 }, true);
    body.append(h("h2", {}, "Config changes pushed from NetHub"), table([{ h: "Time", f: r => fmt.time(r.ts) }, { h: "User", f: r => r.user }, { h: "Mode", f: r => r.dry_run ? "dry run" : "applied" }, { h: "Result", f: r => pill(r.status, r.status === "ok" ? "up" : "down") }, { h: "Output", cls: "wrap", f: r => (r.output || "").slice(0, 160) }], jobs, { empty: "None." }), h("h2", { style: "margin-top:18px" }, "Events"), ev);
  }
};
const diffPre = text => h("pre", {}, (text || "").split("\n").map(l => h("div", { class: l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : "" }, l || " ")));

views.config = async el => {
  const [tpls, devs, groups, drv] = await Promise.all([api("/templates"), api("/devices?limit=2000"), api("/groups"), api("/drivers")]);
  const pre = new URLSearchParams((location.hash.split("?")[1] || "")).get("device");
  const results = h("div", {});
  const tplForm = t => modal(t ? "Edit template" : "New template", [{ name: "name", label: "Name", value: t?.name }, { name: "driver", label: "Intended driver (informational)", type: "select", value: t?.driver || "", options: [{ value: "", label: "any" }, ...drv.map(x => x.key)] },
    { name: "description", label: "Description", value: t?.description }, { name: "body", label: "Template body - one device command per line; Jinja2: {{ var }}, {% for %}, device.name, group/device variables", type: "textarea", rows: 10, value: t?.body }],
    async v => { await api(t ? "/templates/" + t.id : "/templates", t ? "PUT" : "POST", v); toast("Saved"); route(); });
  const applyForm = t => {
    const pick = h("div", { style: "max-height:170px;overflow:auto;border:1px solid var(--line);border-radius:7px;padding:6px 10px" }, devs.items.map(d => h("label", { style: "display:block" }, h("input", { type: "checkbox", value: d.id, checked: String(d.id) === pre, style: "width:auto;margin-right:7px" }), d.name, h("span", { class: "mute" }, "  " + d.host))));
    const dry = h("input", { type: "checkbox", checked: true, style: "width:auto" }), save = h("input", { type: "checkbox", checked: true, style: "width:auto" });
    modal(`Apply "${t.name}"`, [{ name: "group_id", label: "…and/or every device in group", type: "select", options: [{ value: "", label: "(none)" }, ...groups.map(g => ({ value: g.id, label: `${g.name} (${g.devices})` }))] },
      { name: "tag", label: "…and/or every device with tag", placeholder: "e.g. core" }, { name: "vars", label: "Extra variables (JSON)", type: "textarea", rows: 2, value: "{}" }],
      async v => {
        let vars; try { vars = JSON.parse(v.vars || "{}"); } catch { throw new Error("Variables must be valid JSON"); }
        const device_ids = [...pick.querySelectorAll("input:checked")].map(i => +i.value);
        const r = await api("/push", "POST", { template_id: t.id, device_ids, group_id: v.group_id ? +v.group_id : undefined, tag: v.tag || undefined, vars, dry_run: dry.checked, save: save.checked });
        showResults(r); toast(r.dry_run ? "Dry run complete - nothing was changed" : "Push complete");
      }, "Run", h("div", {}, h("div", { class: "fld" }, h("label", {}, "Devices"), pick), h("div", { class: "fld" }, h("label", {}, dry, "  Dry run (render and validate only - recommended first)")), h("div", { class: "fld" }, h("label", {}, save, "  Save to startup config after a successful push"))));
  };
  const showResults = r => results.replaceChildren(h("h2", {}, r.dry_run ? "Dry-run result" : "Push result"), ...r.jobs.map(j => h("div", { class: "card", style: "margin-bottom:10px" }, h("div", { class: "bar", style: "margin-bottom:6px" }, h("b", {}, j.device), pill(j.status, j.status === "ok" ? "up" : "down")),
    j.rendered && h("pre", {}, j.rendered), h("div", { class: j.status === "ok" ? "mute" : "err", style: "margin-top:6px;white-space:pre-wrap" }, j.output))));
  el.append(h("h1", {}, "Configuration"), h("div", { class: "sub" }, "Templates are rendered per device (device, group and extra variables) and pushed centrally. Every real push takes a backup first."),
    h("div", { class: "bar" }, h("button", { class: "pri", onclick: () => tplForm(null) }, "+ New template")),
    table([{ h: "Template", f: t => t.name }, { h: "Driver", f: t => t.driver || "any" }, { h: "Description", cls: "wrap", f: t => t.description },
      { h: "", f: t => h("span", { style: "display:flex;gap:6px" }, h("button", { class: "pri", onclick: () => applyForm(t) }, "Apply…"), h("button", { onclick: () => tplForm(t) }, "Edit"), h("button", { class: "dng", onclick: () => confirmBox("Delete template " + t.name + "?", guard(async () => { await api("/templates/" + t.id, "DELETE"); route(); })) }, "Delete")) }], tpls, { empty: "No templates yet. Create one, or run: python -m nethub.cli add-sample-templates" }),
    h("div", { style: "margin-top:18px" }, results));
  if (pre && tpls.length) toast("Pick a template and press Apply… (device preselected)");
};

views.discovery = async el => {
  const creds = await api("/credentials"), out = h("div", {});
  const cidr = h("input", { placeholder: "192.168.1.0/24", style: "width:200px" }), cred = h("select", {}, h("option", { value: "" }, "(no SNMP - ping only)"), creds.map(c => h("option", { value: c.id }, c.name)));
  const drvs = await api("/drivers");
  const go_ = h("button", { class: "pri", onclick: guard(async () => {
    go_.disabled = true; out.replaceChildren(h("div", { class: "empty" }, "Scanning…"));
    try {
      const r = await api("/discovery", "POST", { cidr: cidr.value, cred_id: cred.value ? +cred.value : null });
      const rows = r.found.map(x => ({ ...x, sel: h("input", { type: "checkbox", checked: !x.known, disabled: x.known, style: "width:auto" }), dsel: h("select", {}, drvs.map(d => h("option", { value: d.key, selected: d.key === x.driver }, d.vendor + " - " + d.key))) }));
      out.replaceChildren(h("div", { class: "mute", style: "margin-bottom:6px" }, `Scanned ${r.scanned} addresses, ${r.found.length} responded.`),
        table([{ h: "", f: x => x.sel }, { h: "Address", cls: "mono", f: x => x.host }, { h: "Name", f: x => x.name || "–" }, { h: "Description", cls: "wrap", f: x => x.sysdescr || "–" }, { h: "Latency", num: 1, f: x => fmt.ms(x.latency_ms) }, { h: "Driver", f: x => x.known ? "already managed" : x.dsel }], rows),
        rows.length > 0 && h("div", { class: "bar", style: "margin-top:10px" }, h("button", { class: "pri", onclick: () => {
          const hosts = rows.filter(x => x.sel.checked && !x.known).map(x => ({ host: x.host, name: x.name || x.host, driver: x.dsel.value }));
          if (!hosts.length) return toast("Tick at least one new device", true); adoptForm({ hosts }); } }, "Adopt & enable SNMP…"), h("button", { onclick: guard(async () => {
          const devices = rows.filter(x => x.sel.checked).map(x => ({ host: x.host, name: x.name || x.host, driver: x.dsel.value, cred_id: cred.value ? +cred.value : null }));
          const i = await api("/discovery/import", "POST", { devices }); toast(`Imported ${i.imported} device(s)`); go("devices");
        }) }, "Import selected")));
    } finally { go_.disabled = false; }
  }) }, "Scan");
  el.append(h("h1", {}, "Discovery"), h("div", { class: "sub" }, "Find devices on a subnet. With SNMP credentials the platform is detected from sysDescr; Delta and Quanta are matched by name only, so double-check the driver."),
    h("div", { class: "bar" }, cidr, cred, go_), out);
};

views.settings = async el => {
  const tab = S.stab || "credentials";
  el.append(h("h1", {}, "Settings"), h("div", { class: "sub" }, "Credentials are encrypted at rest and never shown again after saving."),
    h("div", { class: "tabs" }, ["credentials", "groups", "polling", "notifications", "users", "tokens", "updates", "drivers"].map(t => h("a", { class: tab === t ? "on" : "", onclick: () => { S.stab = t; route(); } }, t[0].toUpperCase() + t.slice(1)))));
  const body = h("div", {}); el.append(body);
  const del = (path, name) => h("button", { class: "dng", onclick: () => confirmBox(`Delete ${name}?`, guard(async () => { await api(path, "DELETE"); route(); })) }, "Delete");
  if (tab === "credentials") {
    const cs = await api("/credentials");
    const form = c => modal(c ? "Edit credential" : "New credential", [{ name: "name", label: "Name", value: c?.name }, { name: "username", label: "SSH / API username", value: c?.username }, { name: "password", label: "Password", type: "password", placeholder: c?.has_password ? "(unchanged)" : "" },
      { name: "enable", label: "Enable password (Cisco-style)", type: "password", placeholder: c?.has_enable ? "(unchanged)" : "" }, { name: "ssh_key", label: "SSH private key (optional)", type: "textarea", rows: 3, placeholder: c?.has_ssh_key ? "(unchanged)" : "" },
      { name: "snmp_version", label: "SNMP version", type: "select", value: c?.snmp_version || "2c", options: ["2c", "1", "3"] }, { name: "community", label: "SNMP v1/v2c community", type: "password", placeholder: c?.has_community ? "(unchanged)" : "" },
      { name: "snmp_user", label: "SNMPv3 user", value: c?.snmp_user }, { name: "snmp_auth_pass", label: "SNMPv3 auth password (SHA)", type: "password", placeholder: c?.has_snmp_auth_pass ? "(unchanged)" : "" }, { name: "snmp_priv_pass", label: "SNMPv3 privacy password (AES)", type: "password", placeholder: c?.has_snmp_priv_pass ? "(unchanged)" : "" }],
      async v => { await api(c ? "/credentials/" + c.id : "/credentials", c ? "PUT" : "POST", v); toast("Saved"); route(); });
    body.append(h("div", { class: "bar" }, h("button", { class: "pri", onclick: () => form(null) }, "+ New credential")), table([{ h: "Name", f: c => c.name }, { h: "User", f: c => c.username || "–" }, { h: "Password", f: c => c.has_password ? "set" : "–" }, { h: "SNMP", f: c => c.has_community ? "v" + (c.snmp_version || "2c") + " community" : c.snmp_user ? "v3 " + c.snmp_user : "–" },
      { h: "", f: c => h("span", { style: "display:flex;gap:6px" }, h("button", { onclick: () => form(c) }, "Edit"), del("/credentials/" + c.id, c.name)) }], cs, { empty: "No credentials yet." }));
  } else if (tab === "groups") {
    const gs = await api("/groups");
    const form = g => modal(g ? "Edit group" : "New group", [{ name: "name", label: "Name", value: g?.name }, { name: "vars", label: "Group variables (JSON) - available to every template for member devices", type: "textarea", rows: 5, value: g ? JSON.stringify(JSON.parse(g.vars || "{}"), null, 1) : '{\n "ntp_servers": ["10.0.0.1"]\n}' }],
      async v => { try { JSON.parse(v.vars || "{}"); } catch { throw new Error("Variables must be valid JSON"); } await api(g ? "/groups/" + g.id : "/groups", g ? "PUT" : "POST", v); route(); });
    body.append(h("div", { class: "bar" }, h("button", { class: "pri", onclick: () => form(null) }, "+ New group")), table([{ h: "Group", f: g => g.name }, { h: "Devices", num: 1, f: g => g.devices }, { h: "Variables", cls: "mono wrap", f: g => g.vars }, { h: "", f: g => h("span", { style: "display:flex;gap:6px" }, h("button", { onclick: () => form(g) }, "Edit"), del("/groups/" + g.id, g.name)) }], gs, { empty: "No groups." }));
  } else if (tab === "polling") {
    const s = await api("/settings"), L = { poll_interval: "Poll interval (s)", down_after: "Failed polls before 'down'", err_threshold: "New errors per poll that raise an alert", workers: "Poller threads (restart poller to apply)", metric_retention_days: "Keep metrics (days)", event_retention_days: "Keep events (days)", backup_interval_hours: "Scheduled config backup every (hours, 0=off)", snmp_timeout: "SNMP timeout (s)", event_cooldown: "Repeat identical alerts after (s)" };
    const B = { verify_tls: "Verify HTTPS certificates (off = accept self-signed or mismatched certificates)", ssh_verify_hostkeys: "Verify SSH host keys (off = also accept changed keys, e.g. after a reflash)" };
    const checks = Object.keys(B).map(k => h("div", { class: "fld" }, h("label", {}, h("input", { type: "checkbox", checked: !!s[k], "data-k": k, style: "width:auto;margin-right:8px" }), B[k])));
    const inputs = Object.keys(L).map(k => h("div", { class: "fld" }, h("label", {}, L[k]), h("input", { type: "number", min: 0, value: s[k], "data-k": k })));
    body.append(h("div", { class: "card", style: "max-width:560px" }, checks, inputs, h("button", { class: "pri", onclick: guard(async () => { const v = {}; checks.forEach(f => { const i = f.querySelector("input"); v[i.dataset.k] = i.checked; }); inputs.forEach(f => { const i = f.querySelector("input"); v[i.dataset.k] = +i.value; }); await api("/settings", "PUT", v); toast("Saved"); }) }, "Save")));
  } else if (tab === "notifications") {
    const s = await api("/settings"), f = {};
    const txt = (k, label, ph, type = "text", hint) => { const i = f[k] = h("input", { type, value: type === "password" ? "" : s[k] || "", placeholder: ph, autocomplete: "off" }); return h("div", { class: "fld" }, h("label", {}, label), i, hint && h("div", { class: "hint" }, hint)); };
    const chk = (k, label) => { const i = f[k] = h("input", { type: "checkbox", checked: !!s[k], style: "width:auto;margin-right:8px" }); return h("div", { class: "fld" }, h("label", {}, i, label)); };
    const sev = f.matrix_min_severity = h("select", {}, [["critical", "Critical only (device down)"], ["warning", "Warning and critical (errors, link down, WAN down...)"], ["info", "Everything"]].map(([v, l]) => h("option", { value: v, selected: s.matrix_min_severity === v }, l)));
    const collect = () => ({ matrix_enabled: f.matrix_enabled.checked, matrix_homeserver: f.matrix_homeserver.value, matrix_room: f.matrix_room.value, matrix_min_severity: sev.value,
      matrix_recoveries: f.matrix_recoveries.checked, matrix_verify_tls: f.matrix_verify_tls.checked, matrix_token: f.matrix_token.value || undefined });
    const last = s.matrix_last;
    body.append(h("div", { class: "card", style: "max-width:620px" }, h("h2", {}, "Matrix"),
      h("div", { class: "sub" }, "Send NetHub events (device down, link down, interface errors, WAN down, ...) to a Matrix room. Create a bot account, invite it to the room, and paste its access token. Rooms with end-to-end encryption are not supported: use an unencrypted room."),
      chk("matrix_enabled", "Send events to Matrix"),
      txt("matrix_homeserver", "Homeserver URL", "https://matrix.example.org"), txt("matrix_room", "Room (ID or alias)", "!abc123:example.org  or  #alerts:example.org"),
      txt("matrix_token", "Access token", s.matrix_token_set ? "saved - leave empty to keep it" : "paste the bot's access token", "password", "Stored encrypted and never shown again."),
      h("div", { class: "fld" }, h("label", {}, "Send"), sev),
      chk("matrix_recoveries", "Also send recoveries (device reachable again, link up) when the level above would hide them"),
      chk("matrix_verify_tls", "Verify the homeserver's HTTPS certificate"),
      last && h("div", { class: last.ok ? "mute" : "warnbar", style: "margin-bottom:10px" }, (last.ok ? "Last delivery OK, " : "Last delivery FAILED, ") + fmt.ago(last.ts) + (last.error ? ": " + last.error : "")),
      h("div", { class: "bar", style: "margin:0" }, h("button", { class: "pri", onclick: guard(async () => { await api("/settings", "PUT", collect()); toast("Saved"); route(); }) }, "Save"),
        h("button", { onclick: guard(async () => { await api("/settings", "PUT", collect()); try { await api("/notify/matrix/test", "POST"); toast("Test message sent - check the room"); route(); } catch (e) { route(); throw e; } }) }, "Save and send test message"),
        s.matrix_token_set && h("button", { onclick: guard(async () => { await api("/settings", "PUT", { matrix_token: "", clear_matrix_token: true, matrix_enabled: false }); toast("Token removed, alerts off"); route(); }) }, "Remove token"))));

    const dsev = h("select", {}, [["critical", "Critical only (device down)"], ["warning", "Warning and critical (errors, link down, WAN down...)"], ["info", "Everything"]].map(([v, l]) => h("option", { value: v, selected: s.discord_min_severity === v }, l)));
    const dh = h("input", { type: "password", placeholder: s.discord_webhook_set ? "saved - leave empty to keep it" : "https://discord.com/api/webhooks/…", autocomplete: "off" });
    const de = h("input", { type: "checkbox", checked: !!s.discord_enabled, style: "width:auto;margin-right:8px" }), dr = h("input", { type: "checkbox", checked: !!s.discord_recoveries, style: "width:auto;margin-right:8px" });
    const dcollect = () => ({ discord_enabled: de.checked, discord_min_severity: dsev.value, discord_recoveries: dr.checked, discord_webhook: dh.value || undefined });
    const dlast = s.discord_last;
    body.append(h("div", { class: "card", style: "max-width:620px;margin-top:16px" }, h("h2", {}, "Discord"),
      h("div", { class: "sub" }, "Send events to a Discord channel. In Discord: channel settings -> Integrations -> Webhooks -> New Webhook -> Copy Webhook URL."),
      h("div", { class: "fld" }, h("label", {}, de, "Send events to Discord")),
      h("div", { class: "fld" }, h("label", {}, "Webhook URL"), dh, h("div", { class: "hint" }, "The URL contains a secret token: it is stored encrypted and never shown again. Anyone with it can post to the channel.")),
      h("div", { class: "fld" }, h("label", {}, "Send"), dsev),
      h("div", { class: "fld" }, h("label", {}, dr, "Also send recoveries (device reachable again, link up) when the level above would hide them")),
      dlast && h("div", { class: dlast.ok ? "mute" : "warnbar", style: "margin-bottom:10px" }, (dlast.ok ? "Last delivery OK, " : "Last delivery FAILED, ") + fmt.ago(dlast.ts) + (dlast.error ? ": " + dlast.error : "")),
      h("div", { class: "bar", style: "margin:0" }, h("button", { class: "pri", onclick: guard(async () => { await api("/settings", "PUT", dcollect()); toast("Saved"); route(); }) }, "Save"),
        h("button", { onclick: guard(async () => { await api("/settings", "PUT", dcollect()); try { await api("/notify/discord/test", "POST"); toast("Test message sent - check the channel"); route(); } catch (e) { route(); throw e; } }) }, "Save and send test message"),
        s.discord_webhook_set && h("button", { onclick: guard(async () => { await api("/settings", "PUT", { discord_webhook: "", clear_discord_webhook: true, discord_enabled: false }); toast("Webhook removed, alerts off"); route(); }) }, "Remove webhook"))));
  } else if (tab === "users") {
    const us = await api("/users");
    body.append(h("div", { class: "bar" }, h("button", { class: "pri", onclick: () => modal("New user", [{ name: "username", label: "Username" }, { name: "password", label: "Password (min 10 chars)", type: "password" }, { name: "role", label: "Role", type: "select", options: [{ value: "viewer", label: "Viewer (read-only)" }, { value: "admin", label: "Admin" }] }], async v => { await api("/users", "POST", v); route(); }) }, "+ New user")),
      table([{ h: "User", f: u => u.username }, { h: "Role", f: u => u.role }, { h: "", f: u => del("/users/" + u.id, u.username) }], us));
  } else if (tab === "tokens") {
    const ts = await api("/tokens");
    body.append(h("div", { class: "sub" }, "API tokens let scripts call the REST API (Authorization: Bearer …) and let Prometheus scrape /metrics."), h("div", { class: "bar" }, h("button", { class: "pri", onclick: () => modal("New API token", [{ name: "name", label: "Name" }, { name: "role", label: "Role", type: "select", options: [{ value: "viewer", label: "Viewer (read-only)" }, { value: "admin", label: "Admin" }] }], async v => { const r = await api("/tokens", "POST", v); modal("Copy your token now", [{ name: "t", label: "Shown only once", value: r.token }], async () => { route(); }, "Done"); return true; }) }, "+ New token")),
      table([{ h: "Name", f: t => t.name }, { h: "Role", f: t => t.role }, { h: "Created", f: t => fmt.time(t.created) }, { h: "", f: t => del("/tokens/" + t.id, t.name) }], ts));
  } else if (tab === "updates") {
    const u = await api("/update");
    const when = t => t ? new Date(t * 1000).toLocaleString() : "never";
    const row = (k, v) => h("tr", {}, h("td", {}, k), h("td", {}, v));
    const act = a => guard(async () => { await api("/update/" + a, "POST"); toast(a === "apply" ? "Update queued - the service restarts when it is done" : "Check queued"); setTimeout(route, 4000); });
    body.append(h("div", { class: "card" }, h("table", {}, h("tbody", {},
      row("Running", u.current), row("Latest release", u.latest || "unknown"), row("Last checked", when(u.checked)),
      row("Mode", u.mode + " (change with: sudo nethubctl update mode off|notify|auto)"),
      row("Release signing key", u.signing_key ? "pinned - updates are signature-verified" : "NOT pinned - updates are never applied"),
      row("Last result", u.message || "-")))),
      h("div", { class: "bar" }, h("button", { onclick: act("check"), disabled: u.pending }, "Check now"),
        h("button", { class: "pri", onclick: () => confirmBox(`Install NetHub ${u.latest}? The panel restarts briefly and rolls back automatically if the install fails.`, act("apply")), disabled: u.pending || !u.available || !u.signing_key }, u.available ? "Install " + u.latest : "Up to date")));
  } else {
    const ds = await api("/drivers");
    body.append(h("div", { class: "sub" }, "Add support for another platform by dropping a Python file into the plugin directory (see the README) - no rebuild needed."),
      table([{ h: "Key", cls: "mono", f: d => d.key }, { h: "Vendor", f: d => d.vendor }, { h: "Platform", f: d => d.label }, { h: "Capabilities", f: d => d.capabilities.join(", ") || "reachability" }, { h: "Notes", cls: "wrap", f: d => d.notes }], ds));
  }
};

views.vlans = async el => {
  const r = await api("/vlans"), f = S.vf || (S.vf = { q: "" }), box = h("div", {});
  const open = new Set(S.vopen || []);
  const draw = () => {
    const q = f.q.toLowerCase(), list = r.vlans.filter(v => !q || String(v.vlan_id) === q || v.names.some(n => n.toLowerCase().includes(q)) || v.devices.some(d => d.device.toLowerCase().includes(q)));
    box.replaceChildren(list.length ? h("div", { class: "tw" }, h("table", {}, h("thead", {}, h("tr", {}, ["VLAN", "Name", "Devices", ""].map(t => h("th", {}, t)))),
      h("tbody", {}, list.flatMap(v => {
        const isOpen = open.has(v.vlan_id);
        const row = h("tr", { class: "click", onclick: () => { isOpen ? open.delete(v.vlan_id) : open.add(v.vlan_id); S.vopen = [...open]; draw(); } },
          h("td", { class: "num", style: "text-align:left" }, (isOpen ? "▾ " : "▸ ") + v.vlan_id), h("td", {}, v.names.join(" / ") || "–"), h("td", {}, `${v.devices.length} device${v.devices.length == 1 ? "" : "s"}`),
          h("td", {}, v.mismatch ? pill("name differs between devices", "warning") : ""));
        if (!isOpen) return [row];
        return [row, h("tr", {}, h("td", { colspan: 4, style: "background:var(--panel2);padding:6px 10px 12px 30px" }, h("table", {}, h("thead", {}, h("tr", {}, ["Device", "Name here", "Untagged (access) ports", "Tagged (trunk) ports"].map(t => h("th", {}, t)))),
          h("tbody", {}, v.devices.map(d => h("tr", {}, h("td", {}, h("a", { href: "#/device/" + d.device_id, onclick: e => e.stopPropagation() }, d.device)), h("td", { class: v.mismatch ? "err" : "" }, d.name || "–"),
            h("td", { class: "mono wrap" }, d.untagged.join(", ") || "–"), h("td", { class: "mono wrap" }, d.tagged.join(", ") || "–")))))))];
      })))) : h("div", { class: "empty card" }, r.vlans.length ? "No VLAN matches." : "No VLAN data yet. Press Refresh. VLANs are read over SNMP (Q-BRIDGE-MIB), so devices need a credential with SNMP set."));
  };
  const inp = h("input", { type: "search", placeholder: "Search VLAN id, name or device…", value: f.q, oninput: e => { f.q = e.target.value; draw(); } });
  el.append(h("h1", {}, "VLANs"), h("div", { class: "sub" }, `${r.vlans.length} VLAN${r.vlans.length == 1 ? "" : "s"} across ${r.sources.ok} device${r.sources.ok == 1 ? "" : "s"}. Read from the switches over SNMP every 15 minutes.`),
    r.sources.failed.length > 0 && h("div", { class: "warnbar" }, "Could not read VLANs from: " + r.sources.failed.slice(0, 6).map(x => `${x.device} (${x.error})`).join("; ") + (r.sources.failed.length > 6 ? ` and ${r.sources.failed.length - 6} more` : "")),
    h("div", { class: "bar" }, inp, h("span", { class: "sp" }),
      h("button", { onclick: guard(async () => { const x = await api("/collect", "POST", { kinds: ["vlans"] }); toast(`Refreshed ${x.devices} device(s)`); route(); }) }, "Refresh from devices"),
      r.vlans.some(v => v.mismatch) && h("button", { class: "pri", onclick: guard(async () => { const p = await api("/vlans/sync-plan"); p.plan.length ? vlanSyncForm(p.plan) : toast("Names already match everywhere (VLAN 1 is never renamed)"); }) }, "Sync VLAN names…"),
      h("button", { onclick: () => go("config") }, "Create / change a VLAN…")), box);
  draw();
};

views.connections = () => go("clients");
views.clients = el => connView(el, { key: "cl", infra: "hide", title: "Clients", sub: "Connected end devices: PCs, phones, printers, cameras, IoT. Network equipment (switches, APs, routers NetHub manages, and anything you mark as network gear) is hidden. Collected every 5 minutes.", file: "nethub-clients.csv" });
async function connView(el, o) {
  const f = S[o.key] || (S[o.key] = { q: "", kind: "", device_id: "", vlan: "", edge_only: "" }), canEdit = S.user.role === "admin";
  if (f.infra === undefined) f.infra = o.infra;
  const devs = await api("/devices?limit=2000"), box = h("div", {}), info = h("div", { class: "mute", style: "margin-bottom:6px" });
  let last = null;
  const load = guard(async () => {
    const r = last = await api("/clients?" + new URLSearchParams(Object.fromEntries(Object.entries(f).filter(([, v]) => v))));
    info.textContent = `${r.total} client${r.total == 1 ? "" : "s"} (${r.kinds.wired} wired, ${r.kinds.wireless} wireless, ${r.kinds.arp} known only from ARP)` + (r.hidden_infra ? `, ${r.hidden_infra} network device${r.hidden_infra == 1 ? "" : "s"} hidden` : "") + (r.total > r.items.length ? ` - showing first ${r.items.length}` : "") + (r.last_collected ? ` · updated ${fmt.ago(r.last_collected)}` : "");
    const warn = r.failed.length ? h("div", { class: "warnbar" }, "Could not read clients from: " + r.failed.slice(0, 5).map(x => `${x.device} (${x.error})`).join("; ")) : null;
    box.replaceChildren(warn, table([
      { h: "Client", f: c => c.hostname || "–" }, { h: "MAC", cls: "mono", f: c => c.mac }, { h: "IP", cls: "mono", f: c => c.ip || "–" },
      { h: "Connected to", f: c => h("span", {}, c.device, " · ", c.port || "–", c.ssid ? ` (${c.ssid})` : "", c.uplink ? h("span", { class: "pill", style: "margin-left:6px", title: `${c.macs_on_port} MACs on this port: likely an uplink to an unmanaged switch or trunk` }, "uplink") : "") },
      { h: "VLAN", num: 1, f: c => c.vlan ?? "–" }, { h: "Type", f: c => pill(c.kind, c.kind === "wireless" ? "info" : "") }, { h: "Signal", num: 1, f: c => c.signal != null ? c.signal + " dBm" : "–" },
      { h: "Also seen on", cls: "wrap", f: c => c.seen_on.join(", ") || "" }, { h: "First seen", f: c => fmt.ago(c.first_seen) }, { h: "Last seen", f: c => fmt.ago(c.last_seen) },
      { h: "", f: c => canEdit && h("button", { title: c.infra ? "This is a normal client, not network gear" : "This is network gear: hide it from Clients", onclick: guard(async e => { e.stopPropagation(); await api("/clients/flag", "POST", { mac: c.mac, infra: !c.infra }); toast(c.infra ? "Marked as a normal client" : "Marked as network equipment"); load(); }) }, c.infra ? "Not gear" : "Network gear") }],
      r.items, { click: c => go("device/" + c.device_id), empty: "No clients yet. Press Refresh. Switches need SNMP credentials (MAC table), routers/firewalls provide IP addresses via ARP; UniFi controllers list wireless clients." }));
  });
  const sel = (k, opts) => h("select", { onchange: e => { f[k] = e.target.value; load(); } }, opts.map(([v, l]) => h("option", { value: v, selected: String(f[k]) === String(v) }, l)));
  const csv = () => {
    if (!last) return;
    const rows = [["hostname", "mac", "ip", "device", "port", "ssid", "vlan", "type", "first_seen", "last_seen"], ...last.items.map(c => [c.hostname, c.mac, c.ip, c.device, c.port, c.ssid, c.vlan, c.kind, new Date(c.first_seen * 1000).toISOString(), new Date(c.last_seen * 1000).toISOString()])];
    const text = rows.map(r => r.map(v => { v = v == null ? "" : String(v); if (/^[=+\-@]/.test(v)) v = "'" + v; return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }).join(",")).join("\n");
    const a = h("a", { href: URL.createObjectURL(new Blob([text], { type: "text/csv" })), download: o.file }); document.body.append(a); a.click(); a.remove();
  };
  S.refresh = load;
  el.append(h("h1", {}, o.title), h("div", { class: "sub" }, o.sub),
    h("div", { class: "bar" }, h("input", { type: "search", placeholder: "Search MAC, IP, hostname, port, SSID…", value: f.q, oninput: e => { f.q = e.target.value; clearTimeout(S.dt); S.dt = setTimeout(load, 250); } }),
      sel("kind", [["", "Any type"], ["wired", "Wired"], ["wireless", "Wireless"], ["arp", "ARP only"]]), sel("device_id", [["", "Any device"], ...devs.items.map(d => [d.id, d.name])]),
      h("input", { type: "number", placeholder: "VLAN", style: "width:90px", value: f.vlan, oninput: e => { f.vlan = e.target.value; clearTimeout(S.dt); S.dt = setTimeout(load, 300); } }),
      h("label", { class: "mute" }, h("input", { type: "checkbox", checked: f.infra !== "hide", style: "margin-right:5px", onchange: e => { f.infra = e.target.checked ? "" : "hide"; load(); } }), "include network gear"),
      h("label", { class: "mute" }, h("input", { type: "checkbox", checked: !!f.edge_only, style: "margin-right:5px", onchange: e => { f.edge_only = e.target.checked ? "1" : ""; load(); } }), "hide uplink-only"),
      h("span", { class: "sp" }), h("button", { onclick: csv }, "Export CSV"),
      h("button", { onclick: guard(async () => { const x = await api("/collect", "POST", { kinds: ["clients"] }); toast(`Refreshed ${x.devices} device(s)`); load(); }) }, "Refresh from devices")), info, box);
  await load();
};

/* ---------- WiFi ---------- */
function ssidForm(devices, cur) {
  const checks = devices.map(d => h("input", { type: "checkbox", value: d.id, checked: cur ? cur.device_id === d.id : false, style: "width:auto;margin-right:6px" }));
  const list = h("div", { class: "fld" }, h("label", {}, "Apply to (UniFi controllers and OpenWrt access points)"),
    h("div", { style: "max-height:150px;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:8px" }, devices.map((d, i) => h("label", { style: "display:block;font-weight:400" }, checks[i], d.name, h("span", { class: "mute" }, " · " + d.driver)))),
    h("div", { class: "hint" }, "Pick several to put the same SSID and passphrase on all of them. An SSID that already exists there is updated, otherwise it is created."));
  const tri = [["", "(keep as is)"], ["1", "yes"], ["0", "no"]], keep = cur ? "(keep current)" : "";
  modal(cur ? `Edit SSID ${cur.name}` : "New SSID", [
    { name: "name", label: "SSID (network name)", value: cur ? cur.name : "", hint: "1-32 characters. Quotes, backslash, $ and backticks are not allowed." },
    { name: "passphrase", label: "Passphrase (8-63 characters)", type: "password", hint: cur ? "Leave empty to keep the current passphrase." : "Not needed for an open network." },
    { name: "security", label: "Security", type: "select", value: "", options: [{ value: "", label: cur ? "(keep current: " + cur.security + ")" : "(choose)" }, { value: "wpa2", label: "WPA2-PSK" }, { value: "wpa3", label: "WPA3-SAE" }, { value: "wpa2/wpa3", label: "WPA2/WPA3 mixed" }, { value: "open", label: "Open (no password)" }] },
    { name: "vlan", label: "VLAN id (UniFi)", value: cur && cur.vlan ? cur.vlan : "", placeholder: "leave empty for the default network", hint: "Must already exist as a network on the controller." },
    { name: "network", label: "Network / interface (OpenWrt)", value: cur && cur.network ? cur.network : "", placeholder: "lan" },
    { name: "hidden", label: "Hidden SSID", type: "select", value: "", options: tri.map(([value, label]) => ({ value, label })) },
    { name: "enabled", label: "Enabled", type: "select", value: "", options: [["", "(keep as is)"], ["1", "enabled"], ["0", "disabled"]].map(([value, label]) => ({ value, label })) },
    { name: "bands", label: "Bands (new SSIDs only)", type: "select", value: "both", options: [{ value: "both", label: "2.4 and 5 GHz" }, { value: "2g", label: "2.4 GHz only" }, { value: "5g", label: "5 GHz only" }] },
    { name: "dry_run", label: "Dry run first - show what would change and change nothing", type: "checkbox", value: true },
  ], async v => {
    const ids = checks.filter(c => c.checked).map(c => +c.value);
    if (!ids.length) throw new Error("pick at least one device");
    const body = { device_ids: ids, name: v.name, match: cur ? cur.name : undefined, passphrase: v.passphrase || undefined, security: v.security || undefined, vlan: v.vlan || undefined,
      network: v.network || undefined, hidden: v.hidden === "" ? undefined : v.hidden === "1", enabled: v.enabled === "" ? undefined : v.enabled === "1", bands: v.bands, dry_run: v.dry_run };
    const r = await api("/wifi/ssid", "POST", body);
    adoptResults(r); if (!r.dry_run) route();
  }, "Run", list);
}
function radioForm(rd) {
  modal(`Radio ${rd.label} on ${rd.device}`, [
    { name: "channel", label: "Channel (number or auto)", value: rd.channel, hint: rd.actual_channel ? "Currently on channel " + rd.actual_channel : "" },
    { name: "width", label: "Channel width (MHz)", type: "select", value: rd.width, options: ["", "20", "40", "80", "160"].map(x => ({ value: x, label: x || "(keep)" })) },
    { name: "txpower", label: "Transmit power (dBm, or auto)", value: rd.txpower },
    { name: "dry_run", label: "Dry run first - show what would change and change nothing", type: "checkbox", value: true },
  ], async v => {
    const r = await api("/wifi/radio", "POST", { device_id: rd.device_id, radio_id: rd.id, channel: v.channel !== rd.channel ? v.channel : undefined, width: v.width && v.width !== rd.width ? v.width : undefined,
      txpower: v.txpower !== rd.txpower ? v.txpower : undefined, dry_run: v.dry_run });
    adoptResults(r); if (!r.dry_run) route();
  }, "Run", h("div", { class: "mute", style: "font-size:12.5px" }, "Only fields you change are sent. Clients on this radio reconnect briefly."));
}
views.wifi = async el => {
  const r = await api("/wifi"), canEdit = S.user.role === "admin";
  const sec = x => pill(x === "open" ? "open" : x, x === "open" ? "warning" : x === "other" ? "" : "info");
  el.append(h("h1", {}, "WiFi"), h("div", { class: "sub" }, `${r.ssids.length} SSID${r.ssids.length == 1 ? "" : "s"} and ${r.radios.length} radio${r.radios.length == 1 ? "" : "s"} across ${r.devices.length} device${r.devices.length == 1 ? "" : "s"} (UniFi controllers and OpenWrt access points). Read live from the devices.`),
    r.errors.length > 0 && h("div", { class: "warnbar" }, "Could not read: " + r.errors.map(x => `${x.device} (${x.error})`).join("; ")),
    h("div", { class: "bar" }, h("span", { class: "sp" }), h("button", { onclick: () => route() }, "Refresh"), canEdit && h("button", { class: "pri", onclick: () => ssidForm(r.devices) }, "New / sync SSID…")),
    h("h2", {}, "SSIDs"), table([
      { h: "SSID", f: x => h("b", {}, x.name || "–") }, { h: "Where", f: x => x.device }, { h: "Security", f: x => sec(x.security) },
      { h: "VLAN / network", f: x => x.vlan ? "VLAN " + x.vlan : x.network || "–" }, { h: "Bands", f: x => (x.bands || []).join(", ") || "–" },
      { h: "Status", f: x => h("span", {}, pill(x.enabled ? "enabled" : "disabled", x.enabled ? "up" : "down"), x.hidden ? pill("hidden", "") : "") },
      { h: "", f: x => canEdit && x.editable ? h("button", { onclick: () => ssidForm(r.devices, x) }, "Edit…") : "" }], r.ssids, { empty: "No SSIDs found. Add a UniFi controller (with a local admin) or an OpenWrt device with an SSH login." }),
    h("h2", { style: "margin-top:22px" }, "Radios"), table([
      { h: "Radio", f: x => x.label }, { h: "Device", f: x => x.device }, { h: "Band", f: x => x.band }, { h: "Channel", f: x => x.channel + (x.actual_channel && String(x.actual_channel) !== x.channel ? ` (on ${x.actual_channel})` : "") },
      { h: "Width", f: x => x.width ? x.width + " MHz" : "–" }, { h: "Tx power", f: x => x.txpower === "auto" ? "auto" : x.txpower + " dBm" },
      { h: "", f: x => canEdit && h("button", { onclick: () => radioForm(x) }, "Edit…") }], r.radios, { empty: "No radios found." }));
};

views.interfaces = async el => {
  const r = await api("/interfaces"), f = S.if_ || (S.if_ = { q: "", show: "all" }), open = new Set(S.ifopen || []), box = h("div", {});
  const allOpen = () => S.ifall === true;
  const draw = () => {
    const q = f.q.toLowerCase();
    const keep = i => (f.show === "all" || (f.show === "down" && i.oper !== 1 && i.admin === 1) || (f.show === "up" && i.oper === 1) || (f.show === "errors" && i.err_delta > 0) || (f.show === "disabled" && i.admin !== 1))
      && (!q || [i.name, i.alias].some(x => (x || "").toLowerCase().includes(q)));
    const secs = r.devices.map(d => ({ d, rows: d.interfaces.filter(keep) })).filter(x => (!q && f.show === "all") ? true : x.rows.length || (q && x.d.name.toLowerCase().includes(q)));
    box.replaceChildren(...(secs.length ? secs.map(({ d, rows }) => {
      const isOpen = allOpen() || open.has(d.id) || ((q || f.show !== "all") && rows.length > 0);
      const head = h("div", { class: "bar click", style: "margin:0;padding:10px 12px;cursor:pointer;gap:12px", onclick: () => { isOpen && !allOpen() && !(q || f.show !== "all") ? open.delete(d.id) : open.add(d.id); S.ifall = false; S.ifopen = [...open]; draw(); } },
        h("span", { class: "mono" }, isOpen ? "▾" : "▸"), dot(d.status), h("a", { href: "#/device/" + d.id, onclick: e => e.stopPropagation() }, h("b", {}, d.name)), h("span", { class: "mono mute" }, d.host), h("span", { class: "mute" }, d.vendor || ""),
        h("span", { class: "sp" }),
        d.interfaces.length ? h("span", { class: "mute" }, `${d.interfaces.length} port${d.interfaces.length == 1 ? "" : "s"} · ${d.up} up`, d.down ? h("span", { class: "err" }, ` · ${d.down} down`) : "", d.errors ? h("span", { class: "err" }, ` · ${d.errors} new errors`) : "")
          : pill(d.supported ? "no data yet" : "not available", d.supported ? "warning" : ""));
      const body = !isOpen ? null : rows.length ? table([{ h: "Port", f: i => i.name }, { h: "Description", f: i => i.alias || "" }, { h: "Neighbor", cls: "wrap", f: i => nbCell(i) }, { h: "Admin", f: i => i.admin === 1 ? "up" : "down" },
        { h: "Link", f: i => h("span", {}, dot(i.oper === 1 ? "up" : i.admin === 1 ? "down" : ""), i.oper === 1 ? "up" : "down") }, { h: "Speed", num: 1, f: i => i.speed_mbps ? i.speed_mbps + " Mb" : "–" },
        { h: "In", num: 1, f: i => fmt.bps(i.in_bps) }, { h: "Out", num: 1, f: i => fmt.bps(i.out_bps) }, { h: "New errors", num: 1, f: i => i.err_delta ? h("span", { class: "err" }, i.err_delta) : 0 },
        { h: "Total errors", num: 1, f: i => i.err_total }, { h: "Discards", num: 1, f: i => i.in_discards + i.out_discards }], rows)
        : h("div", { class: "empty" }, d.interfaces.length ? "No port matches the filter." : d.supported ? (d.last_error ? "No interface data yet: " + d.last_error : "No interface data yet. Check the SNMP credential, then poll the device.") : "This device type has no interface statistics (it is monitored for reachability only).");
      return h("div", { class: "card", style: "margin-bottom:10px;padding:0" }, head, body && h("div", { style: "padding:0 12px 12px" }, body));
    }) : [h("div", { class: "empty card" }, "Nothing matches.")]));
  };
  const total = r.devices.reduce((a, d) => a + d.interfaces.length, 0), up = r.devices.reduce((a, d) => a + d.up, 0), down = r.devices.reduce((a, d) => a + d.down, 0);
  const csv = () => {
    const rows = [["device", "host", "port", "description", "admin", "link", "speed_mbps", "in_bps", "out_bps", "new_errors", "total_errors", "discards"], ...r.devices.flatMap(d => d.interfaces.map(i => [d.name, d.host, i.name, i.alias, i.admin === 1 ? "up" : "down", i.oper === 1 ? "up" : "down", i.speed_mbps, Math.round(i.in_bps || 0), Math.round(i.out_bps || 0), i.err_delta, i.err_total, i.in_discards + i.out_discards]))];
    const text = rows.map(x => x.map(v => { v = v == null ? "" : String(v); if (/^[=+\-@]/.test(v)) v = "'" + v; return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }).join(",")).join("\n");
    const a = h("a", { href: URL.createObjectURL(new Blob([text], { type: "text/csv" })), download: "nethub-interfaces.csv" }); document.body.append(a); a.click(); a.remove();
  };
  el.append(h("h1", {}, "Interfaces"), h("div", { class: "sub" }, `${total} interface${total == 1 ? "" : "s"} on ${r.devices.length} device${r.devices.length == 1 ? "" : "s"}: ${up} up, ${down} down (enabled but no link). Updated every poll.`),
    h("div", { class: "bar" }, h("input", { type: "search", placeholder: "Search port or description…", value: f.q, oninput: e => { f.q = e.target.value; draw(); } }),
      h("select", { onchange: e => { f.show = e.target.value; draw(); } }, [["all", "All ports"], ["up", "Link up"], ["down", "Down (enabled, no link)"], ["errors", "With new errors"], ["disabled", "Admin disabled"]].map(([v, l]) => h("option", { value: v, selected: f.show === v }, l))),
      h("span", { class: "sp" }), h("button", { onclick: () => { S.ifall = !S.ifall; if (!S.ifall) { open.clear(); S.ifopen = []; } draw(); } }, "Expand / collapse all"), h("button", { onclick: csv }, "Export CSV"), S.user.role === "admin" && h("button", { onclick: () => lldpPushForm() }, "Push LLDP config…")), box);
  draw();
};

const gib = b => b ? (b / 1073741824).toFixed(b >= 10737418240 ? 0 : 1) + " GB" : "–";
function guestTable(rows, withHost) {
  const st = s => pill(s, s === "running" ? "up" : s === "template" ? "info" : "down");
  return table([withHost && { h: "Host", f: g => g.device }, { h: "ID", num: 1, f: g => g.vmid }, { h: "Name", f: g => h("b", {}, g.name) }, { h: "Type", f: g => g.type === "qemu" ? "VM" : "CT" },
    { h: "Status", f: g => st(g.status) }, { h: "Node", f: g => g.node }, { h: "CPU", num: 1, f: g => g.status === "running" ? `${g.cpu_pct}% of ${g.cpus}` : g.cpus || "–" },
    { h: "Memory", num: 1, f: g => g.status === "running" ? `${gib(g.mem)} / ${gib(g.maxmem)}` : gib(g.maxmem) }, { h: "Disk", num: 1, f: g => gib(g.disk) }, { h: "Uptime", f: g => g.status === "running" ? fmt.up(g.uptime_s) : "–" },
    { h: "Network", cls: "wrap", f: g => h("span", {}, ...g.nics.flatMap((n, k) => [k ? h("br") : null, h("span", { class: "mono", title: n.mac }, `${n.nic}: ${n.bridge || "?"}${n.vlan ? " vlan " + n.vlan : ""}${n.ip ? " · " + n.ip : ""}`)])) },
    { h: "Tags", f: g => g.tags || "" }].filter(Boolean), rows, { empty: "No guests collected yet (they refresh every 5 minutes; check the host's API token)." });
}
views.guests = async el => {
  const r = await api("/guests"), f = S.gf || (S.gf = { q: "", st: "all" }), box = h("div", {});
  const draw = () => { const q = f.q.toLowerCase(); box.replaceChildren(guestTable(r.guests.filter(g => (f.st === "all" || g.status === f.st) && (!q || [g.name, g.device, g.tags, String(g.vmid), ...g.nics.flatMap(n => [n.ip, n.mac])].some(x => (x || "").toLowerCase().includes(q)))), true)); };
  const bad = r.hosts.filter(x => x.error);
  el.append(h("h1", {}, "Guests"), h("div", { class: "sub" }, `${r.guests.length} VMs and containers on ${r.hosts.length} Proxmox host${r.hosts.length == 1 ? "" : "s"} · ${r.running} running`),
    bad.length > 0 && h("div", { class: "warnbar" }, bad.map(x => `${x.name}: ${x.error}`).join(" · ")),
    h("div", { class: "bar" }, h("input", { type: "search", placeholder: "Search name, ID, IP, MAC, tag…", value: f.q, oninput: e => { f.q = e.target.value; draw(); } }),
      h("select", { onchange: e => { f.st = e.target.value; draw(); } }, ["all", "running", "stopped", "template"].map(o => h("option", { value: o, selected: f.st === o }, o)))), box);
  draw();
};

views.analysis = async el => {
  const canEdit = S.user.role === "admin", sevCls = x => x === "critical" ? "down" : x === "warning" ? "warning" : "info";
  el.append(h("h1", {}, "Analysis"), h("div", { class: "sub" }, "Bottlenecks and risky settings found in live port statistics (utilisation, errors, link-speed mismatches via LLDP) and in the latest config backup of each device. Fixes are generated by NetHub and pushed with a dry run first; a backup is taken before any change."));
  const box = h("div", {}), sel = new Set();
  const load = async () => {
    const r = await api("/analysis"); sel.clear();
    const fixable = r.findings.filter(f => f.fixable);
    box.replaceChildren(
      h("div", { class: "bar" }, h("span", { class: "mute" }, `${r.findings.length} finding${r.findings.length == 1 ? "" : "s"} across ${r.devices} devices · ${fixable.length} with an automatic fix`),
        h("span", { class: "sp" }), h("button", { onclick: guard(load) }, "Re-analyze"),
        canEdit && h("button", { class: "pri", onclick: () => { if (!sel.size) return toast("Tick the findings to fix first", true); fixForm([...sel]); } }, "Push selected fixes…")),
      r.skipped.length > 0 && h("div", { class: "mute", style: "margin-bottom:8px" }, "Config rules skipped: " + r.skipped.map(x => `${x.device} (${x.reason})`).join("; ")),
      table([{ h: "", f: f => f.fixable && canEdit ? h("input", { type: "checkbox", onchange: e => e.target.checked ? sel.add(f.id) : sel.delete(f.id) }) : "" },
        { h: "Severity", f: f => pill(f.severity, sevCls(f.severity)) }, { h: "Device", f: f => h("a", { href: "#/device/" + f.device_id }, f.device) }, { h: "Port", f: f => f.port || "–" },
        { h: "Finding", cls: "wrap", f: f => h("div", {}, h("b", {}, f.title), h("div", { class: "mute" }, f.detail), f.fix && h("pre", {}, f.fix.join("\n")), f.disruptive && h("div", { class: "err" }, "Briefly disruptive when applied"), !f.fixable && f.rule !== "saturated" && f.rule !== "errors" && f.rule !== "discards" && f.rule !== "speed_mismatch" ? h("div", { class: "mute" }, "No automatic fix for this platform.") : "") }],
        r.findings, { empty: "No problems found. (Live rules need interface data; config rules need a config backup - run one under Configuration.)" }));
  };
  const fixForm = ids => {
    const ov = h("div", { class: "modal", onmousedown: e => e.target === ov && ov.remove() }), dry = h("input", { type: "checkbox", checked: true, style: "width:auto" });
    ov.append(h("div", { class: "box" }, h("h3", {}, `Push ${ids.length} fix${ids.length == 1 ? "" : "es"}`), h("p", { class: "mute" }, "The commands are shown first (dry run). Untick the box to apply: the device is backed up, the change pushed, and the config saved."),
      h("label", { style: "display:flex;gap:8px;margin:10px 0" }, dry, "Dry run (change nothing)"),
      h("div", { class: "bar", style: "justify-content:flex-end;margin:0" }, h("button", { onclick: () => ov.remove() }, "Cancel"), h("button", { class: "pri", onclick: guard(async () => {
        const r = await api("/analysis/fix", "POST", { ids, dry_run: dry.checked }); ov.remove(); adoptResults(r); if (!r.dry_run) load();
      }) }, "Run"))));
    document.body.append(ov);
  };
  el.append(box); await load();
};

function exportSnmp() {
  const admin = S.user.role === "admin";
  modal("Export SNMP settings", [
    { name: "format", label: "What to export", type: "select", value: "netbox-devices", options: [
      { value: "netbox-fields", label: "1. NetBox custom fields (CSV) - import this first" }, { value: "netbox-devices", label: "2. NetBox devices with SNMP custom fields (CSV)" }, { value: "json", label: "JSON (scripts / NetBox API)" }] },
    { name: "netbox", label: "NetBox version (custom-field CSV column name)", type: "select", value: "4", options: [{ value: "4", label: "4.x (object_types)" }, { value: "3", label: "3.x (content_types)" }] },
    { name: "role", label: "Device role (must exist in NetBox)", value: "network-device" },
    { name: "device_type", label: "Device type used when a device has no model (must exist in NetBox)", placeholder: "unknown" },
    { name: "site", label: "Site used when a device has none (must exist in NetBox)", placeholder: "unknown" },
    { name: "all", label: "Include devices that have no SNMP credential", type: "checkbox" },
    admin && { name: "secrets", label: "Include secrets (community strings, v3 passphrases) - stored in plain text in the file; the export is logged", type: "checkbox" },
  ].filter(Boolean), v => {
    const q = new URLSearchParams({ format: v.format, netbox: v.netbox, role: v.role, device_type: v.device_type, site: v.site, all: v.all ? "1" : "0", secrets: v.secrets ? "1" : "0" });
    const a = h("a", { href: "/api/export/snmp?" + q, download: "" }); document.body.append(a); a.click(); a.remove();
    toast("Export downloading" + (v.secrets ? " - it contains secrets, handle with care" : ""));
  }, "Download", h("p", { class: "mute" }, "NetBox has no built-in SNMP fields, so settings are exported as custom fields on devices (cf_snmp_*). Secrets are left out unless you tick the box."));
}

views.snmp = async el => {
  const r = await api("/snmp");
  const ids = () => [...el.querySelectorAll("input[data-id]:checked")].map(i => +i.dataset.id);
  const state = d => !d.cred_name || !d.snmp_enabled ? "" : d.ok == null ? "" : d.ok ? "up" : "down";
  const creds = await api("/credentials");
  el.append(h("h1", {}, "SNMP"), h("div", { class: "sub" }, "Which devices are monitored over SNMP, with which credential, and whether it is working. Community strings and passwords are never shown."),
    h("div", { class: "grid g4", style: "margin-bottom:14px" }, r.credentials.length ? r.credentials.map(c => h("div", { class: "card" }, h("b", {}, c.name), h("div", { class: "mute" }, `SNMP v${c.version} · ${c.auth || "no secret"}`), h("div", { class: "mute" }, `${c.devices} device${c.devices == 1 ? "" : "s"}`)))
      : h("div", { class: "card mute" }, "No credential has SNMP settings yet. Add one under Settings → Credentials.")),
    h("div", { class: "bar" },
      h("button", { onclick: guard(async () => { const x = await api("/snmp/test-all", "POST"); toast(`${x.ok} OK, ${x.failed} failing`); route(); }) }, "Test all"),
      h("button", { class: "pri", onclick: () => { const sel = ids(); if (!sel.length) return toast("Tick the devices first", true); adoptForm({ ids: sel }); } }, "Enable SNMP on selected…"),
      h("button", { onclick: () => el.querySelectorAll("input[data-id]").forEach(i => i.checked = !i.checked) }, "Invert selection"),
      h("button", { onclick: () => { const sel = ids(); if (!sel.length) return toast("Tick the devices first", true);
        modal(`Assign credential to ${sel.length} device(s)`, [{ name: "cred_id", label: "Credential", type: "select", options: creds.map(c => ({ value: c.id, label: c.name })) }],
          async v => { await api("/devices/bulk", "POST", { ids: sel, cred_id: +v.cred_id }); toast("Updated"); route(); }); } }, "Assign credential to selected…"),
      h("span", { class: "sp" }), h("button", { onclick: () => exportSnmp() }, "Export for NetBox…"), h("button", { onclick: () => go("settings") }, "Manage credentials"), h("button", { onclick: () => go("config") }, "Push SNMP settings…")),
    table([{ h: "", f: d => h("input", { type: "checkbox", "data-id": d.id, onclick: e => e.stopPropagation() }) }, { h: "Device", f: d => h("span", {}, dot(state(d)), d.name) }, { h: "Address", cls: "mono", f: d => d.host },
      { h: "Credential", f: d => d.cred_name || h("span", { class: "mute" }, "none") }, { h: "SNMP", f: d => !d.can_snmp ? h("span", { class: "mute" }, "n/a for this driver") : d.snmp_enabled ? `v${d.version} · ${d.auth}` : h("span", { class: "mute" }, "not configured") },
      { h: "sysName", f: d => d.sysname || "–" }, { h: "Location", f: d => d.location || "–" }, { h: "Contact", f: d => d.contact || "–" },
      { h: "Problem", cls: "wrap err", f: d => d.ok === 0 ? d.error : "" }, { h: "Checked", f: d => d.ts ? fmt.ago(d.ts) : "never" },
      { h: "", f: d => d.can_snmp ? h("button", { onclick: e => { e.stopPropagation(); guard(async () => { const x = await api(`/devices/${d.id}/snmp-test`, "POST"); toast(x.ok ? `${d.name}: SNMP OK` : `${d.name}: ${x.error}`, !x.ok); route(); })(); } }, "Test") : "" }],
      r.devices, { click: d => go("device/" + d.id), empty: "No devices yet." }));
};

/* ---------- shell / routing ---------- */
const NAV = [["dashboard", "Overview"], ["devices", "Devices"], ["clients", "Clients"], ["interfaces", "Interfaces"], ["guests", "Guests"], ["analysis", "Analysis"], ["vlans", "VLANs"], ["wifi", "WiFi"], ["snmp", "SNMP"], ["events", "Events"], ["config", "Configuration"], ["discovery", "Discovery"], ["settings", "Settings"]];
function go(p) { location.hash = "#/" + p; }
let seq = 0;
async function route() {
  if (!S.user) return;
  const my = ++seq, [path] = (location.hash.slice(2) || "dashboard").split("?"), [name, arg] = path.split("/");
  const main = $("main"); if (!main) return;
  const el = h("div", {}), prevScroll = window.scrollY;
  document.querySelectorAll("nav a[data-r]").forEach(a => a.classList.toggle("on", a.dataset.r === (name === "device" ? "devices" : name)));
  try { await (views[name] || views.dashboard)(el, arg); } catch (e) { if (e.message === "signed out") return; el.append(h("div", { class: "warnbar" }, "Could not load this page: " + e.message)); }
  if (my === seq) { main.replaceChildren(el); window.scrollTo(0, prevScroll); }
}
async function refreshBadge() { try { const s = await api("/events?acked=0&severity=critical&since=24&limit=99"); const b = $("#badge"); if (b) { b.textContent = s.length || ""; b.style.display = s.length ? "" : "none"; } } catch { } }
function shell() {
  $("#app").replaceChildren(h("div", { class: "shell" }, h("nav", {}, h("div", { class: "brand" }, h("i"), "NetHub", h("button", { class: "navtoggle", "aria-label": "Menu", onclick: e => e.currentTarget.closest("nav").classList.toggle("open") }, "☰")),
    NAV.map(([r, l]) => h("a", { href: "#/" + r, "data-r": r }, l, r === "events" && h("span", { class: "badge", id: "badge", style: "display:none" }))), h("div", { class: "sp" }),
    h("div", { class: "who" }, S.user.username + " · " + S.user.role), h("div", { class: "mute", style: "font-size:11px;margin-bottom:6px" }, "NetHub v" + (S.user.version || "?")), h("a", { href: "#", onclick: async e => { e.preventDefault(); await api("/logout", "POST"); S.user = null; boot(); } }, "Sign out")), h("main", {})));
  clearInterval(S.timer);
  S.timer = setInterval(() => { if (!document.hidden && !document.querySelector(".modal") && !document.activeElement?.matches("input,textarea") && ["dashboard", "devices", "events", "device", "clients", "interfaces"].includes((location.hash.slice(2) || "dashboard").split(/[/?]/)[0])) route(); refreshBadge(); }, 20000);
  route(); refreshBadge();
}
function loginView() {
  const err = h("div", { class: "err", style: "min-height:20px;margin-top:8px" });
  const u = h("input", { placeholder: "Username", autocomplete: "username", style: "width:100%;margin-bottom:10px" }), p = h("input", { type: "password", placeholder: "Password", autocomplete: "current-password", style: "width:100%" });
  $("#app").replaceChildren(h("div", { class: "login" }, h("div", { class: "card" }, h("h1", { style: "margin-bottom:16px" }, "NetHub"),
    h("form", { onsubmit: async e => { e.preventDefault(); try { S.user = await api("/login", "POST", { username: u.value, password: p.value }); shell(); } catch (x) { err.textContent = x.message; } } }, u, p, err, h("button", { class: "pri", style: "width:100%" }, "Sign in")))));
  u.focus();
}
async function boot() { try { S.user = await api("/me"); shell(); } catch { S.user = null; loginView(); } }
window.addEventListener("hashchange", () => { document.querySelector("nav")?.classList.remove("open"); route(); });
boot();
