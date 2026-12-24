// A small SVG chart with a tooltip and the same numbers as a table.
import { $, el } from "/static/common.js";

const NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs, text) { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (text != null) n.textContent = text; return n; }
export function table(cols, rows, none) {
  if (!rows.length) return el("p", { className: "soft", textContent: none });
  const cell = (tag, c, v) => { const n = el(tag, { className: c.cls || "" }); if (tag === "th") n.scope = "col"; n.append(v instanceof Node ? v : String(v)); return n; };
  return el("table", {}, el("thead", {}, el("tr", {}, ...cols.map((c) => cell("th", c, c.name)))), el("tbody", {}, ...rows.map((r) => el("tr", {}, ...cols.map((c) => cell("td", c, c.get(r)))))));
}
function niceMax(v) { if (v <= 0) return 1; const p = 10 ** Math.floor(Math.log10(v)); return [1, 2, 2.5, 5, 10].find((m) => m * p >= v) * p; }
export function chart(title, points, series, fmt, kind) {
  const box = el("figure", { className: "chart" }, el("h3", { textContent: title }));
  const legend = el("div", { className: "legend" });
  if (series.length > 1) for (const s of series) { const i = el("i"); i.style.background = `var(${s.color})`; legend.append(el("span", {}, i, s.name)); }
  const s = svg("svg", { role: "img", "aria-label": title + ". Values are in the table below." });
  const label = (p) => new Date(p.start).toLocaleString([], points.length > 1 && new Date(points[1].start) - new Date(points[0].start) >= 86400000 ? { month: "short", day: "numeric" } : { weekday: "short", hour: "2-digit", minute: "2-digit" });
  box.append(legend, s, el("details", {}, el("summary", { textContent: "Show as table" }), el("div", { className: "scroll" },
    table([{ name: "Start", get: label }, ...series.map((x) => ({ name: x.name, cls: "n", get: (p) => fmt(p[x.key]) }))], points, ""))));
  const draw = () => {
    const W = s.clientWidth || 420, H = 190, L = 62, R = 8, T = 10, B = 24;
    s.setAttribute("viewBox", `0 0 ${W} ${H}`); s.replaceChildren();
    const max = niceMax(Math.max(0, ...points.flatMap((p) => series.map((x) => p[x.key] ?? 0))));
    const slot = (W - L - R) / points.length, x = (i) => L + slot * (i + 0.5), y = (v) => H - B - (v / max) * (H - T - B);
    for (const f of [0, 0.5, 1]) {
      s.append(svg("line", { x1: L, x2: W - R, y1: y(max * f), y2: y(max * f), stroke: `var(${f ? "--line" : "--axis"})` }));
      s.append(svg("text", { x: L - 8, y: y(max * f) + 4, "text-anchor": "end" }, fmt(max * f)));
    }
    const n = Math.max(2, Math.min(4, Math.floor((W - L) / 120)));
    for (let k = 0; k < n; k++) { const i = Math.round((k * (points.length - 1)) / (n - 1)); s.append(svg("text", { x: x(i), y: H - 6, "text-anchor": k === 0 ? "start" : k === n - 1 ? "end" : "middle" }, label(points[i]))); }
    if (kind === "bar") {
      const w = Math.min(24, Math.max(1, slot - 2)), r = Math.min(4, w / 2);
      points.forEach((p, i) => { const v = p[series[0].key]; if (!v) return; const a = x(i) - w / 2, t = y(v), h = H - B - t, q = Math.min(r, h);
        s.append(svg("path", { d: `M${a},${H - B}v${-(h - q)}q0,${-q} ${q},${-q}h${w - 2 * q}q${q},0 ${q},${q}v${h - q}z`, fill: `var(${series[0].color})` })); });
    } else for (const q of series) {
      let d = "", pen = false;
      points.forEach((p, i) => { const v = p[q.key]; if (v == null) { pen = false; return; } d += `${pen ? "L" : "M"}${x(i)},${y(v)}`; pen = true; });
      s.append(svg("path", { d, fill: "none", stroke: `var(${q.color})`, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    }
    const cross = svg("line", { y1: T, y2: H - B, stroke: "var(--axis)", visibility: "hidden" }); s.append(cross);
    const dots = kind === "bar" ? [] : series.map((q) => svg("circle", { r: 5, fill: `var(${q.color})`, stroke: "var(--bg)", "stroke-width": 2, visibility: "hidden" })); s.append(...dots);
    s.onpointermove = (e) => {
      const i = Math.max(0, Math.min(points.length - 1, Math.floor((e.clientX - s.getBoundingClientRect().left - L) / slot))), p = points[i];
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      dots.forEach((c, k) => { const v = p[series[k].key]; c.setAttribute("visibility", v == null ? "hidden" : "visible"); if (v != null) { c.setAttribute("cx", x(i)); c.setAttribute("cy", y(v)); } });
      $("tip").textContent = label(p) + "\n" + series.map((q) => `${q.name}: ${fmt(p[q.key])}`).join("\n"); $("tip").hidden = false;
      const w = $("tip").offsetWidth; $("tip").style.left = Math.min(e.clientX + 14, innerWidth - w - 8) + "px"; $("tip").style.top = e.clientY + 14 + "px";
    };
    s.onpointerleave = () => { $("tip").hidden = true; cross.setAttribute("visibility", "hidden"); dots.forEach((c) => c.setAttribute("visibility", "hidden")); };
  };
  new ResizeObserver(draw).observe(s);
  return box;
}
