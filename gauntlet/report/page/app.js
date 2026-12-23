"use strict";

const REFRESH_MS = 60_000;
const STALE_MS = 180_000;
let data = null;
let problem = "";

// --- small helpers ---------------------------------------------------------------------------

/** Build an element. Text always goes in as text, never as HTML. */
function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== ""));
  return node;
}

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text) node.textContent = text;
  return node;
}

const percent = (x, digits = 1) =>
  x === null || x === undefined ? "–" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(digits)}%`;
const number = (x, digits = 2) => (x === null || x === undefined ? "–" : x.toFixed(digits));
const day = (ms) => new Date(ms).toISOString().slice(0, 10);

function table(headers, rows) {
  const cell = (tag, value, i) => el(tag, headers[i].number ? "number" : "", value);
  const head = el("tr", "", ...headers.map((h, i) => cell("th", h.name, i)));
  const body = rows.map((r) => el("tr", "", ...r.map((value, i) => cell("td", value, i))));
  return el("div", "scroll", el("table", "", el("thead", "", head), el("tbody", "", ...body)));
}

const text = (name) => ({ name });
const num = (name) => ({ name, number: true });

// --- the banner: red when anything is broken, or when this page itself is out of date -----------

function drawBanner() {
  const banner = document.getElementById("banner");
  const age = data ? Date.now() - data.t : Infinity;
  const broken = data ? data.health.filter((h) => !h.ok) : [];
  let message = "Everything is running on fresh data.";
  if (age > STALE_MS) {
    const since = data ? ` These numbers are ${Math.round(age / 60000)} minutes old.` : "";
    message = `The machine is not answering.${since} ${problem}`;
  } else if (broken.length) {
    message = ["Something is broken:", ...broken.map((h) => `${h.name}: ${h.detail}`)].join("\n");
  }
  const good = age <= STALE_MS && !broken.length;
  banner.className = `banner ${good ? "good" : "bad"}`;
  banner.textContent = `${good ? "✓" : "✕"} ${message}`;
  document.title = `${good ? "" : "✕ "}Strategy Gauntlet`;
}

// --- chart: paper equity against the S&P 500, both starting at 0% --------------------------------

/** The nearest round number above `rough`: 1, 2 or 5 times a power of ten. */
function tickStep(rough) {
  const power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].find((m) => m * power >= rough) * power;
}

function chart(name, f) {
  const [width, height, left, right, top, bottom] = [960, 240, 52, 12, 12, 26];
  const values = [...f.curve, ...f.sp500_curve].map((v) => v - 1);
  const step = tickStep(Math.max(0.01, Math.max(...values) - Math.min(...values)) / 4);
  const low = Math.floor(Math.min(...values) / step) * step;
  const high = Math.max(low + step, Math.ceil(Math.max(...values) / step) * step);
  const x = (i) => left + (i / (f.dates.length - 1)) * (width - left - right);
  const y = (v) => top + ((high - v) / (high - low)) * (height - top - bottom);
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", tabindex: 0,
    "aria-label": `${name} against the S&P 500 since ${f.dates[0]}` });
  for (let i = 0; i <= Math.round((high - low) / step); i++) {
    const v = low + step * i;
    root.append(svg("line", { class: "grid", x1: left, x2: width - right, y1: y(v), y2: y(v) }));
    root.append(svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, percent(v)));
  }
  root.append(svg("text", { x: left, y: height - 6 }, f.dates[0]));
  root.append(svg("text", { x: width - right, y: height - 6, "text-anchor": "end" }, f.dates.at(-1)));
  for (const [key, curve] of [["sp500", f.sp500_curve], ["strategy", f.curve]]) {
    const d = curve.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v - 1).toFixed(1)}`).join("");
    root.append(svg("path", { class: key, d }));
  }
  const cursor = svg("line", { class: "cursor", y1: top, y2: height - bottom, visibility: "hidden" });
  root.append(cursor);
  addTooltip(root, cursor, name, f, x, (px) =>
    Math.round(((px * width - left) / (width - left - right)) * (f.dates.length - 1)));
  return el("div", "", el("div", "legend", el("span", "", el("i", "key-strategy"), name),
    el("span", "", el("i", "key-sp500"), "S&P 500 with dividends")), root);
}

function addTooltip(root, cursor, name, f, x, indexAt) {
  const tip = document.getElementById("tip");
  let at = f.dates.length - 1;
  const show = (i) => {
    at = Math.min(f.dates.length - 1, Math.max(0, i));
    cursor.setAttribute("x1", x(at));
    cursor.setAttribute("x2", x(at));
    cursor.setAttribute("visibility", "visible");
    const row = (key, value, label) => el("div", "", el("i", key), el("b", "", percent(value - 1, 2)), ` ${label}`);
    tip.replaceChildren(el("div", "quiet", f.dates[at]), row("key-strategy", f.curve[at], name),
      row("key-sp500", f.sp500_curve[at], "S&P 500"));
    tip.hidden = false;
    const box = root.getBoundingClientRect();
    const px = box.left + (x(at) / 960) * box.width;
    const side = px > window.innerWidth / 2 ? -tip.offsetWidth - 12 : 12;
    tip.style.left = `${px + side + window.scrollX}px`;
    tip.style.top = `${box.top + window.scrollY + 16}px`;
  };
  const hide = () => {
    tip.hidden = true;
    cursor.setAttribute("visibility", "hidden");
  };
  root.addEventListener("pointermove", (e) => {
    const box = root.getBoundingClientRect();
    show(indexAt((e.clientX - box.left) / box.width));
  });
  root.addEventListener("pointerleave", hide);
  root.addEventListener("focus", () => show(at));
  root.addEventListener("blur", hide);
  root.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft") show(at - 1);
    if (e.key === "ArrowRight") show(at + 1);
  });
}

// --- sections --------------------------------------------------------------------------------

function tiles() {
  const paper = data.accounts.filter((a) => a.is_strategy && a.status === "active").length;
  const ready = data.strategies.filter((s) => s.label.startsWith("ready")).length;
  const tile = (value, label, note) => el("div", "card", el("div", "quiet", label),
    el("div", "tile-value", String(value)), el("div", "quiet", note));
  return el("div", "tiles",
    tile(data.attempts, "Attempts counted", "every one raises the bar"),
    tile(data.tested_here, "Tested by this machine", `${data.survivors} still alive`),
    tile(paper, "Strategies paper trading", "live prices, no real money"),
    tile(ready, "Ready for real money", ready ? "see below" : "nothing has earned it"));
}

function checkValue(name, value) {
  if (name === "days" || name === "round trips") return number(value, 0);
  return name === "p-value" ? number(value, 3) : percent(value, 2);
}

function account(a) {
  const f = a.forward;
  const needed = a.days_needed || 0;
  const card = el("div", "card", el("h3", "", a.strategy, " ",
    el("span", `tag ${a.status === "active" ? "plain" : "bad"}`, a.status)));
  if (!a.is_strategy) card.append(el("p", "quiet", "A check that fills, funding and records work. Not a strategy."));
  if (a.reason) card.append(el("p", "", a.reason));
  card.append(el("p", "", `$${a.equity.toFixed(2)} of $${a.bankroll}, started ${day(a.started)}. `
    + (a.positions.length ? `Holding ${a.positions.map((p) => `${p.coin} $${p.usd}`).join(", ")}.` : "Holding nothing.")));
  if (a.is_strategy) {
    const minimum = f && f.days_needed ? f.days_needed : Math.ceil(needed);
    card.append(el("p", "", `${f ? f.days : 0} days done. The result means nothing before about `
      + `${minimum || "an unknown number of"} days.`));
  }
  if (f) {
    card.append(el("p", "", `Since ${f.dates[0]}: ${percent(f.total_return, 2)}, S&P 500 ${percent(f.sp500_return, 2)}. `
      + `Worst drop ${percent(-f.max_drawdown)}. ${f.round_trips} finished trades.`), chart(a.strategy, f));
  }
  if (a.checks.length && a.is_strategy) {
    card.append(table([text("To become ready for real money"), num("Now"), num("Needed"), text("")],
      a.checks.map((c) => [c.name, checkValue(c.name, c.value), checkValue(c.name, c.limit),
        c.passed ? "✓ met" : "not yet"])));
  }
  if (a.comparison) card.append(comparison(a.comparison));
  return card;
}

function comparison(c) {
  const b = c.backtest || {};
  const row = (label, key, show) => [label, show(c.paper[key]), show(b[key])];
  const details = el("details", "", el("summary", "quiet", "Paper trading against the backtester on the same days"));
  details.append(table([text(""), num("Paper"), num("Backtester")], [
    row("Return", "return", (v) => percent(v, 2)), row("Round trips", "round_trips", (v) => number(v, 0)),
    row("Costs, $", "costs_usd", number), row("Funding, $", "funding_usd", number),
  ]));
  details.append(el("p", "quiet", `${c.paper.fills} fills, ${c.paper.refused} refused. Average slippage `
    + `${number(c.paper.slippage_bps, 1)} bps, typical quote age ${c.paper.median_quote_age_ms ?? "–"} ms.`));
  return details;
}

function strategyRow(s) {
  const d = s.development || {};
  const tag = s.label === "rejected" ? "tag bad" : s.label.startsWith("ready") ? "tag good" : "tag plain";
  const why = el("details", "", el("summary", "", s.reason ? `${s.reason.slice(0, 90)}${s.reason.length > 90 ? "…" : ""}` : "–"),
    el("p", "", s.reason), s.critic ? el("p", "", `The critic: ${s.critic}`) : null);
  return [s.title, el("span", tag, s.label), percent(d.total_return), percent(d.sp500_return),
    percent(-d.max_drawdown), percent(-d.sp500_max_drawdown), number(d.sharpe), number(d.sp500_sharpe),
    number(d.beta_btc), number(d.beta_sp500), why];
}

function strategies() {
  if (!data.strategies.length) return el("div", "card", "Nothing has been tested yet.");
  return el("div", "card", table([text("Strategy"), text("Label"), num("Return"), num("S&P 500"), num("Worst drop"),
    num("S&P drop"), num("Sharpe"), num("S&P Sharpe"), num("BTC beta"), num("S&P beta"), text("Why")],
  data.strategies.map(strategyRow)),
  el("p", "quiet", "Development history only, whole bankroll, after all costs. Passing here is not proof. "
    + `${data.locked_looks} looks at the locked history used; the next one must reach p ≤ ${number(data.next_locked_p, 4)}.`));
}

function healthTable() {
  return el("div", "card", table([text("Check"), text(""), text("Detail")],
    data.health.map((h) => [h.name, el("span", `tag ${h.ok ? "good" : "bad"}`, h.ok ? "✓ ok" : "✕ broken"), h.detail])));
}

function draw() {
  drawBanner();
  if (!data) return;
  const report = data.report ? el("pre", "", data.report.text) : "The first report has not been written yet.";
  document.getElementById("main").replaceChildren(
    tiles(),
    el("h2", "", "Paper trading"), ...(data.accounts.length ? data.accounts.map(account) : [el("div", "card", "No accounts yet.")]),
    el("h2", "", "Every strategy tested"), strategies(),
    el("h2", "", "Machine health"), healthTable(),
    el("h2", "", "Latest weekly report"), el("div", "card", report),
    el("p", "quiet", `Data collected ${new Date(data.t).toLocaleString()}. All dates are UTC.`));
}

async function refresh() {
  try {
    const response = await fetch("data.json", { cache: "no-store", signal: AbortSignal.timeout(30_000) });
    if (!response.ok) throw new Error(await response.text());
    data = await response.json();
    problem = "";
    draw();
  } catch (error) {
    problem = String(error.message || error);
    drawBanner();
  }
}

refresh();
setInterval(refresh, REFRESH_MS);
setInterval(drawBanner, 5_000);
