// The graph's schema as a dialog: one node per label and one arrow per relationship type between
// two labels, as the store describes itself (segue/schema.py). A click on either shows what the
// store says about it: how many there are, the properties with their types, the indexes.

const SVG = "http://www.w3.org/2000/svg";
const TITLE = "The graph's schema";
const VERDICT = "The store describes itself: its schema procedures name the labels, the arrows between them and the properties, "
  + "SHOW INDEXES the indexes, and one count per label and per arrow gives the numbers.";
// The mark of everything on the page that asks the graph.
const MARK = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.5 5 12.5 3.5 9 12.5z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><circle cx="3.5" cy="5" r="2.3" fill="currentColor"/><circle cx="12.5" cy="3.5" r="2.3" fill="currentColor"/><circle cx="9" cy="12.5" r="2.3" fill="currentColor"/></svg>';

// Where each label sits, on a sheet of 860 by 730. A show is in the middle. To its right are its
// two shapes: the star (Show, PLAYED, Track, BY, Artist) and the line (Show, HAS, Play, NEXT,
// Play), with what is known about an artist beside it. To its left, above, who made the show and
// where it aired; below, what it sounds like.
const SHEET = { w: 860, h: 730 };
const PLACES = {
  Station: [48, 118], Host: [215, 84], Series: [72, 294],
  Show: [305, 358],
  Mood: [66, 462], Style: [108, 640], Genre: [270, 676],
  Play: [465, 160], Track: [465, 562],
  Artist: [605, 362], Country: [605, 104], Tag: [605, 626],
  Listener: [452, 690],     // there from the first like on
};
const GAP = 3;       // between a node and the arrows that leave and reach it
const SPREAD = 70;   // how far apart arrows between the same two labels are pushed
// A loop, seen from the middle of its node: half the angle between its two ends, and half the angle it opens to.
const FOOT = 0.28, BULGE = 0.42;

const number = (n) => n.toLocaleString("en");
const types = (property) => property.types.join(" | ");
const pattern = (r) => [`(:${r.from})`, `-[:${r.type}]->`, `(:${r.to})`];

function make(space, tag, attrs = {}, ...children) {
  const e = space ? document.createElementNS(space, tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === "text") e.textContent = value;
    else e.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child != null && child !== false) e.append(child);
  return e;
}
const h = (tag, attrs, ...children) => make(null, tag, attrs, ...children);
const s = (tag, attrs, ...children) => make(SVG, tag, attrs, ...children);

// ---------- where things go

const at = (p) => `${p.x.toFixed(1)} ${p.y.toFixed(1)}`;
const polar = (c, angle, far) => ({ x: c.x + far * Math.cos(angle), y: c.y + far * Math.sin(angle) });
// The point `far` along the way from a to b.
function toward(a, b, far) {
  const length = Math.hypot(b.x - a.x, b.y - a.y) || 1;
  return { x: a.x + ((b.x - a.x) / length) * far, y: a.y + ((b.y - a.y) / length) * far };
}
// An arrow's head: its tip, and the point the arrow comes from.
function head(tip, from) {
  const back = toward(tip, from, 8), dx = (tip.y - back.y) * 0.42, dy = (back.x - tip.x) * 0.42;
  return `M${at(tip)}L${at({ x: back.x + dx, y: back.y + dy })}L${at({ x: back.x - dx, y: back.y - dy })}Z`;
}

// A circle for every label. Its size hints at how many nodes there are (4 stations, 38,449 plays),
// and it is never smaller than its name. A label nobody planned for takes the seat on an oval
// around the sheet that is farthest from everything placed so far.
function place(nodes, widthOf) {
  const placed = new Map();
  const circle = (n, x, y) => placed.set(n.label, { x, y, r: Math.max(24 + 4 * Math.log10(n.count + 1), widthOf(n.label) / 2 + 5) });
  const unplanned = nodes.filter((n) => !PLACES[n.label]);
  for (const n of nodes) if (PLACES[n.label]) circle(n, ...PLACES[n.label]);
  const count = Math.max(24, 2 * unplanned.length);
  const seats = Array.from({ length: count }, (_, k) => {
    const angle = (k / count) * 2 * Math.PI - Math.PI / 2;
    return { x: SHEET.w * (0.5 + 0.44 * Math.cos(angle)), y: SHEET.h * (0.5 + 0.44 * Math.sin(angle)) };
  });
  for (const n of unplanned) {
    const room = (seat) => Math.min(1e9, ...[...placed.values()].map((p) => Math.hypot(p.x - seat.x, p.y - seat.y) - p.r));
    const seat = seats.reduce((best, next) => (room(next) > room(best) ? next : best));
    circle(n, seat.x, seat.y);
  }
  return placed;
}

// The line, head and place for the type of every arrow. Arrows between the same two labels, in
// either direction, bend apart. Arrows from a label to itself are loops, fanned out on the side
// of the node where no other arrow leaves.
function route(relationships, placed) {
  const pairs = new Map();
  for (const r of relationships) {
    const key = [r.from, r.to].sort().join("\n");
    pairs.set(key, [...(pairs.get(key) || []), r]);
  }
  const routes = new Map();
  for (const [key, group] of pairs) {
    const [low, high] = key.split("\n").map((label) => placed.get(label));
    if (low === high) {
      const free = freeSide(group[0].from, relationships, placed);
      const step = Math.min(2 * FOOT + 11 / low.r, free.room / (group.length + 1));   // feet of two loops stay 11 apart
      group.forEach((r, k) => routes.set(r, loop(low, free.angle + (k - (group.length - 1) / 2) * step)));
      continue;
    }
    const length = Math.hypot(high.x - low.x, high.y - low.y) || 1;
    const aside = { x: -(high.y - low.y) / length, y: (high.x - low.x) / length };
    group.forEach((r, n) => {
      const k = n - (group.length - 1) / 2, a = placed.get(r.from), b = placed.get(r.to);
      const bend = { x: (low.x + high.x) / 2 + aside.x * k * SPREAD, y: (low.y + high.y) / 2 + aside.y * k * SPREAD };
      const start = toward(a, bend, a.r + GAP), tip = toward(b, bend, b.r + GAP), end = toward(tip, bend, 7);
      // The types of arrows side by side are written at different heights, so that they do not meet.
      const t = Math.min(0.8, Math.max(0.2, 0.5 + 0.2 * k)), u = 1 - t;
      routes.set(r, {
        line: k ? `M${at(start)}Q${at(bend)} ${at(end)}` : `M${at(start)}L${at(end)}`,
        head: head(tip, bend),
        text: { x: u * u * start.x + 2 * u * t * bend.x + t * t * end.x, y: u * u * start.y + 2 * u * t * bend.y + t * t * end.y },
        anchor: "middle",
      });
    });
  }
  return routes;
}

// The widest angle around a node that no arrow to another node crosses: its middle, and its width.
function freeSide(label, relationships, placed) {
  const me = placed.get(label);
  const others = relationships.filter((r) => r.from !== r.to && (r.from === label || r.to === label))
    .map((r) => placed.get(r.from === label ? r.to : r.from));
  const angles = [...new Set(others)].map((p) => Math.atan2(p.y - me.y, p.x - me.x)).sort((a, b) => a - b);
  if (!angles.length) return { angle: -Math.PI / 2, room: 2 * Math.PI };
  let best = { angle: 0, room: -1 };
  angles.forEach((angle, k) => {
    const next = k + 1 < angles.length ? angles[k + 1] : angles[0] + 2 * Math.PI;
    if (next - angle > best.room) best = { angle: (angle + next) / 2, room: next - angle };
  });
  return best;
}

// A loop that leaves the node on one side of `angle` and comes back on the other, with its type
// written beyond it.
function loop(node, angle) {
  const near = node.r + GAP, far = node.r + 68;
  const start = polar(node, angle - FOOT, near), tip = polar(node, angle + FOOT, near);
  const out = polar(node, angle - BULGE, far), back = polar(node, angle + BULGE, far), end = toward(tip, back, 7);
  // How far from the middle of the node the curve gets: its point halfway.
  const reach = 0.25 * near * Math.cos(FOOT) + 0.75 * far * Math.cos(BULGE);
  const cos = Math.cos(angle), sideways = Math.abs(cos) > 0.4;
  return {
    line: `M${at(start)}C${at(out)} ${at(back)} ${at(end)}`,
    head: head(tip, back),
    text: polar(node, angle, reach + (sideways ? 8 : 13)),
    anchor: !sideways ? "middle" : cos > 0 ? "start" : "end",
  };
}

// ---------- the dialog

let shown = null;   // the dialog while it is open: there is one at most

// Opens the schema dialog. `api(path)` resolves to the JSON of a GET (use api("/api/schema")).
// `onStatement({title, cypher, ms, verdict})` hands the page the Cypher that produced the schema.
export async function openSchema({ api, onStatement } = {}) {
  if (shown?.open) return;
  const title = h("h2", { id: "schema-title" });
  title.innerHTML = MARK;
  title.append(TITLE);
  const close = h("button", { class: "schema-x", type: "button", "aria-label": "Close", text: "×" });
  const numbers = h("p", { class: "schema-numbers" });
  const body = h("div", { class: "schema-body" }, h("p", { class: "schema-said", text: "Asking the graph…" }));
  // The frame fills the dialog, so a click that lands on the dialog itself is one on the backdrop.
  const dialog = h("dialog", { class: "schema", "aria-labelledby": "schema-title" },
    h("div", { class: "schema-frame" }, h("header", {}, title, close), numbers, body));
  let pressed = null;
  dialog.addEventListener("pointerdown", (event) => { pressed = event.target; });
  dialog.addEventListener("click", (event) => { if (event.target === dialog && pressed === dialog) dialog.close(); });
  // The page has keys of its own (space plays, Escape closes a card). None of them is meant while this is open.
  dialog.addEventListener("keydown", (event) => event.stopPropagation());
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (shown === dialog) shown = null;
  });
  close.addEventListener("click", () => dialog.close());
  document.body.append(dialog);
  shown = dialog;
  dialog.showModal();

  let schema;
  try {
    schema = await api("/api/schema");
    if (!Array.isArray(schema?.nodes) || !Array.isArray(schema.relationships)) throw new Error("not a schema");
  } catch {
    body.replaceChildren(h("p", { class: "schema-said", text: "The app did not answer." }));
    return;
  }
  if (!dialog.open) return;   // closed while the answer was on its way
  draw(schema, numbers, body);
  onStatement?.({ title: TITLE, cypher: schema.cypher, ms: schema.ms, verdict: VERDICT });
}

function draw({ nodes, relationships }, numbers, body) {
  // Every node has one label and every relationship is on one arrow, so the counts add up to the totals.
  const sum = (list) => list.reduce((total, one) => total + one.count, 0);
  const said = [[nodes.length, "labels"], [new Set(relationships.map((r) => r.type)).size, "relationship types"],
    [sum(nodes), "nodes"], [sum(relationships), "relationships"]];
  numbers.replaceChildren(...said.flatMap(([n, what], k) => [k ? " · " : "", h("b", { text: number(n) }), ` ${what}`]));

  const sheet = s("g");
  const svg = s("svg", { class: "schema-diagram", role: "group", "aria-label": "The schema as a diagram", viewBox: `0 0 ${SHEET.w} ${SHEET.h}` }, sheet);
  const detail = h("div", { class: "schema-detail", "aria-live": "polite" });
  const legend = relationships.some((r) => r.derived) && h("p", { class: "schema-legend" },
    s("svg", { viewBox: "0 0 30 8", width: 30, height: 8, "aria-hidden": "true" }, s("path", { d: "M1 4H29" })), "derived by the loader");
  body.replaceChildren(h("div", { class: "schema-pane" }, svg, legend), detail);

  // The page is there by now, so a name can be measured before its circle is drawn.
  const probe = sheet.appendChild(s("text", { class: "schema-label", visibility: "hidden" }));
  const placed = place(nodes, (text) => { probe.textContent = text; return probe.getComputedTextLength(); });
  probe.remove();
  const routes = route(relationships, placed);

  const drawn = new Map();   // a label or a relationship to its element
  const choose = (what) => {
    for (const [one, e] of drawn) {
      e.setAttribute("aria-pressed", String(one === what));
      // A label's arrows are marked with it, and an arrow's two labels.
      e.classList.toggle("schema-near", one !== what && (what.label ? one.from === what.label || one.to === what.label
        : one.label === what.from || one.label === what.to));
    }
    detail.replaceChildren(...(what.label ? aboutLabel(what) : aboutArrow(what, relationships)).filter(Boolean));
    detail.scrollTop = 0;
  };
  const button = (what, name, ...children) => {
    const g = s("g", { tabindex: 0, role: "button", "aria-label": name, "aria-pressed": "false" }, s("title", { text: name }), ...children);
    g.addEventListener("click", () => choose(what));
    g.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      choose(what);
    });
    drawn.set(what, g);
    return g;
  };
  // Labels first, so that the tab key goes through them before the arrows.
  for (const n of nodes) {
    const p = placed.get(n.label);
    const g = button(n, `${n.label}: ${number(n.count)} ${n.count === 1 ? "node" : "nodes"}`,
      s("circle", { r: p.r.toFixed(1) }), s("text", { class: "schema-label", y: -2, text: n.label }), s("text", { class: "schema-count", y: 12, text: number(n.count) }));
    g.setAttribute("class", "schema-node");
    g.setAttribute("transform", `translate(${p.x} ${p.y})`);
    sheet.append(g);
  }
  for (const r of relationships) {
    const way = routes.get(r);
    const g = button(r, `${pattern(r).join("")}: ${number(r.count)} ${r.count === 1 ? "relationship" : "relationships"}${r.derived ? ", derived by the loader" : ""}`,
      s("path", { class: "schema-hit", d: way.line }), s("path", { class: "schema-line", d: way.line }), s("path", { class: "schema-head", d: way.head }),
      s("text", { class: "schema-type", x: way.text.x.toFixed(1), y: way.text.y.toFixed(1), dy: ".35em", "text-anchor": way.anchor, text: r.type }));
    g.setAttribute("class", r.derived ? "schema-arrow schema-derived" : "schema-arrow");
    sheet.append(g);
  }
  // The sheet is cut to what was drawn, so nothing is lost at an edge and nothing is small for no reason.
  const box = sheet.getBBox(), w = Math.max(box.width + 24, 520), height = Math.max(box.height + 24, 400);
  svg.setAttribute("viewBox", `${(box.x + box.width / 2 - w / 2).toFixed(1)} ${(box.y + box.height / 2 - height / 2).toFixed(1)} ${w.toFixed(1)} ${height.toFixed(1)}`);

  const first = nodes.find((n) => n.label === "Show");
  if (first) choose(first);
  else detail.replaceChildren(h("p", { class: "schema-hint", text: "Choose a label or an arrow to see what the store says about it." }));
}

// ---------- what the store says about one label or one arrow

function properties(list, owner) {
  if (!list.length) return [h("h4", { text: "Properties" }), h("p", { class: "schema-none", text: "None." })];
  return [h("h4", {}, "Properties ", h("span", { text: list.length })),
    h("ul", {}, list.map((p) => h("li", {}, h("span", { class: "schema-name", text: p.name }),
      h("span", { class: "schema-kind" }, h("code", { text: types(p) }), !p.mandatory && h("i", { title: `not on every ${owner}`, text: "optional" })))))];
}

function indexes(list) {
  if (!list.length) return [h("h4", { text: "Indexes" }), h("p", { class: "schema-none", text: "None." })];
  return [h("h4", {}, "Indexes ", h("span", { text: list.length })),
    h("ul", {}, list.map((x) => h("li", {}, h("span", { class: "schema-name", text: x.name }),
      h("span", { class: "schema-kind" }, h("code", { text: x.type }), x.unique && h("i", { text: "unique" })),
      h("span", { class: "schema-on", text: `on ${x.properties.join(", ")}` }))))];
}

function aboutLabel(n) {
  return [h("h3", {}, h("i", { class: "schema-dot" }), n.label),
    h("p", { class: "schema-count" }, h("b", { text: number(n.count) }), n.count === 1 ? " node" : " nodes"),
    ...properties(n.properties, `${n.label} node`), ...indexes(n.indexes || [])];
}

function aboutArrow(r, relationships) {
  const [from, type, to] = pattern(r);
  const also = relationships.filter((other) => other !== r && other.type === r.type);
  return [h("h3", { text: r.type }),
    h("p", { class: "schema-pattern" }, h("code", {}, from, h("wbr"), type, h("wbr"), to)),
    h("p", { class: "schema-count" }, h("b", { text: number(r.count) }), r.count === 1 ? " relationship" : " relationships"),
    r.derived && h("p", { class: "schema-chip", text: "derived by the loader" }),
    r.written && h("p", { class: "schema-chip", text: "written while Segue runs" }),
    ...properties(r.properties, `${r.type} relationship`),
    ...(r.indexes?.length ? indexes(r.indexes) : []),
    also.length > 0 && h("p", { class: "schema-also", text: `The same type also goes ${also.map((other) => `from ${other.from} to ${other.to}`).join(" and ")}.` })];
}
