import { $, el } from "/static/common.js";

const W = 900, H = 280, LEFT = 44, RIGHT = 12, BOTTOM = 28, TOP = 14, WEEKS_BACK = 52, WEEKS_AHEAD = 8;
const Z80 = 1.28;

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
// Weekly demand as a line, the forecast dashed with a rough 80% range, and the same figures as a table.
export function chart(item, table) {
  const f = item.forecast, plan = item.plan, start = Math.max(0, f.weeks.length - WEEKS_BACK);
  const [weeks, past, sold, guess] = [f.weeks, f.demand, f.sold, f.estimated].map((list) => list.slice(start));
  if (!past.length) return [el("p", { textContent: "No full week of sales yet." })];
  const future = plan.expected.slice(0, WEEKS_AHEAD), all = past.length + future.length, rmse = f.backtest.rmse;
  const poisson = Math.sqrt(plan.weekly_demand), horizon = Math.max(1, Math.ceil(plan.protect_days / 7));
  const spread = rmse === null ? Math.max(1, poisson) : Math.max(rmse / Math.sqrt(horizon), poisson);
  const top = Math.max(1, ...past, ...future.map((v) => v + Z80 * spread)), rough = 10 ** Math.floor(Math.log10(top / 4)), step = [1, 2, 5, 10].map((k) => k * rough).find((k) => top / k <= 5), high = Math.ceil(top / step) * step;
  const x = (i) => LEFT + (i * (W - LEFT - RIGHT)) / Math.max(1, all - 1), y = (v) => H - BOTTOM - (v * (H - BOTTOM - TOP)) / high;
  const path = (points) => points.map(([a, v]) => `${a},${y(v)}`).join(" ");
  const node = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img", "aria-label": `Weekly demand for ${item.name}. The figures are in the table below.` });
  for (let v = 0; v <= high + step / 2; v += step) node.append(svg("line", { class: "grid", x1: LEFT, x2: W - RIGHT, y1: y(v), y2: y(v) }), svg("text", { x: LEFT - 8, y: y(v) + 4, "text-anchor": "end" }, Number(v.toPrecision(6)).toLocaleString(undefined, { notation: "compact" })));
  const every = Math.max(1, Math.ceil(past.length / (innerWidth < 680 ? 3 : 7)));
  for (let i = 0; i < past.length; i += every) node.append(svg("text", { x: x(i), y: H - 6, "text-anchor": i ? "middle" : "start" }, new Date(`${weeks[i]}T00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" })));
  const ahead = future.map((v, i) => [x(past.length + i), v]);
  node.append(svg("polygon", { class: "band", points: `${path(ahead.map(([a, v]) => [a, v + Z80 * spread]))} ${path(ahead.toReversed().map(([a, v]) => [a, Math.max(0, v - Z80 * spread)]))}` }),
    svg("polyline", { class: "line", points: path(past.map((v, i) => [x(i), v])) }), svg("polyline", { class: "line ahead", points: path([[x(past.length - 1), past.at(-1)], ...ahead]) }));
  past.forEach((v, i) => { if (guess[i]) node.append(svg("circle", { class: "guess", cx: x(i), cy: y(v), r: 4 })); });
  hover(node, { all, x, text: (i) => (i < past.length ? `Week to ${weeks[i]}\n${past[i].toFixed(0)} units${guess[i] ? ` wanted (estimate), ${sold[i]} sold` : ""}` : `Forecast, week ${i - past.length + 1}\n${future[i - past.length].toFixed(1)} units`) });
  const key = el("div", { className: "key" }, el("span", { textContent: "Demand" }), el("span", { className: "dash", textContent: "Forecast" }), el("span", { className: "area", textContent: "Rough 80% range for one week" }), guess.includes(true) && el("span", { className: "ring", textContent: "Estimated, was out of stock" }));
  const row = (...cells) => el("tr", {}, ...cells.map((textContent, i) => el("td", { textContent, className: i ? "num" : "" })));
  return [key, node, el("details", {}, el("summary", { textContent: "Show the figures" }), table(["Week to", "#Sold", "#Demand"], [...past.map((v, i) => row(weeks[i], sold[i], v.toFixed(1))), ...future.map((v, i) => row(`Forecast, week ${i + 1}`, "", v.toFixed(1)))]))];
}
function hover(node, { all, x, text }) {
  const cursor = svg("line", { class: "cursor", y1: TOP, y2: H - BOTTOM, visibility: "hidden" }), tip = $("tip");
  node.append(cursor);
  node.onpointermove = (e) => {
    const box = node.getBoundingClientRect(), at = ((e.clientX - box.left) * W) / box.width - LEFT;
    const i = Math.max(0, Math.min(all - 1, Math.round(at / ((W - LEFT - RIGHT) / Math.max(1, all - 1)))));
    for (const name of ["x1", "x2"]) cursor.setAttribute(name, x(i));
    cursor.setAttribute("visibility", "visible");
    tip.textContent = text(i); tip.hidden = false;
    tip.style.left = `${Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8)}px`; tip.style.top = `${e.clientY + 14}px`;
  };
  node.onpointerleave = () => { tip.hidden = true; cursor.setAttribute("visibility", "hidden"); };
}
