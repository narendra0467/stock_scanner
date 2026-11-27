// Price chart: candles + volume, moving averages, plan lines (entry / stop / targets), key levels,
// earnings markers, and indicator panes (RSI, MACD, relative strength) on a shared time scale.
import { h, isNum, price as fmtPrice } from "./util.js";

const LC = window.LightweightCharts;
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const OVERLAY_COLORS = { "SMA 20": "--series-4", "SMA 50": "--accent", "SMA 200": "--series-2", "EMA 21": "--series-3" };
const DEFAULT_ON = new Set(["SMA 50", "SMA 200"]);
const RANGES = [["3M", 63], ["6M", 126], ["1Y", 252], ["2Y", 504], ["All", null]];

function baseOptions() {
  return {
    autoSize: true,
    layout: { background: { type: "solid", color: css("--surface") }, textColor: css("--ink-2"), fontFamily: css("--mono"), fontSize: 11 },
    grid: { vertLines: { color: css("--grid") }, horzLines: { color: css("--grid") } },
    rightPriceScale: { borderColor: css("--axis") },
    timeScale: { borderColor: css("--axis"), rightOffset: 4 },
    crosshair: { mode: LC.CrosshairMode.Normal },
    handleScale: { axisPressedMouseMove: { time: true, price: false } },
  };
}

/** Build the chart block for one stock. Returns { element, destroy }. */
export function buildChart(stock, options = {}) {
  const simple = !!options.simple;
  const chart = simple && stock.chart ? { ...stock.chart, overlays: {}, panes: {} } : stock.chart;
  const root = h("div", { class: "chartbox" });
  if (!LC || !chart || !Array.isArray(chart.candles) || chart.candles.length < 2) {
    root.append(h("p", { class: "muted", text: "No price history to chart." }));
    return { element: root, destroy() {} };
  }
  const charts = [];
  const cleanups = [];
  const currency = chart.currency;
  const plan = stock.technical?.plan?.has_entry ? stock.technical.plan : null;
  const levels = stock.technical?.levels || [];

  // ---- toolbar: ranges + overlay toggles
  const rangeBtns = RANGES.map(([label, bars]) => h("button", { type: "button", class: "btn small", "aria-pressed": label === "1Y" ? "true" : "false", text: label, dataset: { bars: bars ?? "" } }));
  const overlayNames = Object.keys(chart.overlays || {});
  const overlayBtns = overlayNames.map((name) => h("button", { type: "button", class: "btn small", "aria-pressed": DEFAULT_ON.has(name) ? "true" : "false", text: name }));
  root.append(h("div", { class: "spread" },
    h("div", { class: "row", role: "group", "aria-label": "Chart range" }, rangeBtns),
    h("div", { class: "row", role: "group", "aria-label": "Moving averages" }, overlayBtns)));

  // ---- main pane
  const mainEl = h("div", { class: "chart-main", role: "img", "aria-label": `Daily price chart for ${chart.symbol}` });
  root.append(mainEl);
  const main = LC.createChart(mainEl, baseOptions());
  charts.push(main);
  const up = css("--good"), down = css("--bad");
  // Entry, stop and targets must stay inside the price scale even when they are beyond the visible bars.
  // A plan that is not live still has prices worth seeing: its ladder is drawn as lines to watch.
  const watch = !plan && stock.technical?.plan?.ladder && isNum(stock.technical.plan.ladder.buy) ? stock.technical.plan.ladder : null;
  const planExtent = plan ? [plan.entry, plan.stop, plan.entry_zone_low, plan.entry_zone_high, ...(plan.targets || []).map((t) => t.price)].filter(isNum)
    : watch ? [watch.buy, watch.stop, ...(watch.targets || []).slice(0, 2).map((t) => t.price)].filter(isNum) : [];
  const candles = main.addCandlestickSeries({ upColor: up, downColor: down, borderVisible: false, wickUpColor: up, wickDownColor: down, priceLineVisible: true,
    autoscaleInfoProvider: (original) => {
      const info = original();
      if (info && info.priceRange && planExtent.length) {
        info.priceRange.minValue = Math.min(info.priceRange.minValue, ...planExtent);
        info.priceRange.maxValue = Math.max(info.priceRange.maxValue, ...planExtent);
      }
      return info;
    } });
  candles.setData(chart.candles.map((c) => ({ time: c.t, open: c.o, high: c.h, low: c.l, close: c.c })));
  const volume = main.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false });
  main.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
  volume.setData(chart.candles.map((c) => ({ time: c.t, value: c.v, color: c.c >= c.o ? "rgba(12,163,12,0.35)" : "rgba(208,59,59,0.35)" })));

  const overlaySeries = {};
  overlayNames.forEach((name, i) => {
    const series = main.addLineSeries({ color: css(OVERLAY_COLORS[name] || "--muted"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, visible: DEFAULT_ON.has(name) });
    series.setData((chart.overlays[name] || []).map((p) => ({ time: p.t, value: p.v })));
    overlaySeries[name] = series;
    overlayBtns[i].addEventListener("click", () => {
      const on = overlayBtns[i].getAttribute("aria-pressed") !== "true";
      overlayBtns[i].setAttribute("aria-pressed", String(on));
      series.applyOptions({ visible: on });
    });
  });

  // ---- plan lines and key levels
  const line = (value, color, title, style = LC.LineStyle.Dashed, width = 1) => {
    if (isNum(value)) candles.createPriceLine({ price: value, color, lineWidth: width, lineStyle: style, axisLabelVisible: true, title });
  };
  const legend = [];
  if (plan) {
    const accent = css("--accent"), good = css("--good"), bad = css("--bad");
    line(plan.entry, accent, simple ? "Buy" : "Entry", LC.LineStyle.Solid, 2);
    if (!simple) {
      line(plan.entry_zone_low, accent, "Zone", LC.LineStyle.Dotted);
      line(plan.entry_zone_high, accent, "Zone", LC.LineStyle.Dotted);
    }
    line(plan.stop, bad, "Stop", LC.LineStyle.Dashed, 2);
    (plan.targets || []).forEach((t) => line(t.price, good, t.label, LC.LineStyle.Dashed, 2));
    legend.push([simple ? "Buy price" : "Entry / buy zone", "--accent", false], [simple ? "Safety exit (stop-loss)" : "Stop", "--bad", true], [simple ? "Take-profit prices" : "Targets", "--good", true]);
  }
  if (watch) {
    const accent = css("--accent"), bad = css("--bad"), good = css("--good");
    line(watch.buy, accent, "Buy", LC.LineStyle.Dotted, 2);
    line(watch.stop, bad, "Stop", LC.LineStyle.Dotted, 2);
    (watch.targets || []).forEach((t) => line(t.price, good, t.label, LC.LineStyle.Dotted, 2));
    legend.push(["Buy price to watch", "--accent", true], ["Stop-loss", "--bad", true], ["Take-profit prices", "--good", true]);
  }
  const planPrices = plan ? [plan.entry, plan.stop, ...(plan.targets || []).map((t) => t.price)].filter(isNum)
    : watch ? [watch.buy, watch.stop, ...(watch.targets || []).map((t) => t.price)].filter(isNum) : [];
  const strongest = simple ? [] : levels.filter((l) => isNum(l.price) && isNum(l.strength) && !planPrices.some((p) => Math.abs(p / l.price - 1) < 0.01))
    .sort((a, b) => b.strength - a.strength).slice(0, 4);
  strongest.forEach((l) => line(l.price, css("--muted"), l.kind === "support" ? "S" : "R", LC.LineStyle.Dotted));
  if (strongest.length) legend.push(["Strongest support (S) / resistance (R)", "--muted", true]);
  overlayNames.forEach((name) => legend.push([name, OVERLAY_COLORS[name] || "--muted", false]));

  const markers = (chart.markers || []).filter((m) => m && m.t).map((m) => ({ time: m.t, position: "belowBar", color: css("--muted"), shape: "circle", text: m.kind === "earnings" ? "E" : String(m.label || "").slice(0, 12) }))
    .sort((a, b) => (a.time < b.time ? -1 : 1));
  if (markers.length) { candles.setMarkers(markers); legend.push(["E = earnings report", "--muted", false]); }

  // ---- hover read-out (date, OHLC, volume)
  const readout = h("div", { class: "pane-title num", "aria-live": "off" });
  root.append(readout);
  const byTime = new Map(chart.candles.map((c) => [c.t, c]));
  const showBar = (c) => {
    readout.textContent = c ? `${c.t}   O ${fmtPrice(c.o, currency)}   H ${fmtPrice(c.h, currency)}   L ${fmtPrice(c.l, currency)}   C ${fmtPrice(c.c, currency)}   Vol ${Math.round(c.v).toLocaleString("en-US")}` : "";
  };
  showBar(chart.candles[chart.candles.length - 1]);
  main.subscribeCrosshairMove((param) => {
    const key = param && param.time ? (typeof param.time === "string" ? param.time : `${param.time.year}-${String(param.time.month).padStart(2, "0")}-${String(param.time.day).padStart(2, "0")}`) : null;
    showBar(key ? byTime.get(key) : chart.candles[chart.candles.length - 1]);
  });

  root.append(h("div", { class: "legend" }, legend.map(([label, token, dashed]) => h("span", null, h("i", { class: dashed ? "dash" : "", style: { "--k": `var(${token})` } }), label))));

  // ---- indicator panes
  const paneColors = ["--accent", "--series-2", "--series-3"];
  for (const [title, seriesMap] of Object.entries(chart.panes || {})) {
    const names = Object.keys(seriesMap || {});
    if (!names.length) continue;
    const el = h("div", { class: "chart-pane", role: "img", "aria-label": title });
    root.append(h("div", { class: "pane-title" }, h("b", { text: title }),
      names.length > 1 ? h("span", { class: "legend" }, names.map((n, i) => h("span", null, h("i", { style: { "--k": `var(${n === "Histogram" ? "--muted" : paneColors[i % 3]})` } }), n))) : null), el);
    const paneOptions = baseOptions();
    paneOptions.layout.attributionLogo = false;          // the TradingView mark stays on the main chart
    const pane = LC.createChart(el, { ...paneOptions, timeScale: { borderColor: css("--axis"), rightOffset: 4, visible: false } });
    charts.push(pane);
    names.forEach((name, i) => {
      const data = (seriesMap[name] || []).map((p) => ({ time: p.t, value: p.v }));
      if (name === "Histogram") {
        const hist = pane.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
        hist.setData(data.map((d) => ({ ...d, color: d.value >= 0 ? "rgba(12,163,12,0.45)" : "rgba(208,59,59,0.45)" })));
      } else {
        const ln = pane.addLineSeries({ color: css(paneColors[i % 3]), lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
        ln.setData(data);
        if (title.startsWith("RSI")) {
          ln.createPriceLine({ price: 70, color: css("--muted"), lineWidth: 1, lineStyle: LC.LineStyle.Dotted, axisLabelVisible: false, title: "70" });
          ln.createPriceLine({ price: 30, color: css("--muted"), lineWidth: 1, lineStyle: LC.LineStyle.Dotted, axisLabelVisible: false, title: "30" });
        }
      }
    });
  }

  // ---- shared time range
  const first = chart.candles[0].t, last = chart.candles[chart.candles.length - 1].t;
  let syncing = false;
  const setRange = (bars) => {
    const from = bars && chart.candles.length > bars ? chart.candles[chart.candles.length - bars].t : first;
    syncing = true;
    try { charts.forEach((c) => c.timeScale().setVisibleRange({ from, to: last })); } catch { /* range outside data */ }
    syncing = false;
  };
  rangeBtns.forEach((btn) => btn.addEventListener("click", () => {
    rangeBtns.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
    setRange(btn.dataset.bars ? Number(btn.dataset.bars) : null);
  }));
  charts.forEach((source) => {
    const handler = (range) => {
      if (syncing || !range) return;
      syncing = true;
      charts.forEach((c) => { if (c !== source) { try { c.timeScale().setVisibleLogicalRange(range); } catch { /* ignore */ } } });
      syncing = false;
    };
    source.timeScale().subscribeVisibleLogicalRangeChange(handler);
    cleanups.push(() => source.timeScale().unsubscribeVisibleLogicalRangeChange(handler));
  });
  requestAnimationFrame(() => setRange(252));

  return {
    element: root,
    destroy() {
      cleanups.forEach((fn) => { try { fn(); } catch { /* already gone */ } });
      charts.forEach((c) => { try { c.remove(); } catch { /* already gone */ } });
      charts.length = 0;
    },
  };
}
