/* Spread capture lab: reads data/mm_results.json from kalshi_bt.run_mm. */
(() => {
  "use strict";
  const S = { d: null, grid: "is", field: "category", model: "base", rendered: false };
  const charts = {};
  const $ = (s) => document.querySelector(s);
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pct = (v, d = 1) => v == null || isNaN(v) ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%";
  const usd = (v) => v == null ? "–" : (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 });
  const num = (v) => v == null ? "–" : Number(v).toLocaleString();
  const cents = (v) => v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(2) + "¢";
  const date = (ts) => new Date(ts * 1000).toISOString().slice(0, 10);
  const ci = (c) => c && c[0] != null ? `${pct(c[0])} to ${pct(c[1])}` : "–";
  const tone = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
  const MODEL_ORDER = ["candle", "optimistic", "base", "strict"];
  const C = (i) => css(`--series-${(i % 8) + 1}`);

  function verdict(m) {
    if (!m || !m.n) return ["No trades", ""];
    if (m.n < 30) return ["Too few trades", ""];
    const [lo, hi] = m.roi_ci || [];
    if (lo != null && lo > 0) return ["Edge: CI above zero", "up"];
    if (hi != null && hi < 0) return ["Loses: CI below zero", "down"];
    return ["Inconclusive", ""];
  }

  function base() {
    const ink2 = css("--text-secondary");
    return {
      backgroundColor: "transparent",
      textStyle: { fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif', color: ink2 },
      grid: { left: 60, right: 18, top: 34, bottom: 40 },
      tooltip: { backgroundColor: css("--surface-1"), borderColor: css("--border"), textStyle: { color: css("--text-primary"), fontSize: 12 } },
      legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 14, itemHeight: 3, textStyle: { color: ink2, fontSize: 12 } },
      animationDuration: 300,
    };
  }
  const ax = (o = {}) => ({ axisLine: { lineStyle: { color: css("--axis") } }, axisTick: { show: false }, axisLabel: { color: css("--text-secondary") }, splitLine: { lineStyle: { color: css("--grid") } }, ...o });
  function draw(id, opt) {
    const n = document.getElementById(id);
    if (!n || typeof echarts === "undefined") return;
    charts[id] = charts[id] || echarts.init(n, null, { renderer: "svg" });
    charts[id].setOption({ ...base(), ...opt }, true);
  }

  function table(id, head, rows) {
    const t = document.getElementById(id);
    t.innerHTML = "<thead><tr>" + head.map((h) => `<th>${esc(h)}</th>`).join("") + "</tr></thead><tbody>" +
      rows.map((r) => "<tr>" + r.map((c) => `<td${c && c.cls ? ` class="${c.cls}"` : ""}>${c && c.html != null ? c.html : esc(c)}</td>`).join("") + "</tr>").join("") + "</tbody>";
  }
  const roiCell = (m) => ({ html: `${pct(m?.roi)}<div class="muted small">${ci(m?.roi_ci)}</div>`, cls: tone(m?.roi) });

  // Bars with CI whiskers for (label, is-metric, oos-metric) triples.
  function ciBars(id, labels, series) {
    const data = [], whisk = [];
    const s = series.map((sr, k) => ({
      name: sr.name, type: "bar", barMaxWidth: 26, itemStyle: { color: C(k) },
      data: sr.values.map((m) => m && m.n ? +(m.roi * 100).toFixed(2) : null),
    }));
    const w = series.map((sr, k) => ({
      name: sr.name, type: "custom", z: 10,
      renderItem: (params, api) => {
        const lo = api.value(1), hi = api.value(2);
        if (lo == null || hi == null || isNaN(lo)) return null;
        const n = series.length, bw = Math.min(26, api.size([1, 0])[0] * 0.7 / n);
        const x = api.coord([api.value(0), 0])[0] + (k - (n - 1) / 2) * bw * 1.05;
        const a = api.coord([api.value(0), lo])[1], b = api.coord([api.value(0), hi])[1];
        const st = { stroke: css("--text-primary"), lineWidth: 1.2 };
        return { type: "group", children: [
          { type: "line", shape: { x1: x, y1: a, x2: x, y2: b }, style: st },
          { type: "line", shape: { x1: x - 4, y1: a, x2: x + 4, y2: a }, style: st },
          { type: "line", shape: { x1: x - 4, y1: b, x2: x + 4, y2: b }, style: st }] };
      },
      data: sr.values.map((m, i) => [i, m?.roi_ci?.[0] != null ? m.roi_ci[0] * 100 : null, m?.roi_ci?.[1] != null ? m.roi_ci[1] * 100 : null]),
      tooltip: { show: false },
    }));
    const rot = labels.length > 6 || labels.some((l) => String(l).length > 14);
    draw(id, {
      grid: { left: 60, right: 18, top: 34, bottom: rot ? 90 : 40 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: (ps) => {
        const i = ps[0].dataIndex;
        return `<b>${esc(labels[i])}</b><br>` + series.map((sr) => {
          const m = sr.values[i];
          return `${esc(sr.name)}: ${m && m.n ? `${pct(m.roi)} (${ci(m.roi_ci)}), n=${num(m.n)}` : "no trades"}`;
        }).join("<br>");
      } },
      legend: { ...base().legend, data: series.map((s) => s.name) },
      xAxis: ax({ type: "category", data: labels, splitLine: { show: false }, axisLabel: { color: css("--text-secondary"), interval: 0, rotate: rot ? 30 : 0 } }),
      yAxis: ax({ type: "value", axisLabel: { formatter: "{value}%", color: css("--text-secondary") } }),
      series: [...s, ...w],
    });
  }

  function render() {
    const d = S.d, fm = d.fill_models;
    const b = fm.base.metrics, st = fm.strict.metrics;
    const anyEdge = ["optimistic", "base", "strict"].some((k) => {
      const i = fm[k].metrics.is, o = fm[k].metrics.oos;
      return i.roi_ci?.[0] > 0 && o.roi_ci?.[0] > 0;
    });
    const wf = d.walk_forward.combined;
    $("#mm-verdict").innerHTML = anyEdge
      ? `<b>At least one fill model shows an edge with confidence intervals above zero both in- and out-of-sample.</b> Read the pessimistic model before trusting it.`
      : `<b>No fill model shows an edge that holds both in- and out-of-sample.</b> Realistic fills: in-sample ${pct(b.is.roi)} (${ci(b.is.roi_ci)}), out-of-sample ${pct(b.oos.roi)} (${ci(b.oos.roi_ci)}). Walk-forward: ${pct(wf.roi)} (${ci(wf.roi_ci)}).`;
    const k = [
      ["Markets studied", num(d.data.markets), `${num(d.data.events)} events · ${num(d.data.series)} series`],
      ["Trades on tape", num(d.data.trades_on_tape), "used to decide fills"],
      ["Round trips (realistic)", num(b.all.n), `${num(b.oos.n)} out-of-sample`],
      ["Out-of-sample ROI", pct(b.oos.roi), ci(b.oos.roi_ci)],
      ["Walk-forward ROI", pct(wf.roi), `${ci(wf.roi_ci)} · n=${num(wf.n)}`],
      ["24h markout", cents(b.all.markout_24h), "mid move after a fill, per contract"],
    ];
    $("#mm-kpis").innerHTML = k.map(([l, v, s]) => `<div class="kpi"><div class="label">${esc(l)}</div><div class="value">${esc(v)}</div><div class="sub">${esc(s)}</div></div>`).join("");

    const keys = MODEL_ORDER.filter((x) => fm[x]);
    const money = (v) => ({ html: usd(v), cls: tone(v) });
    table("mm-models", ["Fill model", "How fills are decided", "Round trips", "In-sample", "Out-of-sample", "Spread earned", "Leftover inventory", "Fees", "Fully sold", "Verdict (OOS)"],
      keys.map((x) => { const m = fm[x].metrics; const [v, t] = verdict(m.oos);
        return [{ html: `<b>${esc(fm[x].name)}</b>` }, fm[x].description, num(m.all.n), roiCell(m.is), roiCell(m.oos),
          money(m.all.pnl_round_trips), money(m.all.pnl_inventory), money(m.all.pnl_fees),
          m.all.fully_sold == null ? "–" : pct(m.all.fully_sold, 0).replace("+", ""), { html: v, cls: t }]; }));
    ciBars("mm-ch-models", keys.map((x) => fm[x].name), [
      { name: "In-sample", values: keys.map((x) => fm[x].metrics.is) },
      { name: "Out-of-sample", values: keys.map((x) => fm[x].metrics.oos) }]);
    const split = date(d.data.split_ts);
    draw("mm-ch-equity", {
      tooltip: { trigger: "axis" },
      legend: { ...base().legend, data: keys.map((x) => fm[x].name) },
      xAxis: ax({ type: "time", splitLine: { show: false } }),
      yAxis: ax({ type: "value", axisLabel: { formatter: (v) => usd(v), color: css("--text-secondary") } }),
      dataZoom: [{ type: "inside" }],
      series: keys.map((x, i) => ({ name: fm[x].name, type: "line", showSymbol: false, step: "end", lineStyle: { width: 1.6 }, itemStyle: { color: C(i) },
        data: (d.equity[x] || []).map(([dt, v]) => [dt, v]),
        markLine: i === 0 ? { symbol: "none", label: { formatter: "out-of-sample →", color: css("--text-secondary") }, lineStyle: { color: css("--axis"), type: "dashed" }, data: [{ xAxis: split }] } : undefined })),
    });

    const q = d.walk_forward.quarters;
    ciBars("mm-ch-wf", q.map((r) => r.quarter), [{ name: "Walk-forward ROI", values: q.map((r) => ({ n: r.n, roi: r.roi, roi_ci: r.roi_ci })) }]);
    table("mm-wf", ["Quarter", "Chosen cell", "ROI on earlier data", "Round trips", "ROI this quarter"],
      q.map((r) => [r.quarter, `spread ≥ ${Math.round(r.cell.min_spread * 100)}¢, edge ${Math.round(r.cell.edge * 100)}¢`, pct(r.past_roi), num(r.n), roiCell(r)]));

    renderGrid();
    renderBreakdown();

    table("mm-variants", ["Variant", "What changes", "In-sample", "Out-of-sample"],
      Object.values(d.variants).map((v) => [{ html: `<b>${esc(v.name)}</b>` }, v.description, roiCell(v.metrics.is), roiCell(v.metrics.oos)]));

    const p = d.params;
    $("#mm-notes").innerHTML = `<h2>How this was tested</h2>
      <p>${num(d.data.markets)} settled markets, sampled at random by event from Kalshi's busiest series, closing ${date(d.data.first_close)} to ${date(d.data.last_close)}. Out-of-sample = quotes after ${split} (${num(d.data.oos_markets)} markets).</p>
      <p>Quotes come from hourly candles: when the spread is at least ${Math.round(p.min_spread * 100)}¢ and the book sits between ${Math.round(p.band[0] * 100)}¢ and ${Math.round(p.band[1] * 100)}¢, rest a bid ${Math.round(p.improve * 100)}¢ above the best bid for ${p.quote_hours}h (both YES and NO books), then offer the fill ${Math.round(p.edge * 100)}¢ higher for up to ${p.exit_hours}h; leftovers settle.</p>
      <p>Fills come from Kalshi's public trade tape: a bid needs a taker selling at or through its price after the latency. Trades strictly through our price fill us in full; trades at our price fill only part of their size, depending on the model, because other orders may sit at that price too.</p>
      <p><b>Markout</b> is how far the mid moved, per contract, from our fill price 24 hours later. Spread capture only works if it is smaller than the edge we sell at; a negative markout is adverse selection: we get filled just before the price moves against us.</p>
      <p>Not modelled: quote changes inside the hour, cancel/replace limits, and our own orders moving the market. One position per market and side at a time.</p>`;

    const log = d.trades.slice(-400).reverse();
    $("#mm-log-note").textContent = `Latest ${log.length} of ${num(d.trades.length)} round trips, realistic fill model`;
    table("mm-log", ["Quoted", "Market", "Side", "Spread", "Bid", "Offer", "Filled", "Sold", "P&L", "Exit", "24h markout"],
      log.map((t) => [date(t.quote_ts), t.ticker, { html: `<span class="pill ${t.side}">${t.side.toUpperCase()}</span>` }, Math.round(t.spread * 100) + "¢",
        (t.entry_price * 100).toFixed(0) + "¢", (t.exit_price * 100).toFixed(0) + "¢", num(t.contracts), num(t.sold),
        { html: usd(t.net_pnl), cls: tone(t.net_pnl) }, t.exit_reason, cents(t.markout_24h)]));
  }

  function renderGrid() {
    const g = S.d.grid, k = S.grid;
    const xs = g.x_values.map((v) => Math.round(v * 100) + "¢"), ys = g.y_values.map((v) => Math.round(v * 100) + "¢");
    const data = g.cells.map((c) => [g.x_values.indexOf(c.min_spread), g.y_values.indexOf(c.edge),
      c[`${k}_roi`] == null ? null : +(c[`${k}_roi`] * 100).toFixed(2), c[`${k}_n`], c[`${k}_roi_ci`]]);
    const vals = data.map((r) => r[2]).filter((v) => v != null);
    const lim = Math.max(1, ...vals.map(Math.abs));
    draw("mm-ch-grid", {
      grid: { left: 60, right: 18, top: 10, bottom: 70 },
      tooltip: { formatter: (p) => `spread ≥ ${xs[p.value[0]]}, edge ${ys[p.value[1]]}<br>ROI ${p.value[2] == null ? "–" : p.value[2] + "%"} (${ci(p.value[4])})<br>${num(p.value[3])} round trips` },
      xAxis: ax({ type: "category", data: xs, name: "min spread", nameLocation: "middle", nameGap: 26, splitLine: { show: false } }),
      yAxis: ax({ type: "category", data: ys, name: "exit edge", splitLine: { show: false } }),
      visualMap: { min: -lim, max: lim, dimension: 2, calculable: false, orient: "horizontal", left: "center", bottom: 0, itemHeight: 120,
        inRange: { color: [css("--down"), css("--surface-2"), css("--up")] }, textStyle: { color: css("--text-secondary") }, formatter: (v) => v.toFixed(0) + "%" },
      series: [{ type: "heatmap", data, label: { show: true, formatter: (p) => p.value[2] == null ? "" : p.value[2].toFixed(1) + "%", color: css("--text-primary") } }],
    });
  }

  function renderBreakdown() {
    const rows = (S.d.breakdowns[S.model] || {})[S.field] || [];
    ciBars("mm-ch-bd", rows.map((r) => r.key), [
      { name: "In-sample", values: rows.map((r) => ({ n: r.is_n, roi: r.is_roi, roi_ci: r.is_ci })) },
      { name: "Out-of-sample", values: rows.map((r) => ({ n: r.oos_n, roi: r.oos_roi, roi_ci: r.oos_ci })) }]);
    table("mm-bd", ["Group", "Round trips", "All", "In-sample", "Out-of-sample", "24h markout", "Holds up?"],
      rows.map((r) => {
        const ok = r.is_ci?.[0] > 0 && r.oos_ci?.[0] > 0;
        return [{ html: `<b>${esc(r.key)}</b>` }, num(r.n), roiCell({ roi: r.roi, roi_ci: r.roi_ci }),
          roiCell({ roi: r.is_roi, roi_ci: r.is_ci }), roiCell({ roi: r.oos_roi, roi_ci: r.oos_ci }), cents(r.markout_24h),
          { html: ok ? "Yes: both CIs above zero" : r.oos_n < 30 ? "Too few OOS trades" : "No", cls: ok ? "up" : "" }];
      }));
  }

  function seg(sel, key, after) {
    const root = $(sel);
    root.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-v]");
      if (!b) return;
      root.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
      S[key] = b.dataset.v;
      after();
    });
  }

  function show() {
    if (!S.d) return;
    if (!S.rendered) { render(); S.rendered = true; }
    requestAnimationFrame(() => Object.values(charts).forEach((c) => c.resize()));
  }

  async function boot() {
    const tabBtn = document.querySelector('.tabs button[data-tab="mm"]');
    try {
      const r = await fetch("data/mm_results.json", { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      S.d = await r.json();
    } catch (e) {
      if (tabBtn) tabBtn.hidden = true;
      return;
    }
    seg("#mm-grid-seg", "grid", renderGrid);
    seg("#mm-bd-model", "model", renderBreakdown);
    $("#mm-bd-field").addEventListener("change", (e) => { S.field = e.target.value; renderBreakdown(); });
    document.querySelector(".tabs").addEventListener("click", (e) => {
      if (e.target.closest('button[data-tab="mm"]')) setTimeout(show, 0);
    });
    if ($("#tab-mm").classList.contains("on") || location.hash === "#mm") setTimeout(show, 50);
    window.addEventListener("resize", () => Object.values(charts).forEach((c) => c.resize()));
    new MutationObserver(() => { if ($("#tab-mm").classList.contains("on")) show(); })
      .observe($("#tab-mm"), { attributes: true, attributeFilter: ["class"] });
  }
  document.addEventListener("DOMContentLoaded", boot);
})();
