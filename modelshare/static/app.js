(() => {
"use strict";
const S = { metric: "spend", mode: "share", range: "daily", lab: null, sort: { labs: "share_month", models: "share_month" }, dir: { labs: -1, models: -1 } };
let D = null;
const charts = {};
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const pct = (x, d = 1) => (x == null ? "–" : (x * 100).toFixed(d) + "%");
const usd = (x) => x >= 1e9 ? "$" + (x / 1e9).toFixed(2) + "B" : x >= 1e6 ? "$" + (x / 1e6).toFixed(x >= 1e7 ? 1 : 2) + "M" : x >= 1e3 ? "$" + (x / 1e3).toFixed(0) + "K" : "$" + x.toFixed(0);
const tok = (x) => x >= 1e12 ? (x / 1e12).toFixed(2) + "T" : x >= 1e9 ? (x / 1e9).toFixed(x >= 1e11 ? 0 : 1) + "B" : x >= 1e6 ? (x / 1e6).toFixed(0) + "M" : String(Math.round(x));
const fmtv = (x) => (S.metric === "spend" ? usd(x) : tok(x));
const sum = (a) => a.reduce((s, x) => s + x, 0);
const day = (s) => new Date(s + "T00:00:00Z");
const short = (s) => day(s).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const monthYear = (s) => day(s).toLocaleDateString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
const weekOf = (s) => "Week of " + day(s).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
const labMeta = (id) => D.lab_meta[id] || D.lab_meta.other;
const mob = () => window.innerWidth < 600;

const base = () => ({
  animationDuration: 300,
  textStyle: { fontFamily: getComputedStyle(document.body).fontFamily },
  grid: { left: 8, right: mob() ? 8 : 150, top: 18, bottom: 28, containLabel: true },
  tooltip: { trigger: "axis", confine: true, backgroundColor: "#fff", borderColor: "#e7e6e1", textStyle: { color: "#1d1d1f", fontSize: 12 } },
});
const legend = () => mob()
  ? { type: "scroll", bottom: 0, left: 0, right: 0, itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11 } }
  : { type: "scroll", orient: "vertical", right: 0, top: 10, bottom: 10, itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 12 } };
function mk(id) {
  if (!charts[id]) charts[id] = echarts.init($(id), null, { renderer: "canvas" });
  return charts[id];
}
function axisTip(params, isShare, totals, fmt = fmtv, head0 = (x) => x) {
  const rows = params.filter((p) => p.value > 0).sort((a, b) => b.value - a.value);
  const head = `<div style="font-weight:600;margin-bottom:3px">${esc(head0(params[0].axisValueLabel))}</div>`;
  return head + rows.slice(0, 14).map((p) => {
    const v = isShare ? pct(p.value / 100) : fmt(p.value);
    const extra = !isShare && totals ? ` <span style="color:#888">${pct(p.value / totals[p.dataIndex])}</span>` : "";
    return `<div style="display:flex;gap:14px;justify-content:space-between"><span>${p.marker}${esc(p.seriesName)}</span><b>${v}${extra}</b></div>`;
  }).join("") + (rows.length > 14 ? `<div style="color:#888">+${rows.length - 14} more</div>` : "");
}

function stacked(id, xs, series, opts = {}) {
  const share = S.mode === "share" && !opts.forceAbs;
  const fmt = opts.fmt || fmtv;
  const totals = xs.map((_, i) => sum(series.map((s) => s.data[i] || 0)));
  const out = series.map((s) => ({
    name: s.name, type: "line", stack: "t", symbol: "none", smooth: opts.gaps ? 0 : 0.25, sampling: opts.gaps ? undefined : "lttb",
    lineStyle: { width: 0.6, color: s.color }, itemStyle: { color: s.color },
    areaStyle: { color: s.color, opacity: 0.88 }, emphasis: { focus: "series" },
    data: s.data.map((v, i) => (v == null ? null : share ? (totals[i] ? (100 * v) / totals[i] : 0) : v)),
    markLine: s.markLine,
  }));
  if (opts.gaps && opts.gaps.length && out.length) {
    out[0].markArea = { silent: true, itemStyle: { color: "rgba(0,0,0,0.035)" }, label: { color: "#999", fontSize: 11, position: "inside" },
      data: opts.gaps.map(([a, b]) => [{ xAxis: a, name: (day(b) - day(a)) / 864e5 >= (mob() ? 180 : 70) ? opts.gapLabel || "" : "" }, { xAxis: b }]) };
  }
  const c = mk(id);
  c.setOption({
    ...base(), legend: legend(),
    grid: { ...base().grid, top: opts.top || 18, bottom: mob() ? 54 : 28 },
    tooltip: { ...base().tooltip, formatter: (p) => (p[0] && p[0].value == null ? `<b>${esc((opts.tipfmt || String)(p[0].axisValueLabel))}</b><br><span style="color:#888">${esc(opts.gapLabel || "No data")}</span>` : axisTip(p, share, totals, fmt, opts.tipfmt)) },
    xAxis: { type: "category", boundaryGap: false, data: xs, axisLabel: { formatter: opts.xfmt || short, color: "#888", hideOverlap: true }, axisLine: { lineStyle: { color: "#ddd" } }, axisTick: { show: false } },
    yAxis: { type: "value", max: share ? 100 : null, splitLine: { lineStyle: { color: "#f0efea" } }, axisLabel: { color: "#888", formatter: (v) => (share ? v + "%" : fmt(v)) } },
    series: out,
  }, true);
}

function gapRuns(H) {
  const runs = [];
  H.weeks.forEach((w, i) => {
    if (H.source[i]) return;
    const last = runs[runs.length - 1];
    if (last && last[2] === i - 1) { last[1] = w; last[2] = i; } else runs.push([w, w, i]);
  });
  return runs.map(([a, b]) => [a, b]);
}

function historyChart() {
  const H = D.history, metric = S.metric;
  $("main-title").textContent = (metric === "spend" ? "Spend" : "Token") + (S.mode === "share" ? " share" : "") + " by lab since 2023";
  const order = D.labs.map((l) => l.id);
  const ids = Object.keys(H.labs).sort((a, b) => (a === "other") - (b === "other") || ((order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99)));
  const series = ids.map((id) => ({ name: labMeta(id).name, color: labMeta(id).color, data: H.labs[id][metric] }));
  const gaps = gapRuns(H);
  const i0 = H.source.indexOf("trailing7"), iLive = H.source.indexOf("live");
  $("main-note").textContent = `Weekly, ${monthYear(H.weeks[0])} to ${monthYear(H.weeks[H.weeks.length - 1])}. ` +
    `Actual spend that OpenRouter's rankings page reported${i0 > 0 ? `: weekly totals to ${short(H.weeks[i0 - 1])}, ${H.weeks[i0 - 1].slice(0, 4)}, then 7-day totals from archived copies about once a week` : ""}` +
    `${iLive >= 0 ? `, and this site's own estimates from ${short(H.weeks[iLive])}, ${H.weeks[iLive].slice(0, 4)}` : ""}. ` +
    (gaps.length ? "Shaded weeks have no public spend data." : "");
  stacked("main-chart", H.weeks, series, { fmt: metric === "spend" ? usd : tok, xfmt: monthYear, tipfmt: weekOf, gaps, gapLabel: mob() ? "No data" : "No public spend data" });
}

function mainChart() {
  if (S.range === "history") { document.querySelector('[data-ctl=metric] [data-v=spend]').disabled = false; return historyChart(); }
  const weekly = S.range === "weekly";
  document.querySelector('[data-ctl=metric] [data-v=spend]').disabled = weekly;
  const metric = weekly ? "tokens" : S.metric;
  $("main-title").textContent = (metric === "spend" ? "Spend" : "Token") + (S.mode === "share" ? " share" : "") + " by lab";
  let xs, series;
  if (weekly) {
    const w = D.weekly_labs;
    xs = w.weeks;
    const ids = Object.keys(w.series).sort((a, b) => (a === "other") - (b === "other") || sum(w.series[b].slice(-8)) - sum(w.series[a].slice(-8)));
    series = ids.map((id) => ({ name: labMeta(id).name, color: labMeta(id).color, data: w.series[id] }));
    $("main-note").textContent = "Weekly tokens from OpenRouter's market share chart. Makers outside each week's top 9 are in Other. OpenRouter doesn't publish spend this far back.";
  } else {
    xs = D.dates;
    series = D.labs.map((l) => ({ name: l.name, color: l.color, data: l[metric] }));
    const w = D.windows.month;
    $("main-note").textContent = `Daily, ${short(w[0])} to ${short(w[1])}. ` + (metric === "spend" ? "Dollar amounts are list-price estimates scaled to OpenRouter's reported spend shares." : "Input plus output tokens.");
  }
  stacked("main-chart", xs, series, { fmt: metric === "spend" ? usd : tok });
}

function delta(l) {
  if (l.share_prev_7d == null) return '<span class="mute">–</span>';
  const pp = (l.share_7d - l.share_prev_7d) * 100;
  const cls = pp > 0.05 ? "up" : pp < -0.05 ? "down" : "mute";
  return `<span class="${cls}">${pp > 0 ? "+" : ""}${pp.toFixed(1)} pp</span>`;
}
const modelById = () => Object.fromEntries(D.models.map((m) => [m.id, m]));

function table(el, key, cols, rows, onclick) {
  const k = S.sort[key], dir = S.dir[key];
  const col = cols.find((c) => c.k === k);
  const sorted = rows.slice().sort((a, b) => {
    const va = col.v ? col.v(a) : a[k], vb = col.v ? col.v(b) : b[k];
    return (typeof va === "string" ? va.localeCompare(vb) : (va ?? -1) - (vb ?? -1)) * dir;
  });
  el.innerHTML = `<thead><tr>${cols.map((c) => `<th data-k="${c.k}" class="${c.l ? "l" : ""} ${c.k === k ? "sorted" : ""}">${c.t}${c.k === k ? (dir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}</tr></thead>` +
    `<tbody>${sorted.map((r) => `<tr data-id="${esc(r.id)}" class="${onclick ? "click" : ""} ${S.lab === r.id ? "sel" : ""}">${cols.map((c) => `<td class="${c.l ? "l" : ""}">${c.f(r)}</td>`).join("")}</tr>`).join("")}</tbody>`;
  el.querySelectorAll("th").forEach((th) => th.onclick = () => {
    const nk = th.dataset.k;
    if (S.sort[key] === nk) S.dir[key] *= -1; else { S.sort[key] = nk; S.dir[key] = cols.find((c) => c.k === nk).l ? 1 : -1; }
    table(el, key, cols, rows, onclick);
  });
  if (onclick) el.querySelectorAll("tbody tr").forEach((tr) => tr.onclick = () => onclick(tr.dataset.id));
}

function labsTable() {
  const mb = modelById();
  const maxShare = Math.max(...D.labs.map((l) => l.share_month));
  const cols = [
    { k: "name", t: "Lab", l: 1, f: (l) => `<span class="dot" style="background:${l.color}"></span>${esc(l.name)}` },
    { k: "share_day", t: "Yesterday", f: (l) => pct(l.share_day) },
    { k: "share_week", t: "7 days", f: (l) => pct(l.share_week) },
    { k: "share_month", t: "30 days", f: (l) => `${pct(l.share_month)}<span class="sharebar" style="width:${(60 * l.share_month) / maxShare}px;background:${l.color}"></span>` },
    { k: "chg", t: "Week over week", v: (l) => (l.share_prev_7d == null ? null : l.share_7d - l.share_prev_7d), f: delta },
    { k: "token_share_month", t: "Token share, 30d", f: (l) => pct(l.token_share_month) },
    { k: "ppm", t: "$ per M tokens", v: (l) => (l.tokens_30d ? (l.spend_30d / l.tokens_30d) * 1e6 : null), f: (l) => (l.tokens_30d ? "$" + ((l.spend_30d / l.tokens_30d) * 1e6).toFixed(2) : "–") },
    { k: "spend_30d", t: "Est. spend, 30d", f: (l) => usd(l.spend_30d) },
    { k: "top", t: "Top model", l: 1, v: (l) => (mb[l.top_model] || {}).name || "", f: (l) => `<span class="name">${esc((mb[l.top_model] || {}).name || "–")}</span>` },
  ];
  table($("labs"), "labs", cols, D.labs, (id) => { S.lab = id; $("mix-lab").value = id; labsTable(); mixChart(); });
}

function historyMix(L) {
  const H = D.history, tot = (H.labs[L.id] || {}).spend;
  if (!tot) { mk("mix-chart").clear(); return; }
  const ms = H.models.filter((m) => m.lab === L.id).slice(0, 9);
  const hues = shades(L.color, ms.length);
  const series = ms.map((m, i) => ({ name: m.name, color: hues[i], data: m.spend }));
  const rest = tot.map((v, i) => (v == null ? null : Math.max(0, v - sum(ms.map((m) => m.spend[i] || 0)))));
  if (sum(rest.map((v) => v || 0)) > sum(tot.map((v) => v || 0)) * 0.002) series.push({ name: `Other ${L.name}`, color: "#d4d4d0", data: rest });
  stacked("mix-chart", H.weeks, series, { fmt: usd, xfmt: monthYear, tipfmt: weekOf, gaps: gapRuns(H), gapLabel: "No public spend data" });
}

function mixChart() {
  const lab = S.lab || D.labs[0].id;
  const L = D.labs.find((l) => l.id === lab);
  $("mix-title").textContent = `${L.name} model mix` + (S.range === "history" ? ", spend since 2023" : "");
  if (S.range === "history") return historyMix(L);
  const key = S.metric;
  const ms = D.models.filter((m) => m.lab === lab);
  const recent = (m) => sum(m[key].slice(-7));
  ms.sort((a, b) => recent(b) - recent(a));
  const top = ms.slice(0, 9).filter((m) => recent(m) > 0 || sum(m[key]) > 0);
  const labTotal = L[key];
  const rest = labTotal.map((v, i) => Math.max(0, v - sum(top.map((m) => m[key][i]))));
  const hues = shades(L.color, top.length);
  const series = top.map((m, i) => ({ name: m.name, color: hues[i], data: m[key] }));
  if (sum(rest) > sum(labTotal) * 0.002) series.push({ name: `Other ${L.name}`, color: "#d4d4d0", data: rest });
  const launches = top.filter((m) => m.created && m.created >= D.dates[0]).map((m) => ({ xAxis: m.created, label: { formatter: m.name, color: "#777", fontSize: 10, position: "end" } }));
  if (series.length && launches.length) series[0].markLine = { symbol: "none", silent: true, lineStyle: { color: "#999", type: "dashed", width: 1 }, data: launches };
  stacked("mix-chart", D.dates, series, { top: launches.length ? 34 : 18 });
}

function shades(hex, n) {
  const c = hex.match(/\w\w/g).map((x) => parseInt(x, 16));
  const base = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#17becf", "#bcbd22"];
  return Array.from({ length: n }, (_, i) => {
    if (i === 0) return hex;
    const t = i / (n + 1), mix = (a, b) => Math.round(a + (b - a) * t);
    const tgt = i % 2 ? [255, 255, 255] : [30, 30, 30];
    const blend = c.map((x, j) => mix(x, tgt[j]));
    return i < 4 ? "#" + blend.map((x) => x.toString(16).padStart(2, "0")).join("") : base[i % base.length];
  });
}

const LV = { view: "day", log: true, lab: "", add: [] };

function hsl(hex) {
  const [r, g, b] = hex.match(/\w\w/g).map((x) => parseInt(x, 16) / 255);
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
  if (!d) return [0, 0, l * 100];
  const s = d / (1 - Math.abs(2 * l - 1));
  const h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [(h * 60 + 360) % 360, s * 100, l * 100];
}
// Lines keep their lab's color; a lab's other models get a slightly different shade and a dash.
const DASH = ["solid", [8, 4], [2, 3], [10, 3, 2, 3], [4, 4]];
function labShade(hex, k) {
  if (!k) return hex;
  const [h, s, l] = hsl(hex), step = [0, -10, 10, -18, 16][k] ?? 0;
  return `hsl(${h.toFixed(0)} ${Math.max(s, 25).toFixed(0)}% ${Math.min(80, Math.max(14, l + step)).toFixed(0)}%)`;
}

// Ranks by average daily spend over the last 7 days, not counting release day, so a
// model released this week competes with older launches.
function launchRecent(m) {
  const i0 = D.dates.indexOf(m.created) + 1, d = m.spend.slice(Math.max(i0, D.dates.length - 7));
  return d.length ? sum(d) / d.length : 0;
}
function launched() {
  return D.models.filter((m) => m.created && m.created > D.dates[0] && m.share_month > 0)
    .sort((a, b) => launchRecent(b) - launchRecent(a));
}
function launchTop() { return launched().slice(0, mob() ? 8 : 10); }
function launchModels() {
  const top = launchTop();
  return [...top, ...launched().filter((m) => LV.add.includes(m.id) && !top.includes(m))];
}

function launchOption(forExport) {
  const key = S.metric, cum = LV.view === "cum", lg = LV.log;
  const ms = launchModels();
  const rank = {};
  const series = ms.map((m) => {
    const k = (rank[m.lab] = (rank[m.lab] ?? -1) + 1);
    const color = labShade(labMeta(m.lab).color, k);
    const i0 = D.dates.indexOf(m.created);
    const raw = m[key].slice(Math.max(0, i0));
    let acc = 0;
    const d0 = cum ? 0 : 1;
    const pts = raw.slice(d0).map((v, i) => {
      const d = i + d0, win = raw.slice(Math.max(d0, d - 6), d + 1);
      const y = cum ? (acc += v) : sum(win) / win.length;
      return [d, lg && y <= 0 ? null : y];
    });
    const on = !LV.lab || m.lab === LV.lab;
    return {
      name: m.name, type: "line", symbol: pts.filter((p) => p[1] != null).length === 1 ? "circle" : "none", smooth: 0.2, data: pts, z: on ? 3 : 1,
      lineStyle: { width: on ? (k ? 2 : 2.8) : 1.2, color, opacity: on ? 1 : 0.18, type: DASH[k % DASH.length] },
      itemStyle: { color }, emphasis: { focus: "series", lineStyle: { width: 3.4 } }, blur: { lineStyle: { opacity: 0.12 } },
      endLabel: { show: forExport || !mob(), formatter: m.name, fontSize: forExport ? 14 : 11, color, fontWeight: 600, opacity: on ? 1 : 0.3, distance: 6, textBorderColor: "#fff", textBorderWidth: 3 },
      meta: { lab: m.lab, created: m.created },
    };
  });
  const fs = forExport ? 14 : 11;
  const ys = series.flatMap((x) => x.data.map((p) => p[1])).filter((y) => y > 0);
  const floor = ys.length ? 10 ** Math.floor(Math.log10(Math.min(...ys))) : 1;
  const yName = key === "spend" ? (cum ? "Total spend since release" : "Spend per day") : (cum ? "Total tokens since release" : "Tokens per day");
  return {
    ...base(), animation: !forExport,
    grid: { left: forExport ? 40 : 8, right: forExport ? 210 : mob() ? 12 : 150, top: forExport ? 175 : 30, bottom: forExport ? 90 : mob() ? 122 : 34, containLabel: true },
    legend: mob() && !forExport ? { selectedMode: false, bottom: 0, left: 0, right: 0, itemWidth: 22, itemHeight: 8, itemGap: 8, textStyle: { fontSize: 11 } } : { show: false },
    tooltip: { ...base().tooltip, formatter: (p) => {
      const d = p[0].value[0];
      return `<div style="font-weight:600;margin-bottom:3px">Day ${d} after release</div>` + p.filter((x) => x.value[1] != null).sort((a, b) => b.value[1] - a.value[1]).map((x) => {
        const s = series[x.seriesIndex].meta;
        const on = new Date(day(s.created).getTime() + d * 864e5).toISOString().slice(0, 10);
        return `<div style="display:flex;gap:14px;justify-content:space-between"><span>${x.marker}${esc(x.seriesName)} <span style="color:#999">${esc(short(on))}</span></span><b>${fmtv(x.value[1])}</b></div>`;
      }).join("");
    } },
    xAxis: { type: "value", name: "Days since release", nameLocation: "middle", nameGap: 24, nameTextStyle: { color: "#666", fontSize: fs }, axisLabel: { color: "#888", fontSize: fs, showMaxLabel: false }, splitLine: { show: false }, minInterval: 1, min: 0, max: "dataMax", axisLine: { lineStyle: { color: "#ccc" } } },
    yAxis: { type: lg ? "log" : "value", name: yName, nameTextStyle: { color: "#666", fontSize: fs, align: "left" }, min: lg ? floor : 0, axisLabel: { color: "#888", fontSize: fs, formatter: fmtv }, splitLine: { lineStyle: { color: "#f0efea" } } },
    series,
  };
}

function launchText() {
  const key = S.metric, cum = LV.view === "cum";
  const what = key === "spend" ? "spend" : "tokens";
  const title = cum ? `Launch curves: total ${what} since release` : `Launch curves: daily ${what} after release`;
  const n = launchTop().length, added = launchModels().slice(n).map((m) => m.name);
  const sub = `Top ${n} models on OpenRouter released since ${short(D.dates[0])}, ranked by average daily spend over the last 7 days` +
    (added.length ? `, plus ${added.join(", ")}. ` : ". ") +
    (cum ? "Each line starts on the model's release day." : "Each line starts the day after release, as a 7-day average.") + " Color shows the lab; a lab's second and third models are dashed and dotted.";
  const note = (key === "spend"
    ? "Daily spend is an estimate: tokens priced at OpenRouter list prices, scaled to OpenRouter's reported spend shares for the day where saved, otherwise for 30 days. "
    : "Tokens are input plus output tokens from OpenRouter's daily model activity. ") +
    `Models released before ${short(D.dates[0])}, when this site's daily history starts, are left out.`;
  return { title, sub, note };
}

function launchChart() {
  const t = launchText();
  const sel = $("launch-add"), shown = new Set(launchModels().map((m) => m.id));
  sel.length = 1;
  launched().filter((m) => !shown.has(m.id)).forEach((m) => sel.add(new Option(m.name, m.id)));
  sel.value = "";
  $("launch-clear").hidden = shown.size === launchTop().length;
  if (location.hash.startsWith("#launch-curves")) history.replaceState(null, "", launchHash());
  $("launch-title").textContent = t.title;
  $("launch-sub").textContent = t.sub;
  $("launch-note").textContent = t.note;
  const c = mk("launch-chart");
  c.setOption(launchOption(false), true);
  spreadLabels(c, 16);
}

// Shift end labels up or down so names that end near each other don't overlap.
function spreadLabels(c, h) {
  const opt = c.getOption();
  const labs = opt.series.map((s, i) => {
    const pts = s.data.filter((p) => p[1] != null);
    if (!pts.length || !s.endLabel.show) return null;
    const [x, y] = c.convertToPixel({ seriesIndex: i }, pts[pts.length - 1]);
    return { i, x, y, w: 8 + s.name.length * h * 0.45, dy: 0 };
  }).filter(Boolean).sort((a, b) => a.y - b.y);
  const placed = [];
  for (const l of labs) {
    for (const p of placed) {
      const xo = l.x < p.x + p.w && p.x < l.x + l.w;
      if (xo && l.y + l.dy < p.y + p.dy + h) l.dy = p.y + p.dy + h - l.y;
    }
    placed.push(l);
  }
  if (labs.some((l) => l.dy)) c.setOption({ series: opt.series.map((_, i) => ({ endLabel: { offset: [0, (labs.find((l) => l.i === i) || {}).dy || 0] } })) });
}

function launchPng() {
  const W = 1600, H = 900, t = launchText();
  const el = document.createElement("div");
  el.style.cssText = `position:fixed;left:-${W + 100}px;top:0;width:${W}px;height:${H}px`;
  document.body.appendChild(el);
  const c = echarts.init(el, null, { renderer: "canvas", width: W, height: H });
  const thru = D.dates[D.dates.length - 1];
  c.setOption({
    ...launchOption(true), backgroundColor: "#fff",
    title: [
      { text: t.title, left: 40, top: 30, textStyle: { fontSize: 32, fontWeight: 650, color: "#1d1d1f" } },
      { text: t.sub, left: 40, top: 80, textStyle: { fontSize: 16, lineHeight: 22, fontWeight: 400, color: "#6b6b70", width: W - 80, overflow: "break" } },
      { text: `${t.note} Data through ${short(thru)}, ${thru.slice(0, 4)}. Source: OpenRouter public rankings, via ${location.host}.`, left: 40, top: H - 52, textStyle: { fontSize: 13, lineHeight: 18, fontWeight: 400, color: "#8a8a90", width: W - 80, overflow: "break" } },
    ],
  });
  spreadLabels(c, 20);
  const a = document.createElement("a");
  a.href = c.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#fff" });
  a.download = `launch-curves-${S.metric}-${LV.view}-${thru}.png`;
  document.body.appendChild(a); a.click(); a.remove();
  c.dispose(); el.remove();
}

function launchHash() {
  const q = new URLSearchParams({ metric: S.metric, view: LV.view, log: LV.log ? "1" : "0" });
  if (LV.lab) q.set("lab", LV.lab);
  if (LV.add.length) q.set("add", LV.add.join(","));
  return "#launch-curves?" + q.toString();
}

function launchFromHash() {
  const h = location.hash;
  if (!h.startsWith("#launch-curves")) return;
  const q = new URLSearchParams(h.split("?")[1] || "");
  if (q.get("view") === "cum") LV.view = "cum";
  if (q.get("log") === "0") LV.log = false;
  if (q.get("lab") && D.lab_meta[q.get("lab")]) LV.lab = q.get("lab");
  if (q.get("metric") === "tokens") S.metric = "tokens";
  const ids = new Set(D.models.map((m) => m.id));
  LV.add = (q.get("add") || "").split(",").filter((id) => ids.has(id));
  const pick = (ctl, v) => document.querySelectorAll(`.seg[data-ctl="${ctl}"] button`).forEach((b) => b.classList.toggle("on", b.dataset.v === v));
  pick("launchview", LV.view); pick("metric", S.metric);
  $("logy").checked = LV.log;
}

function wireLaunch() {
  const sel = $("launch-lab");
  D.labs.filter((l) => l.id !== "other").forEach((l) => sel.add(new Option(l.name, l.id)));
  launchFromHash();
  sel.value = LV.lab;
  sel.onchange = () => { LV.lab = sel.value; launchChart(); };
  $("launch-add").onchange = (e) => { if (e.target.value) { LV.add.push(e.target.value); launchChart(); } };
  $("launch-clear").onclick = () => { LV.add = []; launchChart(); };
  $("logy").onchange = () => { LV.log = $("logy").checked; launchChart(); };
  $("launch-png").onclick = launchPng;
  $("launch-link").onclick = () => {
    const url = location.origin + location.pathname + launchHash();
    history.replaceState(null, "", launchHash());
    const done = () => { $("launch-link").textContent = "Link copied"; setTimeout(() => ($("launch-link").textContent = "Copy link"), 1600); };
    if (navigator.clipboard) navigator.clipboard.writeText(url).then(done, () => window.prompt("Copy this link", url));
    else window.prompt("Copy this link", url);
  };
  if (location.hash.startsWith("#launch-curves")) setTimeout(() => $("launch-curves").scrollIntoView(), 0);
}

function taskChart() {
  const T = D.tasks[S.metric === "spend" ? "spend" : "tokens"];
  const tasks = T.tasks.slice().sort((a, b) => b.share_of_total - a.share_of_total).slice(0, 18).reverse();
  const ids = D.labs.map((l) => l.id).filter((id) => id !== "other" && tasks.some((t) => (t.labs[id] || 0) > 0.002));
  ids.push("other");
  const nice = (t) => t.replace(/^\w+:/, "").replace(/_/g, " ");
  mk("task-chart").setOption({
    ...base(), legend: { ...legend(), ...(mob() ? {} : { orient: "horizontal", top: 0, right: "auto", left: 0, bottom: "auto" }) },
    grid: { left: 8, right: 14, top: mob() ? 10 : 30, bottom: mob() ? 50 : 10, containLabel: true },
    tooltip: { ...base().tooltip, trigger: "axis", axisPointer: { type: "shadow" }, formatter: (p) => { const t = tasks[p[0].dataIndex]; return `<b>${esc(nice(t.tag))}</b> <span style="color:#888">${pct(t.share_of_total)} of all ${S.metric === "spend" ? "spend" : "tokens"}</span><br>` + p.filter((x) => x.value > 0).sort((a, b) => b.value - a.value).map((x) => `${x.marker}${esc(x.seriesName)} <b>${x.value.toFixed(1)}%</b>`).join("<br>") + `<br><span style="color:#888">Top model: ${esc(t.top[0] ? (modelById()[t.top[0].model] || { name: t.top[0].model }).name : "–")}</span>`; } },
    xAxis: { type: "value", max: 100, axisLabel: { formatter: "{value}%", color: "#888" }, splitLine: { lineStyle: { color: "#f0efea" } } },
    yAxis: { type: "category", data: tasks.map((t) => `${nice(t.tag)}  ${pct(t.share_of_total, 0)}`), axisLabel: { color: "#444", fontSize: 11.5 }, axisTick: { show: false }, axisLine: { show: false } },
    series: ids.map((id) => ({ name: labMeta(id).name, type: "bar", stack: "t", barWidth: "68%", itemStyle: { color: labMeta(id).color }, emphasis: { focus: "series" }, data: tasks.map((t) => +(100 * (t.labs[id] || 0)).toFixed(2)) })),
  }, true);
  $("task-title").textContent = (S.metric === "spend" ? "Spend" : "Token") + " share by task";
  $("task-note").textContent = `Last ${T.window_days} days. Each bar splits one task's ${S.metric === "spend" ? "spend" : "tokens"} across labs (OpenRouter's top 10 models per task; the rest is in Other). Percent after the name is the task's share of all ${S.metric === "spend" ? "spend" : "tokens"}.`;
}

function spark(arr, color) {
  const n = arr.length, mx = Math.max(...arr, 1e-9), w = 70, h = 18;
  if (!n) return "";
  const pts = arr.map((v, i) => `${((i / Math.max(1, n - 1)) * w).toFixed(1)},${(h - (v / mx) * (h - 2) - 1).toFixed(1)}`).join(" ");
  return `<svg class="spark" width="${w}" height="${h}"><polyline fill="none" stroke="${color}" stroke-width="1.3" points="${pts}"/></svg>`;
}

function modelsTable() {
  const q = $("q").value.trim().toLowerCase(), lab = $("model-lab").value;
  let rows = D.models.filter((m) => (!lab || m.lab === lab) && (!q || m.name.toLowerCase().includes(q) || m.id.toLowerCase().includes(q)));
  const total = rows.length;
  if (!q && !lab && !S.all) rows = rows.slice(0, 50);
  const cols = [
    { k: "name", t: "Model", l: 1, f: (m) => `<span class="dot" style="background:${labMeta(m.lab).color}"></span><span class="name" title="${esc(m.id)}">${esc(m.name)}</span>` },
    { k: "author", t: "Maker", l: 1, f: (m) => esc(m.lab === "other" ? m.author : labMeta(m.lab).name) },
    { k: "created", t: "Released", l: 1, f: (m) => (m.created ? esc(m.created) : "–") },
    { k: "share_day", t: "Yesterday", f: (m) => pct(m.share_day, 2) },
    { k: "share_week", t: "7 days", f: (m) => pct(m.share_week, 2) },
    { k: "share_month", t: "30 days", f: (m) => pct(m.share_month, 2) },
    { k: "trend", t: "Daily spend", v: (m) => sum(m.spend.slice(-7)), f: (m) => spark(m.spend, labMeta(m.lab).color) },
    { k: "tokens_month", t: "Tokens, 30d", f: (m) => tok(m.tokens_month) },
    { k: "price_in", t: "$/M in", f: (m) => (m.price_in ? "$" + m.price_in.toFixed(2) : "–") },
    { k: "price_out", t: "$/M out", f: (m) => (m.price_out ? "$" + m.price_out.toFixed(2) : "–") },
  ];
  table($("models"), "models", cols, rows);
  $("models-count").textContent = rows.length < total ? `Top ${rows.length} of ${total} models by 30-day spend.` : `${total} models`;
  $("more").hidden = !!(q || lab) || total <= 50;
  $("more").textContent = S.all ? "Show top 50" : `Show all ${total}`;
}

function appsTable() {
  const cols = [
    { k: "title", t: "App", l: 1, f: (a) => (a.url ? `<a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a>` : esc(a.title)) },
    { k: "tokens", t: "Tokens", f: (a) => tok(a.tokens) },
    { k: "requests", t: "Requests", f: (a) => tok(a.requests) },
    { k: "cat", t: "Category", l: 1, v: (a) => a.categories.join(", "), f: (a) => `<span class="mute name cat">${esc(a.categories.join(", ").replace(/-/g, " "))}</span>` },
  ];
  S.sort.apps = S.sort.apps || "tokens"; S.dir.apps = S.dir.apps || -1;
  table($("apps"), "apps", cols, D.apps.map((a, i) => ({ ...a, id: i })));
}

function ocChart() {
  const oc = D.open_closed;
  if (!oc.length) return;
  const xs = oc.map((w) => w.x);
  const keep = S.mode; S.mode = "share";
  stacked("oc-chart", xs, [
    { name: "Closed", color: "#3d3d42", data: oc.map((w) => w.ys.closed || 0) },
    { name: "Open", color: "#7fb069", data: oc.map((w) => w.ys.open || 0) },
  ], { fmt: tok });
  S.mode = keep;
}

function mtdTable() {
  const last = D.dates[D.dates.length - 1];
  const from = D.dates.findIndex((d) => d.slice(0, 7) === last.slice(0, 7));
  const days = D.dates.length - from;
  const rows = D.labs.map((l) => ({ ...l, mtd: sum(l.spend.slice(from)) })).filter((l) => l.mtd > 0)
    .sort((a, b) => (a.id === "other") - (b.id === "other") || b.mtd - a.mtd);
  const tot = sum(rows.map((l) => l.mtd));
  const month = day(last).toLocaleDateString("en-US", { month: "long", timeZone: "UTC" });
  $("mtd-title").textContent = `${month} spend to date`;
  $("mtd-sub").textContent = `${short(D.dates[from])}–${short(last)} (${days} complete UTC days). List-price estimates scaled to OpenRouter's reported spend shares, without bring-your-own-key spend.`;
  const tr = (l, name) => `<tr><td class="l">${name}</td><td>${usd(l.mtd)}</td><td>${pct(l.mtd / tot)}</td><td>${usd(l.mtd / days)}</td></tr>`;
  $("mtd").innerHTML = `<thead><tr><th class="l">Company</th><th>Est. spend</th><th>Share</th><th>Per day</th></tr></thead>` +
    `<tbody>${rows.map((l) => tr(l, `<span class="dot" style="background:${l.color}"></span>${esc(l.name)}`)).join("")}</tbody>` +
    `<tfoot>${tr({ mtd: tot }, "<b>Total</b>")}</tfoot>`;
}
const MM = { log: false };
const MM_BASIS = { reported: "Reported by OpenRouter", interpolated: "Missing week averaged from neighbours", estimated: "Estimated from tokens", site: "This site's estimate" };
const basisText = (b) => (b ? b.split("+").map((k) => MM_BASIS[k] || k).join(" + ") : "No per-model data");

function runsOf(xs, test) {
  const runs = [];
  xs.forEach((x, i) => {
    if (!test(x)) return;
    const last = runs[runs.length - 1];
    if (last && last[1] === i - 1) last[1] = i; else runs.push([i, i]);
  });
  return runs;
}

function mmChart() {
  const M = D.model_monthly;
  if (!M || !M.months.length) { $("mm-note").textContent = "No monthly data yet."; return; }
  const xs = M.months.map((m) => m + "-01"), n = xs.length;
  const recent = (m) => sum(m.spend.slice(-12).map((v) => v || 0));
  const byRecent = [...M.models].sort((a, b) => recent(b) - recent(a));
  const on = new Set(byRecent.slice(0, mob() ? 6 : 10).map((m) => m.name));
  const rank = {};
  const series = M.models.map((m) => {
    const k = (rank[m.lab] = (rank[m.lab] ?? -1) + 1);
    const color = labShade(labMeta(m.lab).color, k % 5);
    return {
      name: m.name, type: "line", symbol: "circle", symbolSize: 4, smooth: 0.15, connectNulls: false,
      data: m.spend.map((v) => (v == null || (MM.log && v <= 0) ? null : v)),
      lineStyle: { width: 2, color, type: DASH[k % DASH.length] }, itemStyle: { color }, emphasis: { focus: "series" },
    };
  });
  const band = (i0, i1) => [{ xAxis: xs[Math.max(0, i0 - 1)] }, { xAxis: xs[Math.min(n - 1, i1 + 1)] }];
  const gaps = runsOf(M.basis, (b) => !b), est = runsOf(M.basis, (b) => b === "estimated");
  series.push({
    name: "", type: "line", data: [], silent: true,
    markArea: { silent: true, label: { color: "#999", fontSize: 11, position: "insideTop" }, data: [
      ...gaps.map(([a, b]) => { const [p, q] = band(a, b); return [{ ...p, name: mob() ? "" : "No data", itemStyle: { color: "rgba(0,0,0,0.05)" } }, q]; }),
      ...est.map(([a, b]) => [{ xAxis: xs[a], name: b - a >= 3 ? "Estimated" : "", itemStyle: { color: "rgba(0,0,0,0.02)" } }, { xAxis: xs[b] }]),
    ] },
  });
  const lg = legend();
  const c = mk("mm-chart");
  c.setOption({
    ...base(),
    // Phones get a wrapping legend of the 12 largest recent models instead of a paged strip that clips names.
    legend: { ...lg, ...(mob() ? { type: "plain", textStyle: { ...lg.textStyle, width: 92, overflow: "truncate", ellipsis: "…" } } : {}),
      data: mob() ? byRecent.slice(0, 12).map((m) => m.name) : M.models.map((m) => m.name), selected: Object.fromEntries(M.models.map((m) => [m.name, on.has(m.name)])) },
    grid: { ...base().grid, top: 24, right: mob() ? 24 : 200, bottom: mob() ? 120 : 28 },
    tooltip: { ...base().tooltip, formatter: (p) => {
      const i = p[0].dataIndex, rows = p.filter((x) => x.seriesName && x.value != null).sort((a, b) => b.value - a.value);
      return `<div style="font-weight:600">${esc(monthYear(xs[i]))}</div><div style="color:#888;margin-bottom:3px">${esc(basisText(M.basis[i]))}</div>` +
        (rows.length ? rows.slice(0, 14).map((x) => `<div style="display:flex;gap:14px;justify-content:space-between"><span>${x.marker}${esc(x.seriesName)}</span><b>${usd(x.value)}</b></div>`).join("") : `<span style="color:#888">No spend for the models shown</span>`);
    } },
    xAxis: { type: "category", boundaryGap: false, data: xs, axisLabel: { formatter: monthYear, color: "#888", hideOverlap: true }, axisLine: { lineStyle: { color: "#ddd" } }, axisTick: { show: false } },
    yAxis: { type: MM.log ? "log" : "value", splitLine: { lineStyle: { color: "#f0efea" } }, axisLabel: { color: "#888", formatter: usd } },
    series,
  }, true);
  const span = (k) => { const r = runsOf(M.basis, (b) => (b || "").split("+").includes(k)); return r.length ? [xs[r[0][0]], xs[r[r.length - 1][1]]] : null; };
  const rep = span("reported"), es = span("estimated"), si = span("site");
  const rng = ([a, b]) => (a === b ? monthYear(a) : `${monthYear(a)}–${monthYear(b)}`);
  $("mm-note").textContent = "Estimated spend per model in each complete calendar month, without bring-your-own-key spend. " +
    (rep ? `${rng(rep)}: spend OpenRouter reported. ` : "") +
    (es ? `${rng(es)}: each model's weekly tokens times its lab's estimated $/token (lab totals matched to OpenRouter's published closed-model spend shares), so a lab's models all get the same rate, and only models in OpenRouter's weekly top list appear. ` : "") +
    (si ? `${si[0] === si[1] ? monthYear(si[0]) : "From " + monthYear(si[0])}: this site's list-price estimates scaled to OpenRouter's reported spend shares. ` : "") +
    (gaps.length ? "Shaded months have no per-model data. " : "") +
    `Shows models that were in some month's top 5; the ${on.size} largest of the last 12 months are on. ${mob() ? "Tap the legend to add others from the top 12; a wider screen lists all models." : "Click the legend to add others."}`;
}
function summary() {
  const ls = D.labs.filter((l) => l.id !== "other").slice(0, 4);
  const lead = ls[0];
  const ppm = (l) => (l.tokens_30d ? (l.spend_30d / l.tokens_30d) * 1e6 : 0);
  const tot = sum(D.labs.map((l) => l.spend_30d));
  $("summary").innerHTML = `Last 30 days: ${ls.map((l) => `<b>${esc(l.name)} ${pct(l.share_month)}</b>`).join(", ")} of spend on OpenRouter, about ${usd(tot)} in total at list prices. ` +
    `${esc(lead.name)} gets that share from ${pct(lead.token_share_month)} of tokens, at $${ppm(lead).toFixed(2)} per million.`;
  $("updated").textContent = "Updated " + new Date(D.fetched_at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
}

const TS = { log: false };
function tsChart() {
  const R = D.trailing_total;
  if (!R || !R.dates.length) { $("ts-note").textContent = "No spend data yet."; return; }
  // The archive's first few days carry only a few dollars, so start once a week passes $1K.
  const i0 = Math.max(0, R.spend.findIndex((v) => v >= 1000));
  const T = { dates: R.dates.slice(i0), spend: R.spend.slice(i0), basis: R.basis.slice(i0) };
  const xs = T.dates;
  let last = xs.length - 1;
  while (last > 0 && T.spend[last] == null) last--;
  const start = (i) => short(new Date(day(xs[i]) - 6 * 864e5).toISOString().slice(0, 10));
  const est = runsOf(T.basis, (b) => (b || "").split("+").includes("estimated")).filter(([a, b]) => b - a >= 60);
  const c = mk("ts-chart");
  c.setOption({
    ...base(),
    legend: { show: false },
    grid: { ...base().grid, top: 24, right: mob() ? 28 : 40, bottom: 28 },
    tooltip: { ...base().tooltip, formatter: (p) => {
      const i = p[0].dataIndex;
      return `<div style="font-weight:600">7 days to ${esc(short(xs[i]))}, ${xs[i].slice(0, 4)}</div>` +
        (T.spend[i] == null ? `<span style="color:#888">No spend data for these 7 days</span>` : `<div style="color:#888;margin-bottom:3px">${esc(basisText(T.basis[i]))}</div><b>${usd(T.spend[i])}</b>`);
    } },
    xAxis: { type: "category", boundaryGap: false, data: xs, axisLabel: { formatter: monthYear, color: "#888", hideOverlap: true }, axisLine: { lineStyle: { color: "#ddd" } }, axisTick: { show: false } },
    yAxis: { type: TS.log ? "log" : "value", splitLine: { lineStyle: { color: "#f0efea" } }, axisLabel: { color: "#888", formatter: usd } },
    series: [{
      name: "Trailing 7-day spend", type: "line", symbol: "none", smooth: 0, sampling: "lttb",
      data: T.spend.map((v) => (v == null || (TS.log && v <= 0) ? null : v)), connectNulls: false,
      lineStyle: { width: 2, color: "#222" }, itemStyle: { color: "#222" },
      markArea: { silent: true, label: { color: "#999", fontSize: 11, position: "insideTop" },
        data: est.map(([a, b]) => [{ xAxis: xs[a], name: "Estimated", itemStyle: { color: "rgba(0,0,0,0.04)" } }, { xAxis: xs[b] }]) },
    }],
  }, true);
  const span = (k) => { const r = runsOf(T.basis, (b) => (b || "").split("+").includes(k)); return r.length ? [xs[r[0][0]], xs[r[r.length - 1][1]]] : null; };
  const rng = (r) => `${monthYear(r[0])}–${monthYear(r[1])}`;
  const rep = span("reported"), es = est.length ? [xs[est[0][0]], xs[est[est.length - 1][1]]] : null, si = span("site");
  $("ts-note").textContent = `Estimated OpenRouter spend across all labs over the 7 days to each date, without bring-your-own-key spend; ${start(last)}–${short(xs[last])}: ${usd(T.spend[last])}. ` +
    (rep ? `${rng(rep)}: spend OpenRouter reported. ` : "") +
    (es ? `Shaded ${rng(es)}: estimated from each lab's weekly tokens times its estimated $/token, so the level is less certain. ` : "") +
    (si ? `From ${short(si[0])}, ${si[0].slice(0, 4)}: this site's list-price estimates scaled to OpenRouter's reported spend shares. ` : "") +
    "Before this site's own data, weekly totals are spread evenly over their 7 days, so the line only shows week-to-week changes.";
}

const LM_LABS = ["openai", "anthropic", "google"];
function lmTable() {
  const M = D.lab_monthly || [];
  if (!M.length) { $("lm-note").textContent = "No monthly spend yet."; return; }
  const name = (id) => (D.lab_meta[id] || {}).name || id;
  const color = (id) => (D.lab_meta[id] || {}).color || "#999";
  const label = (m) => {
    const d = day(m.month + "-01"), mon = d.toLocaleDateString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
    const full = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate();
    return m.days < full ? `${mon} <span class="muted">(1–${m.days}, to date)</span>` : mon;
  };
  const rows = M.slice().reverse().map((m) =>
    `<tr><td class="l">${label(m)}</td>${LM_LABS.map((k) => `<td>${usd(m.labs[k] || 0)}</td>`).join("")}<td class="l muted">${esc(basisText(m.basis))}</td></tr>`);
  $("lm").innerHTML = `<thead><tr><th class="l">Month</th>${LM_LABS.map((k) => `<th><span class="dot" style="background:${color(k)}"></span>${esc(name(k))}</th>`).join("")}<th class="l">Basis</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  $("lm-note").textContent = "List-price estimates without bring-your-own-key spend, on the same basis as the monthly download and the trailing spend chart above. The current month runs through the last complete UTC day.";
}

function renderAll() { mainChart(); labsTable(); mixChart(); launchChart(); taskChart(); modelsTable(); appsTable(); ocChart(); mtdTable(); mmChart(); tsChart(); lmTable(); }

function wire() {
  document.querySelectorAll(".seg").forEach((seg) => seg.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b || b.disabled) return;
    seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    if (seg.dataset.ctl === "launchview") { LV.view = b.dataset.v; launchChart(); return; }
    if (seg.dataset.ctl === "mmscale") { MM.log = b.dataset.v === "log"; mmChart(); return; }
    if (seg.dataset.ctl === "tsscale") { TS.log = b.dataset.v === "log"; tsChart(); return; }
    S[seg.dataset.ctl] = b.dataset.v;
    if (seg.dataset.ctl === "range") mixChart();
    if (seg.dataset.ctl === "metric") { mixChart(); launchChart(); taskChart(); }
    if (seg.dataset.ctl === "mode") mixChart();
    mainChart();
  }));
  const sel = $("mix-lab"), ml = $("model-lab");
  D.labs.forEach((l) => { sel.add(new Option(l.name, l.id)); ml.add(new Option(l.name, l.id)); });
  sel.value = S.lab = D.labs[0].id;
  sel.onchange = () => { S.lab = sel.value; labsTable(); mixChart(); };
  wireLaunch();
  $("more").onclick = () => { S.all = !S.all; modelsTable(); };
  $("q").oninput = modelsTable; ml.onchange = modelsTable;
  let t; window.addEventListener("resize", () => { clearTimeout(t); t = setTimeout(() => { Object.values(charts).forEach((c) => c.resize()); renderAll(); }, 150); });
}

fetch("/api/data").then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }).then((d) => {
  D = d; summary(); wire(); renderAll();
}).catch((e) => { $("summary").textContent = "Couldn't load data (" + e.message + "). The collector may still be running its first fetch; try again in a minute."; });
})();
