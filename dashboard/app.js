/* Kalshi Strategy Lab dashboard. Reads data/results.json produced by kalshi_bt.run_backtest. */
(() => {
  "use strict";

  const state = { data: null, period: "all", fee: "net", strat: null, cal: "24h", sweep: "is",
                  sort: { key: "roi", dir: -1 }, tsort: { key: "entry_ts", dir: -1 }, page: 0, filtered: [] };
  const charts = {};
  const PAGE = 50;

  // ------------------------------------------------------------- helpers
  const $ = (s) => document.querySelector(s);
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  function el(tag, attrs = {}, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "style") n.setAttribute("style", v);
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return n;
  }
  const fmtUsd = (v, d = 0) => v == null || isNaN(v) ? "–" : (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  const fmtSignedUsd = (v, d = 0) => v == null ? "–" : (v > 0 ? "+" : "") + fmtUsd(v, d);
  const fmtPct = (v, d = 1) => v == null || isNaN(v) ? "–" : (v * 100).toFixed(d) + "%";
  const fmtSignedPct = (v, d = 1) => v == null || isNaN(v) ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%";
  const fmtNum = (v, d = 0) => v == null || isNaN(v) ? "–" : Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  const fmtDate = (ts) => new Date(ts * 1000).toISOString().slice(0, 10);
  const fmtDateTime = (ts) => new Date(ts * 1000).toISOString().slice(0, 16).replace("T", " ");
  const cls = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
  const colorOf = (key) => css(`--series-${state.data.strategies.findIndex((s) => s.key === key) % 8 + 1}`);
  const stratByKey = (k) => state.data.strategies.find((s) => s.key === k);
  const M = (s, period = state.period, fee = state.fee) => (s.metrics[period] || {})[fee] || { n: 0 };

  function verdict(m) {
    if (!m || !m.n) return { text: "No trades", tone: "" };
    const [lo, hi] = m.roi_ci || [];
    if (m.n < 30) return { text: "Too few trades to judge", tone: "" };
    if (lo != null && lo > 0) return { text: "Edge: CI above zero", tone: "up" };
    if (hi != null && hi < 0) return { text: "Loses money: CI below zero", tone: "down" };
    return { text: "Inconclusive: CI spans zero", tone: "" };
  }

  // -------------------------------------------------------- chart theme
  function baseOpt() {
    const ink2 = css("--text-secondary"), grid = css("--grid"), axis = css("--axis");
    return {
      backgroundColor: "transparent",
      textStyle: { fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif', color: ink2 },
      grid: { left: 56, right: 18, top: 28, bottom: 36, containLabel: false },
      tooltip: {
        backgroundColor: css("--surface-1"), borderColor: css("--border"), textStyle: { color: css("--text-primary"), fontSize: 12 },
        extraCssText: "box-shadow:0 4px 18px rgba(0,0,0,.15);border-radius:8px;",
      },
      xAxis: { axisLine: { lineStyle: { color: axis } }, axisTick: { show: false }, axisLabel: { color: ink2 }, splitLine: { show: false } },
      yAxis: { axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: ink2 }, splitLine: { lineStyle: { color: grid } } },
      animationDuration: 400,
    };
  }
  function chart(id) {
    const node = document.getElementById(id);
    if (!node) return null;
    if (charts[id]) return charts[id];
    charts[id] = echarts.init(node, null, { renderer: "svg" });
    return charts[id];
  }
  function draw(id, opt) {
    const c = chart(id);
    if (!c) return;
    const b = baseOpt();
    const merged = { ...b, ...opt,
      xAxis: Array.isArray(opt.xAxis) ? opt.xAxis : { ...b.xAxis, ...(opt.xAxis || {}) },
      yAxis: Array.isArray(opt.yAxis) ? opt.yAxis : { ...b.yAxis, ...(opt.yAxis || {}) },
      tooltip: { ...b.tooltip, ...(opt.tooltip || {}) },
      grid: { ...b.grid, ...(opt.grid || {}) } };
    c.setOption(merged, true);
  }
  const tipRow = (color, label, value) =>
    `<div style="display:flex;gap:8px;align-items:center;justify-content:space-between;min-width:180px">` +
    `<span style="display:flex;gap:6px;align-items:center"><span style="width:12px;height:2px;background:${color};display:inline-block"></span>` +
    `<span style="color:${css("--text-secondary")}">${esc(label)}</span></span><b>${esc(value)}</b></div>`;
  const legendOpt = () => ({ type: "plain", top: 0, left: 0, icon: "roundRect", itemWidth: 14, itemHeight: 3,
                             textStyle: { color: css("--text-secondary"), fontSize: 12 } });

  // -------------------------------------------------------------- boot
  async function boot() {
    initTheme();
    try {
      const r = await fetch("data/results.json", { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      state.data = await r.json();
    } catch (e) {
      document.querySelectorAll(".tab-panel, .tabs, .controls").forEach((n) => (n.hidden = true));
      $("#empty").hidden = false;
      return;
    }
    if (!state.data.strategies?.length) { $("#empty").hidden = false; return; }
    state.strat = state.data.strategies[0].key;
    wire();
    renderStatic();
    renderAll();
    window.addEventListener("resize", () => Object.values(charts).forEach((c) => c.resize()));
  }

  function initTheme() {
    const saved = localStorage.getItem("kbt-theme");
    if (saved) document.documentElement.dataset.theme = saved;
    $("#theme-btn").addEventListener("click", () => {
      const dark = document.documentElement.dataset.theme
        ? document.documentElement.dataset.theme === "dark"
        : matchMedia("(prefers-color-scheme: dark)").matches;
      document.documentElement.dataset.theme = dark ? "light" : "dark";
      localStorage.setItem("kbt-theme", document.documentElement.dataset.theme);
      if (state.data) renderAll();
    });
  }

  function seg(id, key, after) {
    const root = $(id);
    root.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      root.querySelectorAll("button").forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-checked", x === b); });
      state[key] = b.dataset.v;
      after();
    });
  }

  function wire() {
    document.querySelector(".tabs").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-tab]");
      if (!b) return;
      showTab(b.dataset.tab);
    });
    seg("#period-seg", "period", renderAll);
    seg("#fee-seg", "fee", renderAll);
    seg("#cal-seg", "cal", renderEfficiency);
    seg("#sweep-seg", "sweep", renderRobustness);
    const sel = $("#strat-select"), fs = $("#f-strat");
    for (const s of state.data.strategies) {
      sel.append(el("option", { value: s.key }, s.name));
      fs.append(el("option", { value: s.key }, s.name));
    }
    sel.addEventListener("change", () => { state.strat = sel.value; renderStrategy(); });
    const cats = [...new Set(state.data.trades.map((t) => t.category))].sort();
    for (const c of cats) $("#f-cat").append(el("option", { value: c }, c));
    ["#f-strat", "#f-cat", "#f-side", "#f-out", "#f-from", "#f-to"].forEach((s) => $(s).addEventListener("change", () => { state.page = 0; renderTrades(); }));
    let t; $("#f-q").addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => { state.page = 0; renderTrades(); }, 150); });
    $("#t-prev").addEventListener("click", () => { state.page--; renderTradeTable(); });
    $("#t-next").addEventListener("click", () => { state.page++; renderTradeTable(); });
    $("#f-csv").addEventListener("click", exportCsv);
    const hash = location.hash.slice(1);
    if (hash) showTab(hash);
  }

  function showTab(name) {
    const b = document.querySelector(`.tabs button[data-tab="${CSS.escape(name)}"]`);
    if (!b) return;
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("on", p.id === "tab-" + name));
    history.replaceState(null, "", "#" + name);
    requestAnimationFrame(() => Object.values(charts).forEach((c) => c.resize()));
  }

  function renderAll() {
    renderOverview();
    renderStrategy();
    renderEfficiency();
    renderRobustness();
    renderTrades();
  }

  // ------------------------------------------------------ static pieces
  function renderStatic() {
    const d = state.data.data;
    $("#subtitle").textContent =
      `${fmtNum(d.markets)} settled markets · ${fmtNum(d.events)} events · ${fmtNum(d.series)} series · ` +
      `closing ${fmtDate(d.first_close)} → ${fmtDate(d.last_close)}`;
    const fetched = d.fetch?.fetched_at ? `Data fetched ${d.fetch.fetched_at.slice(0, 16).replace("T", " ")} UTC · ` : "";
    $("#footer").textContent = `${fetched}Results generated ${state.data.generated_at.slice(0, 16).replace("T", " ")} UTC · Research tool, not investment advice.`;

    const a = $("#method-assumptions");
    a.replaceChildren(el("h2", {}, "Assumptions and limitations"),
      el("ul", {}, state.data.assumptions.map((x) => el("li", {}, x))),
      el("h3", {}, "Fee model"),
      el("p", {}, "Taker fee per order = ceil(0.07 × contracts × P × (1 − P)) to the cent; maker fee uses 0.0175. A 100-contract taker order at 50¢ costs $1.75, the most expensive point on the curve. Holding to settlement avoids an exit fee, which is part of why settle-and-hold strategies look better after fees."),
      el("h3", {}, "Sample split"),
      el("p", {}, `Markets closing before ${fmtDate(state.data.config.split_ts)} are in-sample (${fmtNum(d.is_markets)} markets); later ones are out-of-sample (${fmtNum(d.oos_markets)}). Parameters were fixed before looking at the out-of-sample period, except for the sweep, which picks its cell on in-sample data only.`));

    const research = [
      ["Favourite-longshot bias", "Across betting and prediction markets, contracts priced as longshots win less often than their price implies, and favourites win more often. Studies of Kalshi trade data report the same pattern, with low-priced contracts losing most of their stake on average.", "https://www.ifo.de/en/cesifo/publications/2025/working-paper/makers-and-takers-economics-kalshi-prediction-market"],
      ["Takers vs. makers", "Research on Kalshi finds that takers lose on average after fees, while liquidity providers earn the spread. That motivates testing a passive spread-capture strategy alongside taker strategies.", "https://cepr.org/voxeu/columns/economics-kalshi-prediction-market"],
      ["Near-expiry convergence", "As resolution approaches, prices should converge to 0 or 100. If near-certain outcomes still trade at 90–97¢, buying them is a high-win-rate, low-payoff bet whose edge is easily erased by fees and rare upsets."],
      ["Momentum and mean reversion", "Event markets update on news. If traders under-react, moves continue (momentum); if they over-react, moves reverse (mean reversion). Which one dominates is an empirical question that differs by market type."],
      ["Fees", "Kalshi's fee peaks at 50¢ and shrinks toward the extremes, so it bites hardest on mid-priced, frequently traded strategies.", "https://kalshi.com/docs/kalshi-fee-schedule.pdf"],
    ];
    $("#method-research").replaceChildren(el("h2", {}, "Research behind the strategies"),
      ...research.map(([h, p, url]) => el("div", {}, el("h3", {}, h), el("p", {}, p, url ? [" ", el("a", { href: url, target: "_blank", rel: "noopener" }, "Source ↗")] : []))));

    $("#method-strats").replaceChildren(el("h2", {}, "Strategy definitions"),
      el("div", { class: "table-wrap" }, el("table", { class: "data" },
        el("thead", {}, el("tr", {}, ["Strategy", "Family", "Rule", "Parameters"].map((h) => el("th", {}, h)))),
        el("tbody", {}, state.data.strategies.map((s) => el("tr", {},
          el("td", {}, el("span", { class: "swatch", style: `background:${colorOf(s.key)}` }), s.name),
          el("td", {}, s.family),
          el("td", { style: "white-space:normal;min-width:320px" }, s.description),
          el("td", { style: "white-space:normal" }, Object.entries(s.params).map(([k, v]) => el("span", { class: "pill", style: "margin:2px" }, `${k}=${v}`)))))))));
  }

  // ----------------------------------------------------------- overview
  function renderOverview() {
    const S = state.data.strategies;
    const d = state.data.data;
    const periodLabel = { all: "full sample", is: "in-sample", oos: "out-of-sample" }[state.period];
    const best = [...S].filter((s) => M(s).n >= 30).sort((a, b) => M(b).roi - M(a).roi)[0];
    const totalTrades = S.reduce((a, s) => a + (M(s).n || 0), 0);
    const totalFees = S.reduce((a, s) => a + (M(s, state.period, "net").fees || 0), 0);
    const nEdge = S.filter((s) => verdict(M(s)).tone === "up").length;

    $("#caveat").replaceChildren(el("span", {}, "⚠"), el("span", {},
      el("b", {}, "Read with care. "),
      `Backtests on ${fmtNum(d.markets)} markets with hourly data and simple fill assumptions. Strategies are ranked on the ${periodLabel}, ${state.fee === "net" ? "after" : "before"} fees. ` +
      "A strategy only shows an edge when its whole 95% interval sits above zero, and the out-of-sample view is the fairer test."));

    const kpi = (label, value, sub, tone = "") => el("div", { class: "kpi" },
      el("div", { class: "label" }, label), el("div", { class: "value " + tone }, value), el("div", { class: "sub" }, sub));
    $("#kpis").replaceChildren(
      kpi("Best ROI (≥30 trades)", best ? fmtSignedPct(M(best).roi) : "–", best ? best.name : "no strategy qualifies", best ? cls(M(best).roi) : ""),
      kpi("Strategies with a clear edge", `${nEdge} / ${S.length}`, "95% CI entirely above zero", nEdge ? "up" : ""),
      kpi("Trades simulated", fmtNum(totalTrades), `${periodLabel} · all strategies`),
      kpi("Fees paid", fmtUsd(totalFees), "Kalshi taker/maker fees, all strategies"),
      kpi("Markets in sample", fmtNum(d.markets), `${fmtPct(d.yes_rate, 0)} resolved YES`));

    renderCmpTable();

    // equity
    const dates = state.data.dates;
    draw("ch-equity", {
      legend: legendOpt(), grid: { top: 80, bottom: 64, left: 64 },
      tooltip: { trigger: "axis", axisPointer: { type: "line", lineStyle: { color: css("--axis") } },
        formatter: (ps) => `<div style="margin-bottom:4px;color:${css("--text-secondary")}">${esc(ps[0].axisValue)}</div>` +
          [...ps].sort((a, b) => b.value - a.value).map((p) => tipRow(p.color, p.seriesName, fmtSignedUsd(p.value))).join("") },
      xAxis: { type: "category", data: dates, boundaryGap: false },
      yAxis: { type: "value", axisLabel: { formatter: (v) => fmtUsd(v) } },
      dataZoom: [{ type: "inside" }, { type: "slider", height: 18, bottom: 8, borderColor: "transparent", backgroundColor: css("--surface-2"),
        fillerColor: "rgba(37,125,224,.12)", dataBackground: { lineStyle: { color: css("--axis") }, areaStyle: { color: css("--grid") } }, textStyle: { color: css("--text-secondary") } }],
      series: S.map((s) => ({ name: s.name, type: "line", showSymbol: false, data: s.equity[state.fee],
        lineStyle: { width: 2, color: colorOf(s.key) }, itemStyle: { color: colorOf(s.key) }, emphasis: { focus: "series" } })),
    });

    // ROI + CI dot-whisker
    const rows = [...S].map((s) => ({ s, m: M(s) })).filter((r) => r.m.n).sort((a, b) => a.m.roi - b.m.roi);
    draw("ch-roi", {
      grid: { left: 200, right: 30, top: 10, bottom: 30 },
      tooltip: { trigger: "item", formatter: (p) => {
        const r = rows[p.dataIndex]; const [lo, hi] = r.m.roi_ci || [];
        return `<b>${esc(r.s.name)}</b><br>ROI ${fmtSignedPct(r.m.roi)}<br>95% CI ${fmtSignedPct(lo)} to ${fmtSignedPct(hi)}<br>${fmtNum(r.m.n)} trades · ${fmtNum(r.m.events)} events`; } },
      xAxis: { type: "value", axisLabel: { formatter: (v) => fmtPct(v, 0) }, splitLine: { show: true, lineStyle: { color: css("--grid") } } },
      yAxis: { type: "category", data: rows.map((r) => r.s.name), splitLine: { show: false }, axisLabel: { color: css("--text-primary"), width: 190, overflow: "truncate" } },
      series: [
        { type: "custom", renderItem: (params, api) => {
            const r = rows[params.dataIndex]; const [lo, hi] = r.m.roi_ci || [r.m.roi, r.m.roi];
            if (lo == null) return null;
            const a = api.coord([lo, params.dataIndex]), b = api.coord([hi, params.dataIndex]);
            return { type: "group", children: [
              { type: "line", shape: { x1: a[0], y1: a[1], x2: b[0], y2: b[1] }, style: { stroke: colorOf(r.s.key), lineWidth: 2 } },
              { type: "line", shape: { x1: a[0], y1: a[1] - 5, x2: a[0], y2: a[1] + 5 }, style: { stroke: colorOf(r.s.key), lineWidth: 2 } },
              { type: "line", shape: { x1: b[0], y1: b[1] - 5, x2: b[0], y2: b[1] + 5 }, style: { stroke: colorOf(r.s.key), lineWidth: 2 } }] };
          }, data: rows.map((r, i) => [r.m.roi, i]), silent: true, z: 1 },
        { type: "scatter", symbolSize: 11, data: rows.map((r) => ({ value: r.m.roi, itemStyle: { color: colorOf(r.s.key), borderColor: css("--surface-1"), borderWidth: 2 } })), z: 3,
          markLine: { silent: true, symbol: "none", data: [{ xAxis: 0 }], lineStyle: { color: css("--text-secondary"), type: "solid", width: 1 }, label: { show: false } } },
      ],
    });

    // drawdown in dollars below the running peak of cumulative P&L
    draw("ch-dd", {
      legend: { show: false }, grid: { left: 64, top: 14 },
      tooltip: { trigger: "axis", formatter: (ps) => `<div style="margin-bottom:4px;color:${css("--text-secondary")}">${esc(ps[0].axisValue)}</div>` +
        [...ps].sort((a, b) => a.value - b.value).map((p) => tipRow(p.color, p.seriesName, fmtUsd(p.value))).join("") },
      xAxis: { type: "category", data: dates, boundaryGap: false },
      yAxis: { type: "value", max: 0, axisLabel: { formatter: (v) => fmtUsd(v) } },
      series: S.map((s) => {
        let peak = 0;
        const dd = s.equity[state.fee].map((v) => { peak = Math.max(peak, v); return +(v - peak).toFixed(2); });
        return { name: s.name, type: "line", showSymbol: false, data: dd, lineStyle: { width: 1.5, color: colorOf(s.key) }, itemStyle: { color: colorOf(s.key) } };
      }),
    });

    // fees vs gross
    const fr = S.map((s) => ({ s, g: M(s, state.period, "gross"), n: M(s, state.period, "net") })).filter((r) => r.g.n);
    draw("ch-fees", {
      legend: { ...legendOpt(), data: ["Gross P&L", "Fees", "Net P&L"] }, grid: { top: 36, left: 90, bottom: 70 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: (ps) => `<b>${esc(ps[0].axisValue)}</b>` + ps.map((p) => tipRow(p.color, p.seriesName, fmtSignedUsd(p.value))).join("") },
      xAxis: { type: "category", data: fr.map((r) => r.s.name), axisLabel: { interval: 0, rotate: 20, fontSize: 11, width: 120, overflow: "truncate", color: css("--text-secondary") } },
      yAxis: { type: "value", axisLabel: { formatter: (v) => fmtUsd(v) } },
      series: [
        { name: "Gross P&L", type: "bar", barGap: "8%", barMaxWidth: 22, itemStyle: { color: css("--series-1"), borderRadius: [4, 4, 0, 0] }, data: fr.map((r) => r.g.total_pnl) },
        { name: "Fees", type: "bar", barMaxWidth: 22, itemStyle: { color: css("--series-2"), borderRadius: [0, 0, 4, 4] }, data: fr.map((r) => -r.n.fees) },
        { name: "Net P&L", type: "line", symbol: "circle", symbolSize: 8, lineStyle: { width: 0 }, itemStyle: { color: css("--text-primary") }, data: fr.map((r) => r.n.total_pnl) },
      ],
    });
  }

  function renderCmpTable() {
    const S = state.data.strategies;
    const cols = [
      ["name", "Strategy", (s) => el("span", {}, el("span", { class: "swatch", style: `background:${colorOf(s.key)}` }), s.name), false],
      ["n", "Trades", (s, m) => fmtNum(m.n), true],
      ["roi", "ROI", (s, m) => el("span", { class: cls(m.roi) }, fmtSignedPct(m.roi)), true],
      ["ci", "95% CI", (s, m) => el("span", { class: "ci" }, m.roi_ci?.[0] != null ? `${fmtSignedPct(m.roi_ci[0])} … ${fmtSignedPct(m.roi_ci[1])}` : "–"), true],
      ["total_pnl", "P&L", (s, m) => el("span", { class: cls(m.total_pnl) }, fmtSignedUsd(m.total_pnl)), true],
      ["win_rate", "Win rate", (s, m) => fmtPct(m.win_rate), true],
      ["profit_factor", "Profit factor", (s, m) => m.profit_factor == null ? "–" : m.profit_factor.toFixed(2), true],
      ["sharpe", "Sharpe*", (s, m) => m.sharpe == null ? "–" : m.sharpe.toFixed(2), true],
      ["max_drawdown", "Max DD", (s, m) => fmtUsd(m.max_drawdown), true],
      ["fees", "Fees", (s, m) => fmtUsd(M(s, state.period, "net").fees), true],
      ["avg_hold_h", "Avg hold", (s, m) => m.avg_hold_h == null ? "–" : m.avg_hold_h < 48 ? `${m.avg_hold_h.toFixed(0)}h` : `${(m.avg_hold_h / 24).toFixed(1)}d`, true],
      ["verdict", "Verdict", (s, m) => { const v = verdict(m); return el("span", { class: "sig " + v.tone }, v.text); }, false],
    ];
    const { key, dir } = state.sort;
    const val = (s) => key === "name" ? s.name : key === "ci" ? (M(s).roi_ci?.[0] ?? -1e9) : key === "fees" ? M(s, state.period, "net").fees : key === "verdict" ? verdict(M(s)).text : (M(s)[key] ?? -1e9);
    const rows = [...S].sort((a, b) => { const x = val(a), y = val(b); return (x > y ? 1 : x < y ? -1 : 0) * dir; });
    const t = $("#cmp-table");
    t.replaceChildren(
      el("thead", {}, el("tr", {}, cols.map(([k, label, , num]) => el("th", { class: num ? "num" : "", onclick: () => { state.sort = { key: k, dir: state.sort.key === k ? -state.sort.dir : -1 }; renderCmpTable(); } },
        label, k === key ? el("span", { class: "arrow" }, dir > 0 ? "▲" : "▼") : null)))),
      el("tbody", {}, rows.map((s) => el("tr", { class: "clickable", tabindex: "0", onclick: () => openStrategy(s.key), onkeydown: (e) => { if (e.key === "Enter") openStrategy(s.key); } },
        cols.map(([, , f, num]) => el("td", { class: num ? "num" : "" }, f(s, M(s))))))));
    if (!t.nextElementSibling) t.parentElement.append(el("div", { class: "muted small", style: "margin-top:8px" }, "*Sharpe uses daily P&L on the $10,000 reference bankroll, annualised with √365; it ignores capital limits and is only a rough comparison."));
  }

  function openStrategy(key) {
    state.strat = key;
    $("#strat-select").value = key;
    showTab("strategy");
    renderStrategy();
  }

  // ----------------------------------------------------------- strategy
  function renderStrategy() {
    const s = stratByKey(state.strat);
    if (!s) return;
    const m = M(s);
    const v = verdict(m);
    const color = colorOf(s.key);
    $("#strat-select").value = s.key;
    $("#strat-hero").replaceChildren(
      el("div", {},
        el("h2", {}, el("span", { class: "swatch", style: `background:${color};width:12px;height:12px` }), s.name),
        el("div", { class: "muted small" }, s.family),
        el("p", {}, s.description),
        el("span", { class: "verdict " + v.tone }, v.text)),
      el("div", { class: "params" }, Object.entries(s.params).map(([k, val]) => el("span", { class: "pill" }, `${k} = ${val}`))));

    const io = (p) => M(s, p);
    const kpi = (label, value, sub, tone = "") => el("div", { class: "kpi" }, el("div", { class: "label" }, label), el("div", { class: "value " + tone }, value), el("div", { class: "sub" }, sub));
    $("#strat-kpis").replaceChildren(
      kpi("ROI", fmtSignedPct(m.roi), m.roi_ci?.[0] != null ? `95% CI ${fmtSignedPct(m.roi_ci[0])} … ${fmtSignedPct(m.roi_ci[1])}` : "", cls(m.roi)),
      kpi("Net P&L", fmtSignedUsd(m.total_pnl), `on ${fmtUsd(m.capital_deployed)} deployed`, cls(m.total_pnl)),
      kpi("Trades", fmtNum(m.n), `${fmtNum(m.events)} distinct events`),
      kpi("Win rate", fmtPct(m.win_rate), `avg entry ${m.avg_entry != null ? (m.avg_entry * 100).toFixed(0) + "¢" : "–"}`),
      kpi("In-sample → out-of-sample", `${fmtSignedPct(io("is").roi)} → ${fmtSignedPct(io("oos").roi)}`, `${fmtNum(io("is").n)} / ${fmtNum(io("oos").n)} trades`, cls(io("oos").roi)),
      kpi("Max drawdown", fmtUsd(m.max_drawdown), `Sharpe* ${m.sharpe?.toFixed(2) ?? "–"}`));

    const dates = state.data.dates;
    const eq = s.equity[state.fee];
    draw("ch-s-equity", {
      grid: { left: 64, bottom: 30, top: 16 },
      tooltip: { trigger: "axis", formatter: (ps) => `<div style="color:${css("--text-secondary")}">${esc(ps[0].axisValue)}</div>` + ps.map((p) => tipRow(p.color, p.seriesName, fmtSignedUsd(p.value))).join("") },
      xAxis: { type: "category", data: dates, boundaryGap: false },
      yAxis: { type: "value", axisLabel: { formatter: (v) => fmtUsd(v) } },
      dataZoom: [{ type: "inside" }],
      series: [
        { name: state.fee === "net" ? "After fees" : "Before fees", type: "line", showSymbol: false, data: eq, lineStyle: { width: 2, color }, itemStyle: { color },
          areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{ offset: 0, color: color + "33" }, { offset: 1, color: color + "00" }]) } },
        ...(state.fee === "net" ? [{ name: "Before fees", type: "line", showSymbol: false, data: s.equity.gross, lineStyle: { width: 1.5, type: "dashed", color: css("--text-secondary") }, itemStyle: { color: css("--text-secondary") } }] : []),
      ],
    });

    const months = Object.keys(s.monthly);
    const mk = state.fee === "net" ? "net" : "gross";
    draw("ch-s-monthly", {
      grid: { left: 64, top: 16 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: (ps) => `<b>${esc(ps[0].axisValue)}</b>` + tipRow(ps[0].color, "P&L", fmtSignedUsd(ps[0].value)) + tipRow(css("--axis"), "Trades", fmtNum(s.monthly[ps[0].axisValue].n)) },
      xAxis: { type: "category", data: months },
      yAxis: { type: "value", axisLabel: { formatter: (v) => fmtUsd(v) } },
      series: [{ type: "bar", barMaxWidth: 28, data: months.map((k) => ({ value: s.monthly[k][mk],
        itemStyle: { color: s.monthly[k][mk] >= 0 ? css("--div-pos") : css("--div-neg"), borderRadius: s.monthly[k][mk] >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4] } })) }],
    });

    const h = s.histogram[state.fee];
    const centers = h.edges.slice(0, -1).map((e, i) => (e + h.edges[i + 1]) / 2);
    draw("ch-s-hist", {
      grid: { left: 48, top: 16 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: (ps) => { const i = ps[0].dataIndex; return `Return ${fmtPct(h.edges[i], 0)} to ${fmtPct(h.edges[i + 1], 0)}` + tipRow(ps[0].color, "Trades", fmtNum(ps[0].value)); } },
      xAxis: { type: "category", data: centers.map((c) => fmtPct(c, 0)), axisLabel: { interval: 4 } },
      yAxis: { type: "value" },
      series: [{ type: "bar", barCategoryGap: "8%", data: h.counts.map((c, i) => ({ value: c, itemStyle: { color: centers[i] >= 0 ? css("--div-pos") : css("--div-neg"), borderRadius: [3, 3, 0, 0] } })) }],
    });

    const roiKey = state.fee === "net" ? "roi" : "gross_roi";
    const barH = (id, rows, label) => draw(id, {
      grid: { left: 110, right: 40, top: 10, bottom: 28 },
      tooltip: { trigger: "item", formatter: (p) => `<b>${esc(rows[p.dataIndex].key ?? rows[p.dataIndex].bucket)}</b>` + tipRow(p.color, "ROI", fmtSignedPct(p.value)) + tipRow(css("--axis"), "Trades", fmtNum(rows[p.dataIndex].n)) },
      xAxis: { type: "value", axisLabel: { formatter: (v) => fmtPct(v, 0) }, splitLine: { show: true, lineStyle: { color: css("--grid") } } },
      yAxis: { type: "category", data: rows.map((r) => r[label]), splitLine: { show: false }, axisLabel: { color: css("--text-primary"), width: 100, overflow: "truncate" } },
      series: [{ type: "bar", barMaxWidth: 16, data: rows.map((r) => ({ value: r[roiKey], itemStyle: { color: r[roiKey] >= 0 ? css("--div-pos") : css("--div-neg"), borderRadius: r[roiKey] >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4] } })),
        label: { show: true, position: "right", color: css("--text-secondary"), fontSize: 11, formatter: (p) => `n=${rows[p.dataIndex].n}` } }],
    });
    barH("ch-s-price", s.by_price, "bucket");
    barH("ch-s-cat", s.by_category.slice(0, 10).reverse(), "key");

    const smallTable = (id, rows) => $(id).replaceChildren(
      el("thead", {}, el("tr", {}, ["Group", "Trades", "Win rate", "ROI", "P&L"].map((h, i) => el("th", { class: i ? "num" : "" }, h)))),
      el("tbody", {}, rows.map((r) => { const pnl = state.fee === "net" ? r.net_pnl : r.gross_pnl; return el("tr", {},
        el("td", {}, r.key), el("td", { class: "num" }, fmtNum(r.n)), el("td", { class: "num" }, fmtPct(r.win_rate)),
        el("td", { class: "num " + cls(r[roiKey]) }, fmtSignedPct(r[roiKey])), el("td", { class: "num " + cls(pnl) }, fmtSignedUsd(pnl))); })));
    smallTable("#s-exit", s.by_exit);
    smallTable("#s-side", s.by_side);
  }

  // --------------------------------------------------------- efficiency
  function renderEfficiency() {
    const cal = state.data.calibration[state.cal] || [];
    const blue = css("--series-1");
    draw("ch-cal", {
      grid: { left: 56, right: 24, top: 20, bottom: 44 },
      tooltip: { trigger: "item", formatter: (p) => { const c = cal[p.dataIndex]; if (!c) return "";
        return `<b>Implied ${fmtPct(c.implied - 0.025, 0)}–${fmtPct(c.implied + 0.025, 0)}</b>` + tipRow(blue, "YES won", fmtPct(c.actual)) +
          tipRow(css("--axis"), "95% CI", `${fmtPct(c.lo, 0)}–${fmtPct(c.hi, 0)}`) + tipRow(css("--axis"), "Markets", fmtNum(c.n)); } },
      xAxis: { type: "value", min: 0, max: 1, name: "Implied probability (mid price)", nameLocation: "middle", nameGap: 28, axisLabel: { formatter: (v) => fmtPct(v, 0) } },
      yAxis: { type: "value", min: 0, max: 1, name: "Share resolved YES", nameLocation: "middle", nameGap: 42, axisLabel: { formatter: (v) => fmtPct(v, 0) } },
      series: [
        { type: "line", data: [[0, 0], [1, 1]], showSymbol: false, silent: true, lineStyle: { color: css("--axis"), type: "dashed", width: 1 } },
        { type: "custom", silent: true, renderItem: (params, api) => { const c = cal[params.dataIndex];
            const a = api.coord([c.implied, c.lo]), b = api.coord([c.implied, c.hi]);
            return { type: "line", shape: { x1: a[0], y1: a[1], x2: b[0], y2: b[1] }, style: { stroke: blue, lineWidth: 2, opacity: .45 } }; }, data: cal.map((c) => [c.implied, c.actual]) },
        { type: "scatter", data: cal.map((c) => [c.implied, c.actual]), symbolSize: (v, p) => Math.max(8, Math.min(22, Math.sqrt(cal[p.dataIndex].n) * 1.6)),
          itemStyle: { color: blue, borderColor: css("--surface-1"), borderWidth: 2 } },
      ],
    });
    draw("ch-cal-gap", {
      grid: { left: 70, right: 30, top: 10, bottom: 30 },
      tooltip: { trigger: "item", formatter: (p) => { const c = cal[p.dataIndex]; return `<b>${fmtPct(c.implied - 0.025, 0)}–${fmtPct(c.implied + 0.025, 0)}</b>` + tipRow(p.color, "Actual − implied", `${(p.value * 100).toFixed(1)} pts`) + tipRow(css("--axis"), "Markets", fmtNum(c.n)); } },
      xAxis: { type: "value", axisLabel: { formatter: (v) => (v * 100).toFixed(0) + " pts" }, splitLine: { show: true, lineStyle: { color: css("--grid") } } },
      yAxis: { type: "category", data: cal.map((c) => `${(c.implied * 100 - 2.5).toFixed(0)}–${(c.implied * 100 + 2.5).toFixed(0)}¢`), splitLine: { show: false }, axisLabel: { color: css("--text-primary") } },
      series: [{ type: "bar", barMaxWidth: 12, data: cal.map((c) => { const g = c.actual - c.implied; return { value: g, itemStyle: { color: g >= 0 ? css("--div-pos") : css("--div-neg"), borderRadius: g >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4] } }; }) }],
    });

    const cats = Object.entries(state.data.data.categories);
    draw("ch-cats", {
      grid: { left: 140, right: 40, top: 10, bottom: 28 },
      tooltip: { trigger: "item", formatter: (p) => `<b>${esc(p.name)}</b>` + tipRow(p.color, "Markets", fmtNum(p.value)) },
      xAxis: { type: "value" },
      yAxis: { type: "category", data: cats.map((c) => c[0]).reverse(), splitLine: { show: false }, axisLabel: { color: css("--text-primary"), width: 130, overflow: "truncate" } },
      series: [{ type: "bar", barMaxWidth: 14, itemStyle: { color: css("--series-1"), borderRadius: [0, 4, 4, 0] }, data: cats.map((c) => c[1]).reverse(),
        label: { show: true, position: "right", color: css("--text-secondary"), fontSize: 11 } }],
    });

    const lowBuckets = cal.filter((c) => c.implied < 0.2), hiBuckets = cal.filter((c) => c.implied > 0.8);
    const wavg = (arr, f) => { const n = arr.reduce((a, c) => a + c.n, 0); return n ? arr.reduce((a, c) => a + f(c) * c.n, 0) / n : null; };
    const lowGap = wavg(lowBuckets, (c) => c.actual - c.implied), hiGap = wavg(hiBuckets, (c) => c.actual - c.implied);
    const pts = (g) => g == null ? "–" : `${g > 0 ? "+" : ""}${(g * 100).toFixed(1)} pts`;
    $("#cal-notes").replaceChildren(el("h2", {}, "What this shows"),
      el("p", {}, "Each dot groups markets by their mid price at the chosen time before close and plots how often YES actually won. A perfectly calibrated market sits on the dashed diagonal."),
      el("ul", {},
        el("li", {}, `Longshots (implied < 20%): YES won ${pts(lowGap)} versus the price, averaged over ${fmtNum(lowBuckets.reduce((a, c) => a + c.n, 0))} markets.`),
        el("li", {}, `Favourites (implied > 80%): YES won ${pts(hiGap)} versus the price, over ${fmtNum(hiBuckets.reduce((a, c) => a + c.n, 0))} markets.`),
        el("li", {}, "A negative gap for longshots and a positive gap for favourites is the favourite-longshot bias. It is only tradable if the gap is larger than the fee and the spread.")),
      el("p", { class: "small" }, "Vertical bars are 95% Wilson intervals; dot size scales with the number of markets. Markets in the same event are not independent, so the true uncertainty is wider."));
  }

  // --------------------------------------------------------- robustness
  function renderRobustness() {
    const sw = state.data.sweeps || {};
    const host = $("#sweeps");
    host.replaceChildren();
    for (const [key, sp] of Object.entries(sw)) {
      const s = stratByKey(key);
      const id = "ch-sweep-" + key;
      const best = sp.best_is;
      host.append(el("div", { class: "card" },
        el("div", { class: "card-head" }, el("h2", {}, s ? s.name : key),
          el("span", { class: "muted small" }, best ? `Best in-sample: ${sp.x}=${best[sp.x]}, ${sp.y}=${best[sp.y]} → OOS ${fmtSignedPct(best.oos_roi)} (${best.oos_n} trades)` : "No cell with 30+ trades")),
        el("div", { class: "chart", id })));
      if (charts[id]) { charts[id].dispose(); delete charts[id]; }
      const k = state.sweep === "is" ? "is_roi" : "oos_roi", nk = state.sweep === "is" ? "is_n" : "oos_n";
      const vals = sp.cells.map((c) => c[k]).filter((v) => v != null);
      const lim = Math.max(0.05, ...vals.map(Math.abs));
      draw(id, {
        grid: { left: 70, right: 16, top: 10, bottom: 64 },
        tooltip: { trigger: "item", formatter: (p) => { const c = sp.cells.find((c) => c[sp.x] === sp.x_values[p.value[0]] && c[sp.y] === sp.y_values[p.value[1]]);
          return `<b>${esc(sp.x)}=${c[sp.x]}, ${esc(sp.y)}=${c[sp.y]}</b>` + tipRow(css("--series-1"), "In-sample ROI", `${fmtSignedPct(c.is_roi)} (${c.is_n})`) + tipRow(css("--series-2"), "Out-of-sample ROI", `${fmtSignedPct(c.oos_roi)} (${c.oos_n})`); } },
        xAxis: { type: "category", data: sp.x_values.map(String), name: sp.x, nameLocation: "middle", nameGap: 26, splitArea: { show: false } },
        yAxis: { type: "category", data: sp.y_values.map(String), name: sp.y, nameLocation: "middle", nameGap: 50, splitLine: { show: false } },
        visualMap: { min: -lim, max: lim, dimension: 2, calculable: false, orient: "horizontal", left: "center", bottom: 0, itemWidth: 10, itemHeight: 120,
          inRange: { color: [css("--div-neg"), css("--div-mid"), css("--div-pos")] }, textStyle: { color: css("--text-secondary"), fontSize: 11 }, formatter: (v) => fmtPct(v, 0) },
        series: [{ type: "heatmap", itemStyle: { borderColor: css("--surface-1"), borderWidth: 2, borderRadius: 4 },
          label: { show: true, fontSize: 11, color: css("--text-primary"), formatter: (p) => p.value[2] == null ? "–" : `${(p.value[2] * 100).toFixed(0)}%\n${p.value[3]}` },
          data: sp.cells.map((c) => ({ value: [sp.x_values.indexOf(c[sp.x]), sp.y_values.indexOf(c[sp.y]), c[k], c[nk]],
            itemStyle: best && c[sp.x] === best[sp.x] && c[sp.y] === best[sp.y] ? { borderColor: css("--text-primary"), borderWidth: 2.5 } : undefined })) }],
      });
    }
    const S = state.data.strategies;
    draw("ch-isoos", {
      legend: { ...legendOpt(), data: ["In-sample", "Out-of-sample"] }, grid: { top: 36, left: 90, bottom: 70 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: (ps) => `<b>${esc(ps[0].axisValue)}</b>` + ps.map((p) => tipRow(p.color, p.seriesName, `${fmtSignedPct(p.value)} (${fmtNum(M(S[p.dataIndex], p.seriesIndex ? "oos" : "is", state.fee).n)} trades)`)).join("") },
      xAxis: { type: "category", data: S.map((s) => s.name), axisLabel: { interval: 0, rotate: 20, fontSize: 11, width: 140, overflow: "truncate", color: css("--text-secondary") } },
      yAxis: { type: "value", axisLabel: { formatter: (v) => fmtPct(v, 0) } },
      series: [
        { name: "In-sample", type: "bar", barGap: "8%", barMaxWidth: 22, itemStyle: { color: css("--series-1"), borderRadius: [4, 4, 0, 0] }, data: S.map((s) => M(s, "is").roi ?? null) },
        { name: "Out-of-sample", type: "bar", barMaxWidth: 22, itemStyle: { color: css("--series-2"), borderRadius: [4, 4, 0, 0] }, data: S.map((s) => M(s, "oos").roi ?? null) },
      ],
    });
  }

  // ------------------------------------------------------------- trades
  function renderTrades() {
    const f = { s: $("#f-strat").value, c: $("#f-cat").value, side: $("#f-side").value, out: $("#f-out").value,
                from: $("#f-from").value, to: $("#f-to").value, q: $("#f-q").value.trim().toLowerCase() };
    const fromTs = f.from ? Date.parse(f.from + "T00:00:00Z") / 1000 : -Infinity;
    const toTs = f.to ? Date.parse(f.to + "T23:59:59Z") / 1000 : Infinity;
    const split = state.data.config.split_ts;
    const pk = state.fee === "net" ? "net_pnl" : "gross_pnl";
    state.filtered = state.data.trades.filter((t) =>
      (!f.s || t.strategy === f.s) && (!f.c || t.category === f.c) && (!f.side || t.side === f.side) &&
      (!f.out || (f.out === "win" ? t[pk] > 0 : t[pk] <= 0)) && t.entry_ts >= fromTs && t.entry_ts <= toTs &&
      (state.period === "all" || (state.period === "is" ? t.exit_ts < split : t.entry_ts >= split || t.exit_ts >= split)) &&
      (!f.q || `${t.ticker} ${t.title} ${t.signal} ${t.series}`.toLowerCase().includes(f.q)));
    const ft = state.filtered;
    const pnl = ft.reduce((a, t) => a + t[pk], 0), cost = ft.reduce((a, t) => a + t.cost, 0);
    const kpi = (label, value, tone = "") => el("div", { class: "kpi" }, el("div", { class: "label" }, label), el("div", { class: "value " + tone }, value));
    $("#t-summary").replaceChildren(
      kpi("Trades shown", fmtNum(ft.length) + (state.data.trades_truncated ? " (sampled log)" : "")),
      kpi("P&L", fmtSignedUsd(pnl), cls(pnl)),
      kpi("ROI", cost ? fmtSignedPct(pnl / cost) : "–", cls(pnl)),
      kpi("Win rate", ft.length ? fmtPct(ft.filter((t) => t[pk] > 0).length / ft.length) : "–"),
      kpi("Fees", fmtUsd(ft.reduce((a, t) => a + t.fees, 0))));
    renderTradeTable();
  }

  function renderTradeTable() {
    const pk = state.fee === "net" ? "net_pnl" : "gross_pnl";
    const cols = [
      ["entry_ts", "Entry (UTC)", (t) => fmtDateTime(t.entry_ts)],
      ["strategy", "Strategy", (t) => el("span", {}, el("span", { class: "swatch", style: `background:${colorOf(t.strategy)}` }), stratByKey(t.strategy)?.name || t.strategy)],
      ["ticker", "Market", (t) => el("span", { title: t.ticker }, t.ticker)],
      ["title", "Title", (t) => el("span", { title: t.title }, t.title), "title"],
      ["side", "Side", (t) => el("span", { class: "pill " + t.side }, t.side.toUpperCase())],
      ["entry_price", "Entry", (t) => (t.entry_price * 100).toFixed(0) + "¢", "num"],
      ["exit_price", "Exit", (t) => (t.exit_price * 100).toFixed(0) + "¢", "num"],
      ["contracts", "Qty", (t) => fmtNum(t.contracts), "num"],
      ["fees", "Fees", (t) => fmtUsd(t.fees, 2), "num"],
      [pk, "P&L", (t) => el("span", { class: cls(t[pk]) }, fmtSignedUsd(t[pk], 2)), "num"],
      ["hold_h", "Hold", (t) => t.hold_h < 48 ? `${t.hold_h.toFixed(0)}h` : `${(t.hold_h / 24).toFixed(1)}d`, "num"],
      ["exit_reason", "Exit", (t) => t.exit_reason],
      ["signal", "Signal", (t) => el("span", { class: "muted" }, t.signal)],
    ];
    const { key, dir } = state.tsort;
    const sk = key === "net_pnl" || key === "gross_pnl" ? pk : key;
    const rows = [...state.filtered].sort((a, b) => (a[sk] > b[sk] ? 1 : a[sk] < b[sk] ? -1 : 0) * dir);
    const pages = Math.max(1, Math.ceil(rows.length / PAGE));
    state.page = Math.min(Math.max(0, state.page), pages - 1);
    const slice = rows.slice(state.page * PAGE, state.page * PAGE + PAGE);
    $("#t-table").replaceChildren(
      el("thead", {}, el("tr", {}, cols.map(([k, label, , c]) => el("th", { class: c === "num" ? "num" : "", onclick: () => { state.tsort = { key: k, dir: state.tsort.key === k ? -state.tsort.dir : -1 }; renderTradeTable(); } },
        label, (k === key || (k === pk && (key === "net_pnl" || key === "gross_pnl"))) ? el("span", { class: "arrow" }, dir > 0 ? "▲" : "▼") : null)))),
      el("tbody", {}, slice.map((t) => el("tr", {}, cols.map(([, , f, c]) => el("td", { class: c || "" }, f(t)))))));
    $("#t-page").textContent = `Page ${state.page + 1} of ${pages} · ${fmtNum(rows.length)} trades`;
    $("#t-prev").disabled = state.page === 0;
    $("#t-next").disabled = state.page >= pages - 1;
  }

  function exportCsv() {
    const keys = ["strategy", "ticker", "event", "series", "category", "title", "side", "signal", "entry_ts", "exit_ts", "entry_price", "exit_price",
                  "contracts", "cost", "fees", "gross_pnl", "net_pnl", "ret", "hold_h", "exit_reason", "result"];
    const q = (v) => { const s = String(v ?? ""); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    const lines = [keys.join(","), ...state.filtered.map((t) => keys.map((k) => q(k.endsWith("_ts") ? new Date(t[k] * 1000).toISOString() : t[k])).join(","))];
    const blob = new Blob([lines.join("\n")], { type: "text/csv" });
    const a = el("a", { href: URL.createObjectURL(blob), download: "kalshi_backtest_trades.csv" });
    document.body.append(a); a.click(); a.remove();
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
