import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";
import { chart, table } from "./chart.js";

const api = (path, ...rest) => call("/llm-observability" + path, ...rest);
const POLL_MS = 1500, PAGE = 50;
const words = (s) => s.replaceAll("_", " ");
const pct = (v) => (v == null ? "n/a" : (v * 100).toFixed(1) + "%");
const ms = (v) => (v == null ? "n/a" : v >= 10000 ? (v / 1000).toFixed(1) + " s" : (v && v < 10 ? v.toFixed(1) : Math.round(v).toLocaleString()) + " ms");
const num = (v) => v.toLocaleString();
const when = (s) => new Date(s).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
function usd(value) {
  if (value == null) return "unknown";
  const v = Number(value);
  if (v && v < 0.01) return "$" + v.toLocaleString(undefined, { maximumSignificantDigits: 2, maximumFractionDigits: 10 });
  return "$" + v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: v && v < 1 ? 3 : 2 });
}
const tag = (text, kind = "") => el("span", { className: `tag ${kind}`, textContent: text });
const wait = () => new Promise((done) => setTimeout(done, POLL_MS));

// Work in the background is read again until it is done, or until the person opens another page.
async function until(ready, tries = 400) {
  const place = location.hash;
  for (let i = 0; i < tries && location.hash === place; i++) {
    if (await ready()) return true;
    await wait();
  }
  return false;
}

// Overview
const hasDemo = (features) => features.some((f) => f.name.startsWith("demo-"));
async function showOverview() {
  const feature = document.querySelector("#overview-view .feature").value;
  const o = await api(`/overview?hours=${$("hours").value}` + (feature ? `&feature=${encodeURIComponent(feature)}` : ""));
  const t = o.total, p = o.previous;
  $("empty").hidden = t.calls > 0; $("numbers").hidden = !t.calls;
  if (!t.calls) return;
  $("demo-note").hidden = !hasDemo(o.features);
  const tile = (name, value, before) => el("div", {}, el("dt", { textContent: name }), el("dd", {}, value, el("small", { textContent: before })));
  const was = (v) => (p.calls ? `${v} in the period before` : "no earlier data");
  $("tiles").replaceChildren(tile("Calls", num(t.calls), was(num(p.calls))), tile("Error rate", pct(t.error_rate), was(pct(p.error_rate))),
    tile("Failed quality checks", pct(t.check_failure_rate), was(pct(p.check_failure_rate))), tile("p95 latency", ms(t.p95_ms), was(ms(p.p95_ms))),
    tile("Known cost", usd(t.cost_usd), t.unpriced ? `${num(t.unpriced)} calls have no price` : was(usd(p.cost_usd))));
  const series = o.series.map((s) => ({ ...s, cost_usd: Number(s.cost_usd) }));
  $("charts").replaceChildren(
    chart("Calls", series, [{ name: "Calls", key: "calls", color: "--s1" }], (v) => num(Math.round(v * 10) / 10), "bar"),
    chart("Share of calls with a problem", series, [{ name: "Failed quality check", key: "check_failure_rate", color: "--s1" }, { name: "Error", key: "error_rate", color: "--s2" }], pct, "line"),
    chart("Latency", series, [{ name: "p50", key: "p50_ms", color: "--s1" }, { name: "p95", key: "p95_ms", color: "--s2" }], ms, "line"),
    chart("Known cost", series, [{ name: "Cost", key: "cost_usd", color: "--s1" }], usd, "bar"));
  const cols = [{ name: "Name", get: (r) => r.name }, { name: "Calls", cls: "n", get: (r) => num(r.calls) }, { name: "Errors", cls: "n", get: (r) => pct(r.error_rate) },
    { name: "Failed checks", cls: "n", get: (r) => pct(r.check_failure_rate) }, { name: "p50", cls: "n", get: (r) => ms(r.p50_ms) }, { name: "p95", cls: "n", get: (r) => ms(r.p95_ms) },
    { name: "Known cost", cls: "n", get: (r) => (r.unpriced === r.calls ? "unknown" : usd(r.cost_usd) + (r.unpriced ? ` (${r.unpriced} without a price)` : "")) }];
  $("features").replaceChildren(table(cols, o.features, "")); $("models").replaceChildren(table(cols, o.models, ""));
}
$("load-demo").onclick = (e) => busy(e.target, "Loading the demo. This takes a few seconds…", async () => {
  await api("/demo", "POST");
  if (await until(async () => (await api("/features")).length >= 3, 40)) { await loadFeatures(); await showOverview(); return "Demo loaded. Run a scan on the alerts page to find the incident."; }
});
$("delete-demo").onclick = (e) => busy(e.target, "Deleting the demo…", async () => { await api("/demo", "DELETE"); await loadFeatures(); await showOverview(); });

// Traces
let oldest = null;
const RESULT = (r) => (r.status === "error" ? tag("Error", "bad") : r.failed_checks ? tag(`${r.failed_checks} failed check(s)`, "bad") : "OK");
const TRACE_COLUMNS = [{ name: "Time", get: (r) => el("a", { href: `#trace/${encodeURIComponent(r.id)}`, textContent: when(r.ts) }) }, { name: "Feature", get: (r) => r.feature }, { name: "Result", get: RESULT },
  { name: "Latency", cls: "n", get: (r) => ms(r.latency_ms) }, { name: "Cost", cls: "n", get: (r) => usd(r.cost_usd) }, { name: "Input", cls: "text", get: (r) => r.input || "(empty)" }];
let shown = [];
async function showTraces(older = false) {
  const q = new URLSearchParams({ limit: PAGE }), feature = document.querySelector("#traces-view .feature").value;
  if (feature) q.set("feature", feature);
  if ($("problem").value) q.set("problem", $("problem").value);
  if ($("q").value.trim()) q.set("q", $("q").value.trim());
  if (older && oldest) q.set("before", oldest);
  const place = q.toString();
  latest = place;
  const got = await api("/traces?" + place);
  if (latest !== place) return; // A newer search has started.
  shown = older ? shown.concat(got) : got;
  oldest = shown.at(-1)?.id ?? null;
  $("more").hidden = got.length < PAGE;
  $("trace-list").replaceChildren(table(TRACE_COLUMNS, shown, q.has("q") ? "No match in the newest 5,000 calls that fit the filters." : "No traces match."));
}
let latest = "", timer = 0;
$("problem").onchange = () => route();
$("q").oninput = () => { clearTimeout(timer); timer = setTimeout(() => showTraces().catch((e) => say(e.message, true)), 300); };
$("more").onclick = (e) => busy(e.target, "Loading…", () => showTraces(true));

// One trace
const block = (name, text) => [el("h2", { textContent: name }), el("pre", { textContent: text || "(empty)", tabIndex: 0 })];
const fact = (name, value) => [el("dt", { textContent: name }), el("dd", { textContent: value })];
const working = (t) => [...t.judgements, ...t.replays].some((x) => x.status === "working");
async function showTrace(id) {
  const t = await api(`/traces/${encodeURIComponent(id)}`);
  renderTrace(t);
  if (working(t)) followTrace(t.id);
}
const followTrace = (id) => until(async () => { await wait(); const t = await api(`/traces/${encodeURIComponent(id)}`); if (working(t)) return false; renderTrace(t); return true; }).catch((e) => say(e.message, true));
function renderTrace(t) {
  const url = `/traces/${encodeURIComponent(t.id)}`, old = { criterion: $("criterion")?.value, system: $("try-system")?.value };
  const again = async () => showTrace(t.id);
  const good = action("Good", (e) => rate(e, true)), bad = action("Bad", (e) => rate(e, false));
  const rate = (e, value) => busy(e.target, "Saving…", async () => { renderTrace(await api(`${url}/feedback`, "PUT", { good: value })); return "Feedback saved."; });
  good.setAttribute("aria-pressed", t.human_good === true); bad.setAttribute("aria-pressed", t.human_good === false);
  const criterion = el("textarea", { id: "criterion", rows: 3, maxLength: 2000, value: old.criterion ?? $("sample-form").elements.criterion.value });
  const system = el("textarea", { id: "try-system", className: "code", rows: 6, maxLength: 200000, value: old.system ?? t.system });
  const start = (path, body) => (e) => busy(e.target, "Starting…", async () => { await api(url + path, "POST", body()); await again(); });
  const checks = Object.entries(t.checks);
  $("trace-view").replaceChildren(
    el("div", { className: "head" }, el("h1", { textContent: t.feature }), el("a", { href: "#traces", textContent: "Back to traces" }), action("Delete", (e) => { if (confirm("Delete this trace with its judgements and replays?")) busy(e.target, "Deleting…", async () => { await api(url, "DELETE"); location.hash = "#traces"; }); })),
    el("div", { className: "columns" },
      el("div", {}, ...(t.error ? block("Error", t.error) : []), ...block("Output", t.output), ...block("Input", t.input), ...block("System prompt", t.system), ...t.replays.flatMap(replayResult)),
      el("div", {}, el("h2", { textContent: "Call" }), el("dl", { className: "facts" }, ...fact("Id", t.id), ...fact("Time", when(t.ts)), ...fact("Model", t.model), ...fact("Prompt version", t.prompt_version || "not set"), ...fact("Latency", ms(t.latency_ms)),
        ...fact("Tokens", `${num(t.input_tokens)} in, ${num(t.cache_read_input_tokens)} from cache, ${num(t.cache_creation_input_tokens)} written to cache, ${num(t.output_tokens)} out`), ...fact("Cost", usd(t.cost_usd) + (t.cost_note ? ` (${t.cost_note})` : "")), ...fact("Stop reason", t.stop_reason || "not set"), ...Object.entries(t.metadata).flatMap(([k, v]) => fact(k, String(v)))),
        el("h2", { textContent: "Automatic checks" }), checks.length ? el("div", {}, ...checks.map(([k, why]) => el("p", {}, tag(words(k), "bad"), ` ${why}`))) : el("p", { textContent: t.status === "error" ? "Not run, because the call failed." : "All passed." }),
        el("h2", { textContent: "Your feedback" }), t.human_by && el("small", { textContent: `Given by ${t.human_by}` }), t.human_note && el("p", { textContent: t.human_note }), el("div", { className: "row" }, good, bad),
        el("section", { className: "block" }, el("h2", { textContent: "AI judge" }), el("label", {}, "Criterion", criterion), el("div", { className: "row" }, action("Judge this call", start("/judgements", () => ({ criterion: criterion.value })))), ...t.judgements.map(judgement)),
        el("section", { className: "block" }, el("h2", { textContent: "Replay" }), el("p", { className: "soft", textContent: "Runs the masked input again on this service's model, which can differ from yours. It uses your plan's AI allowance." }), el("label", {}, "System prompt to try", system), el("div", { className: "row" }, action("Replay", start("/replays", () => ({ system: system.value }))))))));
}
function judgement(j) {
  const verdict = { working: () => tag("Judging…"), failed: () => tag("Not judged"), done: () => (j.passed == null ? tag("Verdict rejected") : tag(j.passed ? "Pass" : "Fail", j.passed ? "good" : "bad")) }[j.status]();
  return el("div", { className: "result" }, el("p", {}, verdict, ` ${j.problem || j.reason}`), j.quote && el("p", { className: "soft", textContent: `Quote: “${j.quote}”` }), el("small", { textContent: j.criterion }));
}
function replayResult(r) {
  const title = el("h2", { textContent: `Replay on ${r.model}, ${when(r.created_at)}` });
  if (r.status !== "done") return [title, el("p", { className: "note", textContent: r.status === "working" ? "Running. This can take a minute." : `No replay: ${r.problem}` })];
  return [title, el("p", { className: "soft", textContent: `${ms(r.latency_ms)}. Checks fixed: ${r.fixed.map(words).join(", ") || "none"}. Newly failing: ${r.broken.map(words).join(", ") || "none"}.` }),
    el("pre", { tabIndex: 0 }, ...r.diff.map((d) => el({ removed: "del", added: "ins", same: "span" }[d.op], { textContent: d.text })))];
}

// Quality
async function showQuality() {
  const a = await api("/agreement");
  $("agreement").textContent = a.n ? `The AI judge agrees with your team on ${pct(a.agreement)} of ${num(a.n)} calls that both have judged${a.kappa == null ? "" : `, kappa ${a.kappa.toFixed(2)}`}.` : "Mark some judged calls as good or bad. Then this shows how often the AI agrees with you.";
}
$("sample-form").onsubmit = (e) => {
  e.preventDefault();
  const data = Object.fromEntries(new FormData(e.target)), body = { criterion: data.criterion, feature: data.feature || null, hours: Number(data.hours), n: Number(data.n) };
  busy(e.submitter, "Judging. This can take a minute…", async () => {
    const started = await api("/samples", "POST", body);
    await until(async () => { const s = await api(`/samples/${started.id}`); showSample(s, started.available); return !s.working; });
    await showQuality();
  });
};
function showSample(s, available) {
  const parts = [`${s.judged} judged`, s.rejected && `${s.rejected} verdict(s) rejected`, s.failed && `${s.failed} not judged`, s.working && `${s.working} waiting`].filter(Boolean).join(", ");
  const valid = s.judged - s.rejected;
  $("sample").replaceChildren(el("h2", { textContent: valid ? `${Math.round(s.pass_rate * valid)} of ${valid} pass` : "No valid verdict yet" }), el("p", { className: "soft", textContent: `${parts}, from ${num(available)} successful calls. A small sample gives a rough idea only.` }),
    ...s.results.map((j) => { const box = judgement(j); box.append(" ", el("a", { href: `#trace/${encodeURIComponent(j.trace_id)}`, textContent: "Open call" })); return box; }));
}

// Alerts
function alertItem(a) {
  const b = a.status === "open" && action("Acknowledge", (e) => busy(e.target, "Saving…", async () => { try { await api(`/alerts/${a.id}/acknowledge`, "POST"); } finally { await showAlerts(); } }));
  return el("li", {}, tag(a.status, a.status === "open" ? "bad" : ""), el("p", {}, el("strong", { textContent: `${a.feature}: ` }), a.message, el("small", { textContent: `First seen ${when(a.first_seen)}, last seen ${when(a.last_seen)}${a.acknowledged_by ? `, acknowledged by ${a.acknowledged_by}` : ""}` })), b);
}
let lastAlert = null;
async function showAlerts() {
  const [active, scan] = await Promise.all([api("/alerts?active=true&limit=100"), api("/scan")]);
  badge(active); lastAlert = null; $("resolved").hidden = false; $("resolved").textContent = "Show resolved alerts";
  $("alert-list").replaceChildren(...active.map(alertItem));
  if (!active.length) $("alert-list").append(el("li", { textContent: scan.finished_at ? "No active alerts." : "No scan has run yet." }));
  showReport(scan);
}
function showReport(scan) {
  const cols = [{ name: "Feature", get: (f) => f.feature }, { name: "Before", cls: "n", get: (f) => num(f.baseline_calls) }, { name: "Recent", cls: "n", get: (f) => num(f.recent_calls) }, { name: "Result", cls: "text", get: (f) => f.findings.map((x) => x.message).join(". ") || f.skipped || "No drift found" }];
  $("report").replaceChildren(...(scan.error ? [el("p", { className: "note", textContent: `The last scan failed. ${scan.error}` })] : []), ...(scan.finished_at ? [el("h2", { textContent: `Last scan, ${when(scan.finished_at)}` }), el("div", { className: "scroll" }, table(cols, scan.features, "No calls to compare."))] : []));
}
function badge(active) { const n = active.filter((a) => a.status === "open").length; $("badge").textContent = n; $("badge").hidden = !n; }
$("resolved").onclick = (e) => busy(e.target, "Loading…", async () => {
  const got = await api(`/alerts?active=false&limit=${PAGE}` + (lastAlert ? `&before=${lastAlert}` : ""));
  if (!got.length && !lastAlert) return "No resolved alerts.";
  lastAlert = got.at(-1)?.id ?? lastAlert; $("alert-list").append(...got.map(alertItem));
  $("resolved").textContent = "Show older resolved alerts"; $("resolved").hidden = got.length < PAGE;
});
$("scan").onclick = (e) => busy(e.target, "Comparing…", async () => {
  await api("/scan", "POST");
  if (await until(async () => (await api("/scan")).status !== "working")) { await showAlerts(); return "Scan finished."; }
});

// Connect
function showConnect() {
  $("python").textContent = `from tracer import Tracer

tracer = Tracer("${location.origin}", api_key=os.environ["OBSERVABILITY_KEY"])
with tracer.trace(feature="support-chat", model="claude-opus-5-6", system=system, input=question) as t:
    t.from_response(client.messages.create(...))`;
  $("curl").textContent = `curl ${location.origin}/api/v1/llm-observability/traces \\
  -H "Authorization: Bearer $OBSERVABILITY_KEY" -H "Content-Type: application/json" \\
  -d '{"traces": [{"id": "t1", "feature": "chat", "model": "claude-opus-5-6", "input": "Hi", "output": "Hello", "input_tokens": 5, "output_tokens": 3, "latency_ms": 820}]}'`;
}

const VIEWS = { overview: showOverview, traces: () => showTraces(), trace: (id) => { $("trace-view").replaceChildren(); return showTrace(decodeURIComponent(id)); }, quality: showQuality, alerts: showAlerts, connect: showConnect };
async function route() {
  const [name, id] = location.hash.slice(1).split("/"), view = VIEWS[name] && (name !== "trace" || id) ? name : "overview";
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${view === "trace" ? "traces" : view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try { await VIEWS[view](id); say(""); } catch (e) { say(e.message, true); }
}
async function loadFeatures() {
  const features = await api("/features");
  for (const select of document.querySelectorAll("select.feature")) {
    const value = select.value;
    select.replaceChildren(el("option", { value: "", textContent: "All" }), ...features.map((f) => el("option", { value: f, textContent: f })));
    select.value = features.includes(value) ? value : "";
  }
}
for (const select of document.querySelectorAll("#overview-view .feature, #traces-view .feature, #hours")) select.onchange = () => route();
addEventListener("hashchange", route);
showUser().then(async () => { await loadFeatures(); badge(await api("/alerts?active=true&limit=100")); await route(); }).catch((e) => say(e.message, true));
