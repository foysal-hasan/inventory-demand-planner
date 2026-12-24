import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";
import { chart } from "./chart.js";

const PREFIX = "/inventory-demand-planner", POLL_MS = 1500, PAGE = 50;
const LEVELS = { urgent: "Urgent", decide: "Decide", watch: "Watch" };
const api = (path, ...rest) => call(PREFIX + path, ...rest);
const money = (n) => Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const whole = (n) => n.toLocaleString(undefined, { maximumFractionDigits: 0 });
const units = (n) => n.toLocaleString(undefined, { maximumFractionDigits: 3 });
const pct = (n) => `${Math.round(n * 100)}%`;
const p = (textContent, className = "") => el("p", { textContent, className });
const num = (textContent) => el("td", { className: "num", textContent });
const input = (props) => el("input", { type: "number", min: 0, step: "any", required: true, ...props });
const pause = (ms) => new Promise((done) => setTimeout(done, ms));
const itemLink = (id, name) => el("a", { href: `#products/${id}`, textContent: name });
const STALE_DAYS = 14;
let budget = "", filter = "", turn = 0;

function table(heads, rows) {
  return el("div", { className: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { scope: "col", textContent: h.replace("#", ""), className: h.startsWith("#") ? "num" : "" })))), el("tbody", {}, ...rows)));
}
// Shows a list page by page: `draw` turns the entries read so far into nodes.
async function pages(load, draw) {
  const box = el("div"), all = [];
  const more = async () => {
    const next = await load(all.at(-1)?.id);
    all.push(...next);
    box.replaceChildren(...draw(all), ...(next.length === PAGE ? [el("div", { className: "row" }, action("Show more", (e) => busy(e.target, "Loading…", more)))] : []));
  };
  await more();
  return box;
}

const daysOld = (day) => Math.floor((Date.now() - new Date(`${day}T00:00`)) / 86400000);
// Old sales make a plan that looks as certain as a fresh one.
const asOf = (day) => (daysOld(day) > STALE_DAYS ? p(`The last sales are from ${day}, ${daysOld(day)} days ago. Add newer sales and count your stock before you order.`, "note") : p(`Based on sales up to ${day}.`, "soft"));

// Today
async function today(shop) {
  const [s, notes, problems] = await Promise.all([api("/summary"), api("/notes?limit=1"), pages((after) => api(`/problems?limit=${PAGE}${after ? `&after=${after}` : ""}`), (all) => (all.length ? all.map(problem) : [p("Every product is within its normal range.")]))]);
  const figure = (value, label) => el("div", {}, el("b", { textContent: value }), label);
  const accuracy = s.error_vs_average === null ? "There is not enough history yet to test the forecasts." : `On recent weeks kept aside for testing, forecasts for ${s.tested_products} products were ${Math.abs(Math.round(s.error_vs_average * 100))}% ${s.error_vs_average <= 0 ? "closer" : "further off"} than a plain 4-week average.`;
  const note = el("div", { ariaLive: "polite" }), write = action("Write a buying note with Claude", () => busy(write, "Claude is writing…", async () => { await followNote(await api("/notes", "POST"), note); }));
  write.title = "Sends the open decisions and the order totals to Claude";
  if (notes[0]?.status === "working") followNote(notes[0], note).catch((e) => say(e.message, true)); else if (notes[0]) showNote(notes[0], note);
  return [el("h1", { textContent: s.urgent ? `${s.urgent} ${s.urgent === 1 ? "product needs" : "products need"} action today` : "Nothing urgent today" }), p(`${s.products} products. ${accuracy}`, "soft"), asOf(shop.last_day),
    el("div", { className: "figures" }, figure(whole(s.to_order), "products to order"), figure(money(s.order_value), "suggested orders"), figure(money(s.stock_value), "stock at cost"), figure(money(s.slow_cash), "cash in slow stock")),
    el("div", { className: "row" }, el("a", { className: "button main", href: "#buy", textContent: "See what to buy" }), write), note, el("h2", { textContent: "Needs a decision" }), problems];
}
const problem = (x) => el("article", { className: "case" }, el("span", { className: `level ${x.level}`, textContent: LEVELS[x.level] }), el("div", {}, el("h3", {}, itemLink(x.item_id, x.name), `: ${x.label.toLowerCase()}`), p(x.why), p(x.action, "soft")), el("span", { className: "num", textContent: Number(x.money) ? `${money(x.money)} at stake` : "" }));
async function followNote(note, box) {
  while (note.status === "working") { box.replaceChildren(p("Claude is writing a buying note…", "note")); await pause(POLL_MS); note = await api(`/notes/${note.id}`); }
  showNote(note, box);
}
function showNote(n, box) {
  if (n.error) return box.replaceChildren(p(`No buying note: ${n.error}`, "note"));
  const removed = n.removed.length && el("details", {}, el("summary", { textContent: `${n.removed.length} AI sentence(s) removed because they failed checks` }), el("ul", {}, ...n.removed.map((r) => el("li", { textContent: `“${r.text}” ${r.why}` }))));
  box.replaceChildren(el("h3", { textContent: `Buying note by Claude, ${new Date(n.created_at).toLocaleString()}` }), p(n.sentences.map((s) => s.text).join(" ") || "No sentence passed the check."), ...(removed ? [removed] : []));
}

// Buy
async function buy(shop) {
  const query = budget === "" ? "" : `?budget=${encodeURIComponent(budget)}`, plan = await api(`/plan${query}`);
  const box = input({ value: budget, required: false });
  const form = el("form", { className: "row" }, el("label", {}, "Budget, optional", box), el("button", { textContent: "Apply" }), el("a", { className: "button", href: `/api/v1${PREFIX}/plan.csv${query}`, textContent: "Download CSV" }));
  form.onsubmit = (e) => { e.preventDefault(); budget = box.value; render(); };
  const parts = [el("h1", { textContent: "What to buy" }), p("Change any quantity before you mark an order as placed. Nothing is sent to the supplier.", "soft"), asOf(shop.last_day), form];
  if (plan.orders.length) parts.push(p(`${money(plan.total)} in ${plan.orders.length} ${plan.orders.length === 1 ? "order" : "orders"}`), ...plan.orders.map((o) => orderForm(o, plan.planning)));
  else parts.push(p(budget === "" ? "No product has reached its reorder point." : "Nothing fits in this budget."));
  if (plan.deferred.length) parts.push(el("h2", { textContent: "Left out because of the budget" }), table(["Product", "#Units", "#Cost", "#Risk of running out"], plan.deferred.map((d) => el("tr", {}, el("td", {}, itemLink(d.item_id, d.name)), num(units(d.units)), num(money(d.cost)), num(pct(d.stockout_risk))))));
  return parts;
}
function orderForm(o, outOfDate) {
  const total = el("strong"), inputs = [], minimum = Number(o.minimum);
  const update = () => { const sum = inputs.reduce((a, [x, i]) => a + Number(x.unit_cost) * (Number(i.value) || 0), 0); total.textContent = `${money(sum)}${sum < minimum - 0.005 ? ` (minimum ${money(minimum)})` : ""}`; };
  const rows = o.lines.map((x) => {
    const box = input({ value: x.units, ariaLabel: `Units of ${x.name}`, oninput: update });
    inputs.push([x, box]);
    return el("tr", {}, el("td", {}, itemLink(x.item_id, x.name)), el("td", { className: "num" }, box), num(money(x.unit_cost)), num(pct(x.stockout_risk)), el("td", { className: "why", textContent: x.why }));
  });
  update();
  const place = action("Mark as placed", () => busy(place, "Saving…", async () => {
    const lines = inputs.map(([x, i]) => ({ sku: x.sku, units: Number(i.value) })).filter((l) => l.units > 0);
    if (!lines.length) throw new Error("Enter at least one quantity.");
    await api("/orders", "POST", { supplier_id: o.supplier_id, revision: o.revision, lines });
    await render();
    return `Order for ${o.supplier} recorded. Mark it as received on the Orders page when it arrives.`;
  }), "main");
  place.disabled = outOfDate; // Otherwise the units just ordered could be ordered twice.
  return el("section", { className: "order" }, el("div", { className: "head" }, el("h2", { textContent: o.supplier }), el("span", {}, total, `, arrives in about ${o.lead_days} days`)), o.note && p(o.note, "note"), table(["Product", "#Units", "#Unit cost", "#Risk of running out", "Why"], rows), el("div", { className: "row" }, place));
}

// Products
async function products() {
  const box = el("input", { type: "search", value: filter, maxLength: 200 }), body = el("div");
  const heads = ["Product", "Supplier", "#On hand", "#On order", "#Sells a week", "#Days of cover", "#Reorder at", "#Order"];
  const row = (i) => {
    const plan = i.plan, figures = plan ? [plan.weekly_demand.toFixed(1), plan.cover_days === null ? "no sales" : whole(plan.cover_days), whole(plan.reorder_at), plan.order_units ? units(plan.order_units) : ""] : ["…", "…", "…", "…"];
    return el("tr", {}, el("td", {}, itemLink(i.id, i.name)), el("td", { textContent: i.supplier }), num(units(i.on_hand)), num(units(i.on_order)), ...figures.map(num));
  };
  const load = async () => body.replaceChildren(await pages((after) => api(`/items?${new URLSearchParams({ search: filter, limit: PAGE, ...(after && { after }) })}`), (all) => [all.length ? table(heads, all.map(row)) : p("No product matches.")]));
  const form = el("form", { className: "row", role: "search" }, el("label", {}, "Name, code or supplier", box), el("button", { textContent: "Find" }));
  form.onsubmit = (e) => { e.preventDefault(); filter = box.value; busy(e.submitter, "Searching…", load); };
  await load();
  return [el("h1", { textContent: "Products" }), form, body];
}
async function product(id) {
  const i = await api(`/items/${id}`), plan = i.plan, f = i.forecast;
  const stock = input({ value: i.on_hand }), adjust = input({ min: -100, max: 300, step: 1, value: i.adjust_pct });
  const form = el("form", { className: "row" }, el("label", {}, "Counted stock", stock), el("label", {}, "Adjust forecast by %", adjust), el("button", { className: "main", textContent: "Save" }));
  form.onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Saving…", async () => { await api(`/items/${id}`, "PATCH", { revision: i.revision, on_hand: Number(stock.value), adjust_pct: Number(adjust.value) }); await render(); return "Saved."; }); };
  const parts = [el("p", {}, el("a", { href: "#products", textContent: "All products" })), el("h1", { textContent: i.name }), p(`${i.sku}, ${i.supplier}, cost ${money(i.unit_cost)}, price ${money(i.price)}`, "soft"),
    ...i.problems.map((x) => el("p", {}, el("span", { className: `level ${x.level}`, textContent: `${x.label}. ` }), `${x.why} ${x.action}`))];
  if (plan && f) parts.push(el("h2", { textContent: "Weekly demand and forecast" }), ...chart(i, table), p(`Method: ${f.model_name}. ${tested(f.backtest)}`),
    el("div", { className: "sum" }, el("h3", { textContent: plan.order_units ? `Order ${units(plan.order_units)} units` : "No order needed" }), p(`Expected demand for ${plan.protect_days} days (delivery plus time to the next review): ${plan.need} units.`), p(`Safety stock for uncertain demand and delivery: ${plan.safety_stock} units.`),
      p(`Reorder at ${plan.need} + ${plan.safety_stock} = ${plan.reorder_at}. You have ${units(i.on_hand)} on hand and ${units(i.on_order)} on order. An order fills up to ${plan.target}, in packs of ${i.pack_size}${i.min_order_qty ? `, at least ${i.min_order_qty}` : ""}.`)));
  return [...parts, el("h2", { textContent: "Correct the figures" }), p("Use the adjustment for things the sales history cannot know, such as a fair or a planned promotion. It stays until you set it back to 0.", "soft"), form];
}
function tested(b) {
  if (!b.folds) return "There is too little history to test this forecast.";
  const result = b.wape === null ? "there was no demand to predict." : `it missed by ${pct(b.wape)} of demand, and stock at the reorder point would have been enough in ${pct(b.coverage)} of them.`;
  return `Tested on ${b.folds} recent periods that were not used to choose the method: ${result} Average error ${b.error.toFixed(1)} units, against ${b.baseline.toFixed(1)} for a plain 4-week average.`;
}

// Orders
async function orders() {
  const close = (o, path, text, done, className) => action(text, (e) => busy(e.target, "Saving…", async () => { await api(`/orders/${o.id}/${path}`, "POST"); await render(); return done; }), className);
  const order = (o) => el("section", { className: "order" }, el("div", { className: "head" }, el("h2", { textContent: o.supplier }), el("span", { textContent: `${o.status}, ${money(o.total)}` })), el("small", { textContent: `Recorded ${new Date(o.placed_at).toLocaleDateString()} by ${o.placed_by}${o.closed_at ? `, ${o.status} ${new Date(o.closed_at).toLocaleDateString()} by ${o.closed_by}` : ""}` }),
    table(["Product", "#Units", "#Unit cost"], o.lines.map((x) => el("tr", {}, el("td", {}, itemLink(x.item_id, x.name)), num(units(x.units)), num(money(x.unit_cost))))), o.status === "placed" && el("div", { className: "row" }, close(o, "receive", "Received in full", "Stock updated.", "main"), close(o, "cancel", "Cancel order", "Order cancelled.")));
  return [el("h1", { textContent: "Orders" }), await pages((before) => api(`/orders?limit=${PAGE}${before ? `&before=${before}` : ""}`), (all) => (all.length ? all.map(order) : [p("No orders yet. Record one from the Buy page.")]))];
}

// Setup
const COLUMNS = { items: "Items: sku, name, supplier, unit_cost, price, on_hand (on_order, pack_size, min_order_qty)", suppliers: "Suppliers: supplier, lead_days (lead_days_sd, min_order_value)", sales: "Daily sales: date, sku, units (in_stock 1 or 0)" };
const RULES = { service_level: ["Service level, 0.5 to 0.995", 0.005], review_days: ["Days between reviews", 1], cover_days: ["Extra days each order should cover", 1], max_cover_days: ["Most days of stock you want to hold", 1] };
function importForm(replace, label, sure) {
  const files = Object.keys(COLUMNS).map((name) => el("input", { type: "file", name, accept: ".csv,text/csv", required: replace }));
  const form = el("form", {}, el("div", { className: "fields" }, ...files.map((f) => el("label", {}, COLUMNS[f.name], f))), el("button", { className: "main", textContent: label }));
  form.onsubmit = (e) => {
    e.preventDefault();
    if (!sure()) return;
    const data = new FormData(); data.append("replace", replace);
    for (const f of files) if (f.files[0]) data.append(f.name, f.files[0]);
    busy(e.submitter, "Sending the files…", async () => { await api("/imports", "POST", data); await render(); });
  };
  return form;
}
async function setup() {
  const [shop, rules] = await Promise.all([api("/shop"), api("/settings")]), loaded = shop.last_day !== null;
  const sure = () => !loaded || confirm("Delete all products, sales and orders, and start again?");
  const sample = action("Load an invented shop", (e) => { if (sure()) busy(e.target, "Loading…", async () => { await api("/imports/sample", "POST"); await render(); }); });
  const start = [importForm(true, loaded ? "Replace everything" : "Load my shop", sure), el("div", { className: "row" }, sample)];
  const privacy = p("Column names in brackets are optional. Three years of sales are kept. A buying note sends the open decisions and order totals to Claude; nothing else leaves this service.", "soft");
  if (!loaded) return [el("h1", { textContent: "Start with your shop data" }), p("Add three CSV files."), ...start, privacy];
  const boxes = Object.entries(RULES).map(([name, [, step]]) => [name, input({ step, value: rules[name] })]);
  const form = el("form", {}, el("div", { className: "fields" }, ...boxes.map(([name, box]) => el("label", {}, RULES[name][0], box))), el("button", { className: "main", textContent: "Save rules" }));
  form.onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Saving…", async () => { await api("/settings", "PUT", Object.fromEntries(boxes.map(([name, box]) => [name, Number(box.value)]))); await render(); return "Rules saved."; }); };
  const suppliers = await pages((after) => api(`/suppliers?limit=${PAGE}${after ? `&after=${after}` : ""}`), (all) => [table(["Supplier", "#Delivery days", "#Usual variation in days", "#Minimum order", ""], all.map(supplierRow))]);
  return [el("h1", { textContent: "Setup" }), p(`Sales up to ${shop.last_day}.${shop.updated_by ? ` Last changed by ${shop.updated_by}.` : ""}`, "soft"), el("h2", { textContent: "Add or correct data" }), p("Choose one or more files. New rows are added and known rows are corrected. Optional columns that you leave out keep their value. A day without a sales row counts as no sales, so send the sales of all products for the same days. New sales do not change the stock on hand: count it, or include on_hand in the items file."), importForm(false, "Add files", () => true), privacy,
    el("h2", { textContent: "Planning rules" }), form, el("h2", { textContent: "Suppliers" }), suppliers, el("h2", { textContent: "Start again" }), ...start];
}
function supplierRow(s) {
  const boxes = [["lead_days", "Delivery days"], ["lead_days_sd", "Variation in days"], ["min_order_value", "Minimum order"]].map(([name, label]) => [name, input({ value: s[name], ariaLabel: `${label}, ${s.name}` })]);
  const save = action("Save", () => busy(save, "Saving…", async () => { Object.assign(s, await api(`/suppliers/${s.id}`, "PUT", { revision: s.revision, ...Object.fromEntries(boxes.map(([name, box]) => [name, Number(box.value)])) })); follow(); return `${s.name} saved.`; }));
  save.setAttribute("aria-label", `Save ${s.name}`);
  return el("tr", {}, el("td", { textContent: s.name }), ...boxes.map(([, box]) => el("td", { className: "num" }, box)), el("td", {}, save));
}

// Files are read and plans calculated in the background: say so, and draw the page again when that is done.
async function follow() {
  const mine = turn;
  let waited = false;
  for (;;) {
    const shop = await api("/shop");
    if (mine !== turn) return;
    const text = shop.importing ? "Reading your files…" : shop.planning ? "Calculating forecasts and plans. The figures below may be out of date." : shop.import_error && location.hash === "#setup" ? `The last files were not used: ${shop.import_error}` : shop.plan_error ?? "";
    $("state").replaceChildren(text, ...(shop.plan_error && !shop.planning ? [" ", action("Calculate again", (e) => busy(e.target, "Starting…", async () => { await api("/plan", "POST"); await render(); }), "link")] : []));
    $("state").hidden = !text;
    if (!shop.importing && !shop.planning) break;
    waited = true;
    await pause(POLL_MS);
  }
  if (waited && mine === turn) await render();
}

const VIEWS = { today, buy, products, orders, setup };
async function render() {
  const mine = ++turn, [name, id] = location.hash.slice(1).split("/"), key = VIEWS[name] ? name : "today";
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${key}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  $("tip").hidden = true;
  const shop = await api("/shop");
  if (mine !== turn) return;
  if (!shop.last_day && key !== "setup") { location.hash = "#setup"; return; }
  const parts = await (key === "products" && id ? product(id) : VIEWS[key](shop));
  if (mine !== turn) return;
  $("view").replaceChildren(...parts);
  follow().catch((e) => say(e.message, true));
}
async function route() {
  say("Loading…");
  try { await render(); say(""); } catch (e) { $("view").replaceChildren(); say(e.message, true); }
}
addEventListener("hashchange", () => { scrollTo(0, 0); route().then(() => $("view").focus({ preventScroll: true })); });
showUser().then(route, (e) => say(e.message, true));
