// Segue's page: a route between two artists as a map, its liner notes, and the statement that found it.
// Everything shown comes from the running app (/api/...); the journey is kept in the address (#from=…&to=…).
// Besides the route, the page asks the graph about whatever is at hand (an artist, a show, a
// description). Whatever does so carries one mark, and its Cypher goes to the same panel as the route's.

import { createPlayer } from "./player.js";
import { openSchema } from "./schema.js";
import { graphChanged, openOnAir } from "./onair.js";

const $ = (id) => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const PALETTE = ["--c1", "--c2", "--c3", "--c4", "--c5", "--c7", "--c8"];   // violet is kept for the graph's mark
const RULE = "fewest excerpts, then fewest changes, then fewest tracks";

const state = {
  route: null,          // the route on screen, as /api/route returned it
  colours: new Map(),   // who made a show (DJ or series) -> CSS colour, for this route
  geometry: null,       // where the map put things
  selected: null,       // {k, i, ask}: the stop whose card is open, and the question open in it
  tab: "index",         // which of the route's two statements the panel shows
  panel: "route",       // whose statement the panel shows: the route's, or the last question's ("asked")
  asked: null,          // the last question to the graph: {title, cypher, ms, params, verdict}
  like: null,           // {k, tab}: the excerpt whose show has "more like this" open in the liner notes
  notes: new Set(),     // the notes of a first visit that are still on the page: 1 to 4
  branches: [],         // shows looked at beside the route, each hung from a stop of the row above it:
                        // {row, i, artist, artistKey, options, n, data}
  colourBy: "dj",       // what a line's colour says: who made the show, or its main genre
  likes: new Map(),     // track key -> the like as the graph holds it: {trackKey, title, credit, artistKey, artist, at, via}
  canLike: false,       // whether this Segue can write (it cannot while another one holds the working copy)
  readOnly: false,      // whether it was started not to write at all: one Segue that many people open
  fromLikes: null,      // which list of "where your likes lead" is open in the sidebar, if any
  cypher: "",           // the statement on show, for Copy
  lines: null,          // the same search along the lines, once asked for
  journeys: [],
  relate: "",
  request: 0,
  agent: null,          // the last call an agent made, as the app told it
  playing: { status: "idle", k: 0, i: 0, position: 0, total: 0, message: "" },   // what the player last said
};

// ---------- small helpers

function h(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === "class") e.className = value;
    else if (key === "text") e.textContent = value;
    else if (key === "style") e.style.cssText = value;
    else if (key.startsWith("on")) e.addEventListener(key.slice(2), value);
    else e.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child != null && child !== false) e.append(child);
  return e;
}

// Replaces an element's children. Like h(), it leaves out null and false: the DOM itself would
// print them as the words "null" and "false".
function put(e, ...children) {
  e.replaceChildren(...children.flat().filter((child) => child != null && child !== false));
}

// The address of a smaller version of a picture, where its host offers one: the store's covers are
// 500 to 800 pixels wide and a list shows them at 22. `px` is the width wanted on screen; twice
// that is asked for, for sharp screens. Other hosts' pictures are taken as they are.
function smaller(url, px) {
  if (!url) return null;
  if (url.includes("bcbits.com/img/")) return url.replace(/_\d+\.jpg$/, px <= 50 ? "_3.jpg" : "_7.jpg");   // 100 and 150 wide
  if (url.includes("mzstatic.com/")) return url.replace(/\/\d+x\d+bb\.(jpg|png)$/, `/${px * 2}x${px * 2}bb.$1`);
  if (url.includes("coverartarchive.org/")) return url.replace(/-500\.jpg$/, "-250.jpg");
  if (url.includes("archive.org/")) return url.replace(/_thumb500\.jpg$/, "_thumb250.jpg");
  return url;
}

// A square for a picture. Without one, or if it does not load, the square stays, in `colour`.
function picture(url, px, { colour = "", lazy = true } = {}) {
  const box = h("i", { class: "pic", style: `width:${px}px;height:${px}px;${colour ? `background:${colour}` : ""}`, "aria-hidden": "true" });
  const src = smaller(url, px);
  if (src) {
    const img = h("img", { src, alt: "", referrerpolicy: "no-referrer", decoding: "async", loading: lazy ? "lazy" : null,
      width: px, height: px });
    img.addEventListener("error", () => {
      if (src !== url && img.src !== url) img.src = url;   // the smaller version is a guess: fall back to the stored one
      else img.remove();
    });
    box.append(img);
  }
  return box;
}

async function api(path, params = {}) {
  const url = new URL(path, location.origin);
  for (const [key, value] of Object.entries(params)) {
    if (value != null && value !== "" && value !== false) url.searchParams.set(key, value === true ? "1" : value);
  }
  const answer = await fetch(url);
  if (!answer.ok) throw new Error(`${path} answered ${answer.status}`);
  return answer.json();
}

// ---------- questions to the graph: one mark, one way of asking, one box for the answer

const MARK = '<path d="M3.5 5 12.5 3.5 9 12.5z"/><circle cx="3.5" cy="5" r="2.3"/><circle cx="12.5" cy="3.5" r="2.3"/><circle cx="9" cy="12.5" r="2.3"/>';

// The mark of a question to the graph: three nodes and their edges.
function mark() {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "gm");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = MARK;
  return svg;
}

// A button that asks the graph: the mark and what it asks.
const asks = (label, attrs = {}) => h("button", { class: "gq", type: "button", ...attrs }, mark(), h("span", { text: label }));

// Asks the app one of the questions under /api/ask/. The same question is asked once.
const answers = new Map();
function ask(path, params = {}) {
  const key = path + JSON.stringify(params);
  if (!answers.has(key)) {
    const asking = api(path, params);
    answers.set(key, asking);
    // Not kept: a failure, and an answer given while the embedding model was still loading.
    asking.then((got) => { if (got.modelPending) answers.delete(key); }, () => answers.delete(key));
  }
  return answers.get(key);
}

// Forgets the answers to one question: what they were asked about has changed.
const forget = (path) => { for (const key of [...answers.keys()]) if (key.startsWith(path)) answers.delete(key); };

// Puts a question's statement into the Cypher panel, next to the route's. `open` also opens the
// panel and points at it; without it, a closed panel stays closed.
function showStatement(q, open) {
  state.asked = q;
  state.panel = "asked";
  if (open) $("querytoggle").setAttribute("aria-expanded", "true");
  query();
  if (!open) return;
  const box = $("query");
  box.classList.remove("flash");
  void box.offsetWidth;                 // so the animation starts again
  box.classList.add("flash");
  box.scrollIntoView({ block: "nearest" });
}

// The box an answer sits in, the same wherever it is asked: the mark and the question on top, the
// answer, and at the foot the way to its Cypher. `fill` takes {say, rows, cypher, ms, params, verdict, title}.
// A `quiet` box leaves the Cypher panel alone until its foot is clicked.
function answerBox(title, { close, tabs, chosen, pick, quiet } = {}) {
  const body = h("div", { class: "ga-b" }, h("p", { class: "say", text: "Asking the graph…" }));
  const foot = h("button", { class: "ga-f", type: "button", hidden: true, title: "Show the statement that answered this" });
  const box = h("div", { class: "ga" },
    h("div", { class: "ga-h" }, mark(), h("b", { text: title, title }),
      close ? h("button", { class: "x", type: "button", "aria-label": "Close", text: "×", onclick: close }) : null),
    tabs ? h("div", { class: "tabs", role: "tablist" }, tabs.map(([name, label]) => h("button", { type: "button", role: "tab", text: label,
      "aria-selected": String(name === chosen), onclick: () => pick(name) }))) : null,
    body, foot);
  return {
    box,
    fill(out) {
      put(body, out.say ? h("p", { class: "say" }, out.say) : null, out.rows);
      foot.hidden = !out.cypher;
      if (!out.cypher) return;
      const q = { title: out.title || title, cypher: out.cypher, ms: out.ms, params: out.params, verdict: out.verdict };
      put(foot, h("b", { text: "Cypher" }), h("span", { text: `${out.ms} ms` }), h("span", { class: "r", text: "show" }));
      foot.onclick = () => showStatement(q, true);
      const now = state.asked;
      if (quiet) return;                    // asked again because its subject changed: the panel keeps what it shows
      if (!now || now.title !== q.title || now.cypher !== q.cypher) showStatement(q, false);   // a new question: the panel follows
    },
    fail(error) {
      put(body, h("p", { class: "say", text: `The app did not answer: ${error.message}` }));
    },
  };
}

// Asks, and fills the box unless it has left the page meanwhile.
async function answerInto(answer, path, params, read) {
  try {
    const got = await ask(path, params);
    if (answer.box.isConnected) answer.fill(read(got));
  } catch (error) {
    if (answer.box.isConnected) answer.fail(error);
  }
  return answer.box.isConnected;
}

const number = (n) => n.toLocaleString("en");
const plural = (n, one, many = one + "s") => `${number(n)} ${n === 1 ? one : many}`;
const changesText = (n) => (n === 0 ? "no change" : plural(n, "change"));
const short = (text, n) => (text.length > n ? text.slice(0, n - 1).trimEnd() + "…" : text);
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
function minutes(s) {
  const m = Math.max(1, Math.round(s / 60));
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}
function day(iso, year = true) {
  if (!iso) return "";
  const options = { day: "numeric", month: "short", timeZone: "UTC" };
  if (year) options.year = "numeric";
  return new Date(iso).toLocaleDateString("en-GB", options);
}
const colourOf = (by) => state.colours.get(by) || "var(--faint)";

// Genres have their own colours, the same everywhere; a DJ's colour is given per view.
const genreName = (name) => (name === "hipHop" ? "hip hop" : name);
const genreColour = (name) => (name ? `var(--g-${name})` : "var(--faint)");
// The colour of a show's line: its DJ's, or its main genre's when the map is coloured by genre.
const showColour = (show) => state.colourBy === "genre" ? genreColour(show.genres?.[0]?.name) : colourOf(show.by);
// The same for the shows of one DJ that cross at a stop.
const groupColour = (group) => state.colourBy === "genre" ? genreColour(group.shows[0].genre) : colourOf(group.by);
// The colours of the short legs under a stop: up to four of the DJs, or of the genres, that cross there.
function legColours(t) {
  if (state.colourBy === "genre") {
    const shows = new Map();
    for (const group of t.crossings) for (const s of group.shows) shows.set(s.genre, (shows.get(s.genre) || 0) + 1);
    return [...shows].sort((a, b) => b[1] - a[1]).slice(0, 4).map(([name]) => genreColour(name));
  }
  const known = t.crossings.filter((group) => state.colours.has(group.by)), grey = t.crossings.length - known.length;
  const legs = known.slice(0, grey ? 3 : 4).map((group) => colourOf(group.by));
  if (grey) legs.push("var(--faint)");
  return legs;
}
// Every show that crosses at a stop, in the order its card lists them.
const crossingShows = (t) => t.crossings.flatMap((group) => group.shows.map((s) => ({ ...s, by: group.by })));

// A show's genre mix as a bar, one piece per genre and as wide as its share, with the largest named.
function genreBar(genres, named = 3) {
  if (!genres?.length) return null;
  const share = (g) => `${genreName(g.name)} ${Math.round(g.share * 100)}%`;
  return h("div", { class: "genres", title: `Genres of what it played: ${genres.map(share).join(" · ")}` },
    h("div", { class: "mix" }, genres.map((g) => h("i", { style: `flex:${g.share};background:${genreColour(g.name)}` }))),
    named ? h("span", {}, genres.slice(0, named).map((g) => h("span", {}, h("i", { class: "dot", style: `background:${genreColour(g.name)}` }), genreName(g.name)))) : null);
}

// ---------- the journey in the address

// A journey keeps to shows that still play unless its address says otherwise ("playable=0"): a route
// that opens without sound is a poor first one, and the stations' archives run out week by week.
function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  return { from: p.get("from") || "", to: p.get("to") || "", playable: p.get("playable") !== "0" };
}

function hashOf(journey) {
  const p = new URLSearchParams();
  if (journey.from) p.set("from", journey.from);
  if (journey.to) p.set("to", journey.to);
  if (journey.playable === false) p.set("playable", "0");
  return "#" + p.toString();
}

function go(journey) {
  const next = hashOf(journey);
  if (next === location.hash) load();
  else location.hash = next;        // "hashchange" loads it, and Back returns to the journey before
}

function current() {
  const journey = readHash(), r = state.route;
  return { from: r ? r.from.key : journey.from, to: r ? r.to.key : journey.to, playable: $("playable").checked };
}

function submit() {
  const typed = (side) => $(side).dataset.key || $(side).value.trim();
  go({ from: typed("from"), to: typed("to"), playable: $("playable").checked });
}

function setField(side, artist) {
  $(side).value = artist.name;
  $(side).dataset.key = artist.key;
}

async function load() {
  const journey = readHash();
  $("playable").checked = journey.playable;
  const mine = ++state.request;
  if (!journey.from || !journey.to) {
    show(null);
    message("Where from, and where to?", "Choose two artists above, describe what you want to hear, or start from one of the suggested journeys.");
    return;
  }
  let found;
  try {
    found = await api("/api/route", { from: journey.from, to: journey.to, playable: journey.playable });
  } catch (error) {
    if (mine !== state.request) return;
    show(null);
    message("The app did not answer", `${error.message}. Is Segue still running?`);
    return;
  }
  if (mine !== state.request) return;
  if (found.from) setField("from", found.from);
  if (found.to) setField("to", found.to);
  if (found.found) {
    show(found);
    return;
  }
  show(null);
  const actions = [];
  if (found.wayBack) {
    actions.push(["Take the way back", () => go({ from: found.to.key, to: found.from.key, playable: journey.playable })]);
  }
  if (journey.playable && found.from && found.to) {
    actions.push(["Search all shows", () => go({ from: found.from.key, to: found.to.key, playable: false })]);
  }
  if (!found.from || !found.to) return message("No route", sentence(found.reason));
  const text = found.from.key === found.to.key ? "Start and goal are the same artist."
    : journey.playable ? "Not through shows that can still be played, with track times."
      : found.wayBack ? "The shows in the store lead from the second to the first, not this way round."
        : "No chain of shows in the store connects them.";
  message(`No route from ${found.from.name} to ${found.to.name}`, text, actions);
}

const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1) + ".";

function message(title, text, actions = []) {
  put($("message"),
    h("h3", { text: title }),
    h("p", { text }),
    actions.length ? h("div", { class: "acts" }, actions.map(([label, run]) => h("button", { class: "btn", type: "button", text: label, onclick: run }))) : null,
  );
  $("message").hidden = false;
}

// ---------- everything that shows a route

function show(route) {
  state.route = route;
  state.lines = null;
  state.tab = "index";
  state.panel = "route";
  state.selected = null;
  state.like = null;
  state.branches = [];
  const journey = route ? `${route.from.key}>${route.to.key}` : "";
  if (route && notesDue) {                    // a first visit: the notes go up on its first route, and only then
    notesDue = false;
    try { localStorage.setItem("segue.notes", "seen"); } catch (error) { /* private windows keep nothing */ }
    showNotes(allNotes(), true);
  } else showNotes(journey === notesFor ? allNotes().filter((n) => state.notes.has(n)) : []);
  notesFor = journey;
  $("message").hidden = true;
  assignColours();
  summary();
  notes();
  query();
  journeys();
  strip();
  player.load(route);   // tells the bar, the notes and the map what is playing: nothing yet
  drawMap();            // last: the map takes the room the rest leaves
  document.title = route ? `${route.from.name} to ${route.to.name} · Segue` : "Segue";
}

// One colour per DJ in view (a series stands in where a show names no DJ): the route's own first,
// then whoever crosses it at the most stops. The rest stay grey.
function assignColours() {
  state.colours = new Map();
  const r = state.route;
  if (!r) return;
  const order = [];
  for (const e of r.excerpts) if (!order.includes(e.show.by)) order.push(e.show.by);
  const crossing = new Map();
  for (const e of r.excerpts) {
    for (const t of e.tracks) {
      for (const g of t.crossings) {
        const seen = crossing.get(g.by) || { stops: 0, shows: 0 };
        seen.stops += 1;
        seen.shows += g.shows.length;
        crossing.set(g.by, seen);
      }
    }
  }
  const others = [...crossing].filter(([by]) => !order.includes(by))
    .sort((a, b) => b[1].stops - a[1].stops || b[1].shows - a[1].shows || a[0].localeCompare(b[0]));
  for (const [by] of others) order.push(by);
  order.slice(0, PALETTE.length).forEach((by, n) => state.colours.set(by, `var(${PALETTE[n]})`));
}

// The header: the route as a sentence, in the words of the data.
function summary() {
  const r = state.route;
  $("summary").hidden = !r;
  if (!r) return;
  const n = r.excerpts.length;
  put($("sentence"), "From ", h("b", { text: r.from.name }), " to ", h("b", { text: r.to.name }), n === 1 ? " within " : " through ",
    h("b", { text: n === 1 ? "one radio show" : `${n} radio shows` }));
  const parts = [plural(r.tracks, "track")];
  if (r.seconds) parts.push(minutes(r.seconds));
  parts.push(n === 1 ? "in the order its DJ played them on air" : "each stretch in the order its DJ played it on air");
  if (!r.playable) parts.push("part of it has no sound left");
  $("sub").textContent = parts.join(" · ");
}

// ---------- the map

// What a show's sign says: its name without "with <host>", who made it, and where and when it aired.
function signOf(show) {
  const at = show.title.lastIndexOf(" with ");
  const name = at > 0 && (show.hosts || []).some((host) => show.title.slice(at + 6).includes(host)) ? show.title.slice(0, at) : show.title;
  const who = show.by !== name ? show.by : show.stationName;
  const where = show.series && show.series !== name && show.series !== who ? show.series : show.stationName !== who ? show.stationName : null;
  return { name, who, where, when: day(show.airedAt),
    all: [show.title, show.by !== show.title ? show.by : null, show.stationName, day(show.airedAt)].filter(Boolean).join(" · ") };
}

// The notes of a first visit: four paper stickers on the page, numbered in reading order. Each is a
// button and goes by its ×; all of them go with the first press of play, with another journey and with
// "Hide the notes". They come once, since the browser remembers that they were shown, and "How to read
// this" puts them up again.
let notesDue = false, notesFor = "", notesSince = -1e9;     // owed to a first visit; the journey they are on; when they went up
const allNotes = () => {
  const r = state.route;
  return r ? [1, 2, ...(r.excerpts.length > 1 ? [3] : []), ...(r.playable && state.playing.status === "idle" ? [4] : [])] : [];
};
const noteFour = () => { $("note-play").hidden = !(state.notes.has(4) && state.route?.playable && state.playing.status === "idle"); };
// A note that has just gone up arrives after the one before it, so that the eye takes them in order.
function arrive(e) {
  const wait = notesSince + 250 + 180 * (e.dataset.n - 1) - performance.now();
  if (wait > -300 && !matchMedia("(prefers-reduced-motion: reduce)").matches)
    e.animate([{ opacity: 0, scale: .6 }, { opacity: 1, scale: 1 }], { duration: 300, delay: wait, fill: "backwards", easing: "cubic-bezier(.2, 1.5, .4, 1)" });
}
function showNotes(which, fresh = false) {
  state.notes = new Set(which);
  const on = state.notes.size > 0;
  $("how").textContent = on ? "Hide the notes" : "How to read this";
  $("how").setAttribute("aria-pressed", String(on));
  noteFour();
  if (fresh && on) {
    notesSince = performance.now();
    arrive($("note-play"));
  }
}
function putAway(n) {
  showNotes([...state.notes].filter((m) => m !== n));
  drawMap();
}
// `tail` says where the note's tail points: up, down, left or right.
const sticker = (n, text, style, tail) => h("button", { class: "sticker " + tail, type: "button", style, "data-n": n, title: "Put this note away",
  onclick: (event) => { event.stopPropagation(); putAway(n); } },
  h("i", { text: String(n) }), h("span", {}, text), h("b", { class: "x", "aria-hidden": "true", text: "×" }));

// Every show is a band across the map with its sign fixed at the left; time runs to the right. The
// route steps down from band to band where two shows played the same artist, who shares a column.
function drawMap() {
  const svg = $("svg"), scroll = $("scroll"), sheet = $("sheet"), r = state.route, again = state.selected;
  closeCard();
  svg.replaceChildren();
  for (const id of ["bands", "signs", "over"]) put($(id));
  state.geometry = null;
  if (!r) {
    svg.setAttribute("width", 0);
    svg.setAttribute("height", 0);
    sheet.style.cssText = "";
    return;
  }
  const add = (tag, attrs, text) => {
    const e = document.createElementNS(NS, tag);
    for (const key in attrs) if (attrs[key] != null) e.setAttribute(key, attrs[key]);
    if (text != null) e.textContent = text;
    svg.append(e);
    return e;
  };
  const tip = (e, text) => {
    const t = document.createElementNS(NS, "title");
    t.textContent = text;
    e.append(t);
    return e;
  };
  const probe = add("text", { x: 0, y: -100, class: "probe" });
  const widthOf = (text, cls) => {
    probe.setAttribute("class", "probe " + cls);
    probe.textContent = text;
    return probe.getComputedTextLength();
  };

  // Every excerpt is a row. A full sign where there is room for it; a small one beside the open shelf.
  const E = r.excerpts, roomX = scroll.clientWidth, roomY = scroll.clientHeight, N = state.notes;
  const wide = roomX >= 980, SIGN = wide ? 320 : 232, floor = SIGN + 8;       // nothing of a line is drawn left of `floor`
  const TICK = 22, OPEN = 26, CLOSED = 10, MARGIN = 14, GAP = 28, UNDER = 42;
  const lines = [];
  const row = (e, c0, nb, na, more = {}) => {
    const k = lines.length, b = more.b;
    const stops = e.tracks.map((t, i) => {
      const change = !b && ((i === 0 && k > 0) || (i === e.tracks.length - 1 && k < E.length - 1));
      const kind = b ? (i === e.at ? "crossing" : null)
        : k === 0 && i === 0 ? "start" : k === E.length - 1 && i === e.tracks.length - 1 ? "goal" : change ? "change" : null;
      // Every stop is named, the artist two shows share on both of their lines. Where the link or a
      // thread comes down to a stop, its name starts further right, clear of it.
      const name = short(t.artist, 20), ends = kind === "start" || kind === "goal";
      return { t, i, kind, name, ends, dx: (kind === "change" && i === 0) || kind === "crossing" ? 15 : 6, w: widthOf(name, "lbl" + (ends ? " b" : "")) };
    });
    lines.push({
      e, k, c0, n: e.tracks.length, stops, by: e.show.by, nb, na, b: null, cut: 0,
      before: e.before.slice(e.before.length - nb), after: e.after.slice(0, na),
      openBefore: e.from - nb > 0,
      openAfter: e.show.plays - 1 - e.to - na > 0,
      rise: Math.max(0, ...stops.map((s) => s.w)) * Math.SQRT1_2 + 14,
      ...more,
    });
  };
  // The rest of the show: up to three plays either side, as ticks closer together than the stops.
  // Where the map is narrow the route's two outer ends get one, since they alone make it wider.
  const outer = wide ? 3 : 1;
  E.forEach((e, k) => row(e, k === 0 ? 0 : lines[k - 1].c0 + lines[k - 1].n - 1,
    Math.min(e.before.length, k === 0 ? outer : 3), Math.min(e.after.length, k === E.length - 1 ? outer : 3)));

  // How wide a column can be for the whole route to fit beside the signs. Between a sign and its
  // line there is a lead, long where there is room; below 46 px a column the map scrolls instead.
  const head = lines[0].nb * TICK + (lines[0].openBefore ? OPEN : CLOSED);
  const reach = (step, of) => Math.max(0, ...of.map((l) => Math.max(
    (l.c0 + l.n - 1) * step + l.na * TICK + (l.openAfter ? OPEN : CLOSED),
    ...l.stops.map((s) => (l.c0 + s.i) * step + s.dx + s.w * Math.SQRT1_2 + 8))));
  const need = (step, lead) => SIGN + lead + head + reach(step, lines.slice(0, E.length)) + MARGIN;
  const LEAD = 36;
  let step = 72, lead = wide ? 150 : LEAD;
  while (step > 52 && need(step, lead) > roomX) step -= 2;
  if (need(step, lead) > roomX) lead = Math.max(LEAD, lead - (need(step, lead) - roomX));
  while (step > 46 && need(step, lead) > roomX) step -= 2;
  const left = SIGN + lead + head, total = need(step, lead);
  const xOf = (column) => left + column * step;

  // Under the route come the shows looked at beside it, each a band of its own, hung from the stop it
  // crosses at and in that stop's column. The route does not move for them: such a show starts a
  // play later where its earlier ones would run under the signs.
  for (const b of state.branches) {
    const parent = lines[b.row], pi = parent ? b.i - parent.cut : -1;
    if (!b.data || pi < 0 || pi >= parent.n) break;
    const d = b.data, column = parent.c0 + pi;
    let cut = 0;
    while (cut < d.at && xOf(column - d.at + cut) < floor + CLOSED + 4) cut++;
    const e = cut ? { ...d, tracks: d.tracks.slice(cut), at: d.at - cut, from: d.from + cut, before: [...d.before, ...d.tracks.slice(0, cut)] } : d;
    const c0 = column - e.at;
    const nb = Math.max(0, Math.min(2, e.before.length, Math.floor((xOf(c0) - floor - OPEN) / TICK)));
    row(e, c0, nb, Math.min(2, e.after.length), { b, pi, cut });
  }
  const far = left + reach(step, lines.slice(E.length)) + MARGIN;

  // Each band is as high as its longest name needs. The first note stands on the lead of the first band,
  // beside its sign; where the lead is too short for it, on a strip of its own above the band.
  let note1 = N.has(1) ? sticker(1, ["One radio show,", h("br"), "in the order it aired →"], "", "left two") : null;
  if (note1) $("over").append(note1);
  const above = note1 && left - SIGN < note1.offsetWidth + 36 ? 40 : 0;
  const tops = [], heights = [], ys = [];
  let y = 8 + above;
  lines.forEach((l, k) => {
    const height = Math.max(l.b ? 108 : 124, Math.ceil(l.rise) + 8 + UNDER);
    if (k > 0) y += GAP;
    tops.push(y);
    heights.push(height);
    ys.push(y + height - UNDER);
    y += height;
  });
  // Only the route is centred in the room, so it keeps its place when a show is hung under it.
  const routeEnd = tops[E.length - 1] + heights[E.length - 1];
  const shift = Math.max(0, Math.round((roomY - routeEnd - 8) * 0.4));
  for (const list of [tops, ys]) list.forEach((_, k) => (list[k] += shift));
  const width = Math.max(roomX, Math.ceil(total), Math.ceil(far)), height = Math.max(roomY, y + shift + 8);
  svg.setAttribute("width", width);
  svg.setAttribute("height", height);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  sheet.style.cssText = `width:${width}px;height:${height}px`;
  const X = (l, i) => left + (l.c0 + i) * step;
  state.geometry = { lines, ys, X, width, height };

  // Makes something drawn on the map a button.
  const press = (e, label, run) => {
    e.setAttribute("tabindex", 0);
    e.setAttribute("role", "button");
    e.setAttribute("aria-label", label);
    tip(e, label);
    e.addEventListener("click", (event) => { event.stopPropagation(); run(); });
    e.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); run(); }
    });
    return e;
  };
  const over = (...children) => $("over").append(...children.filter(Boolean));

  // 0. the bands, and on each the sign of its show: the picture, the show, who made it, where and
  //    when it aired, and which of its tracks the route takes. A show of the route asks for more
  //    like it; one beside the route says where it crosses, steps through the other shows that
  //    cross there, and can be put away.
  for (const l of lines) {
    const s = l.e.show, c = showColour(s), said = signOf(s), place = `--c:${c};top:${tops[l.k]}px;height:${heights[l.k]}px`;
    $("bands").append(h("div", { class: "band" + (l.b ? " side" : ""), style: place }));
    // Where and when it aired: on one line where the sign has the room, else on two.
    const aired = [said.where, said.when].filter(Boolean);
    const words = [h("h3", { text: said.name, title: said.all }),
      h("p", { class: "host" }, h("i", { class: "dot" }), h("span", { text: said.who, title: said.who })),
      ...((wide || l.b) && aired.join(" · ").length <= (wide ? 30 : 34) ? [aired.join(" · ")] : aired).map((text) => h("p", { class: "meta", text, title: said.all }))];
    const mix = s.genres?.length ? h("div", { class: "mix", title: `Genres of what it played: ${s.genres.map((g) => `${genreName(g.name)} ${Math.round(g.share * 100)}%`).join(" · ")}` },
      s.genres.map((g) => h("i", { style: `flex:${g.share};background:${genreColour(g.name)}` }))) : null;
    const size = `;width:${SIGN - 6}px`, cls = (wide ? "" : " narrow");
    if (l.b) {
      const b = l.b, many = b.options.length > 1;
      const away = () => { state.branches = state.branches.slice(0, state.branches.indexOf(b)); drawMap(); };
      const button = (text, label, run) => h("button", { class: "ctl", type: "button", text, title: label, "aria-label": label,
        onclick: (event) => { event.stopPropagation(); run(); } });
      const which = many ? `${b.n + 1} of ${b.options.length} that played ${b.artist}` : `also played ${b.artist}`;
      $("signs").append(h("div", { class: "sign side" + cls, style: place + size },
        h("div", { class: "sign-c" },
          many ? button("‹", `The show before, of those that played ${b.artist}`, () => openBranch(b.row, l.pi, b.n - 1)) : null,
          h("span", { text: which, title: which }),
          many ? button("›", `The next show that played ${b.artist}`, () => openBranch(b.row, l.pi, b.n + 1)) : null,
          button("×", "Put this show away", away)),
        h("div", { class: "sign-b" }, picture(s.imageURL, wide ? 56 : 44, { colour: c, lazy: false }), h("div", { class: "sign-t" }, words, mix))));
      continue;
    }
    const e = l.e, stretch = [`tracks ${e.from + 1}–${e.to + 1} of ${s.plays}`];
    if (e.startsAt != null && wide) stretch.push(minutes(e.endsAt - e.startsAt));
    if (!s.playable) stretch.push("no sound left");
    const like = h("button", { class: "gq", type: "button", title: `More like this show: ${s.title}`, "aria-label": `More like this show: ${s.title}`,
      "data-like-button": l.k, "aria-expanded": String(state.like?.k === l.k),
      onclick: (event) => { event.stopPropagation(); likeShow(l.k, state.like?.k === l.k ? null : "meaning"); } }, mark(), wide ? h("span", { text: "More like this" }) : null);
    $("signs").append(h("div", { class: "sign" + cls, style: place + size },
      picture(s.imageURL, wide ? 88 : 62, { colour: c, lazy: false }),
      h("div", { class: "sign-t" }, words, h("p", { class: "meta", text: stretch.join(" · "), title: stretch.join(" · ") }),
        h("div", { class: "sign-g" }, mix, like))));
  }

  // 1. a show looked at beside the route hangs from the stop it crosses at, by a dotted thread
  for (const l of lines) {
    if (!l.b) continue;
    const x = X(l, l.e.at), parent = lines[l.b.row].stops[l.pi];
    // Out of a change it leaves from the lower ring; elsewhere from under the count of crossing shows.
    const top = parent.kind === "change" && l.pi > 0 ? l.b.row + 1 : l.b.row;
    const bare = parent.kind === "change" || parent.kind === "crossing";
    add("line", { x1: x, y1: ys[top] + (bare ? 14 : 44), x2: x, y2: ys[l.k] - 10, class: "thread", style: `stroke:${showColour(l.e.show)}` });
  }

  // 2. the whole show, thin: dotted from the sign where it had more before than is drawn
  for (const l of lines) {
    const y = ys[l.k], c = showColour(l.e.show), x0 = X(l, 0), x1 = X(l, l.n - 1);
    const a = x0 - l.nb * TICK, b = x1 + l.na * TICK;
    if (l.openBefore && a > floor + 6) tip(add("line", { x1: floor + 2, y1: y, x2: a, y2: y, class: "open", style: `stroke:${c}` }), "The show had more before this, not drawn");
    if (l.openAfter) tip(add("line", { x1: b, y1: y, x2: b + OPEN, y2: y, class: "open", style: `stroke:${c}` }), "The show went on after this, not drawn");
    const from = l.openBefore ? a : a - CLOSED, to = l.openAfter ? b : b + CLOSED;
    add("line", { x1: from, y1: y, x2: to, y2: y, class: "thin", style: `stroke:${c}` });
    if (!l.openBefore) tip(add("line", { x1: from, y1: y - 8, x2: from, y2: y + 8, class: "term", style: `stroke:${c}` }), "The show starts here");
    if (!l.openAfter) tip(add("line", { x1: to, y1: y - 8, x2: to, y2: y + 8, class: "term", style: `stroke:${c}` }), "The show ends here");
    l.before.forEach((p, n) => tip(add("line", { x1: a + n * TICK, y1: y - 5, x2: a + n * TICK, y2: y + 5, class: "tick", style: `stroke:${c}` }), `${p.artist}: ${p.title}`));
    l.after.forEach((p, n) => tip(add("line", { x1: x1 + (n + 1) * TICK, y1: y - 5, x2: x1 + (n + 1) * TICK, y2: y + 5, class: "tick", style: `stroke:${c}` }), `${p.artist}: ${p.title}`));
    // Which way time runs, said on the lead where it is long enough. Where the first note stands there, the note says it.
    if (!l.b && l.openBefore && a - floor >= 118 && !(note1 && !above && l.k === 0)) over(h("span", { class: "order", style: `left:${SIGN + 14}px;top:${y - 21}px`, text: "in air order →" }));
  }

  // 3. the other shows that played a stop's artist, as short legs under it, then the route itself, thick.
  //    The second note stands under where the route starts, in place of the counts there: reaching
  //    back under the lead where that is long enough, which keeps it clear of the plate below.
  const ANGLES = { 1: [0], 2: [-30, 30], 3: [-38, 0, 38], 4: [-48, -16, 16, 48] };
  const note2 = N.has(2) ? sticker(2, r.playable ? "The thick part is what plays" : "The thick part is what the route takes", "", "up") : null;
  let under2 = 0;
  if (note2) {
    over(note2);
    const x0 = X(lines[0], 0), w = note2.offsetWidth, back = x0 + 46 - w >= SIGN + 10;
    if (back) note2.classList.add("far");
    note2.style.cssText = `left:${back ? x0 + 46 - w : x0 - 8}px;top:${ys[0] + 14}px`;
    under2 = back ? x0 + 46 : x0 + w;
  }
  for (const l of lines) {
    const y = ys[l.k];
    for (const s of l.stops) {
      if (s.kind === "change" || s.kind === "crossing" || !s.t.crossings.length) continue;
      const legs = legColours(s.t);
      legs.forEach((colour, n) => {
        const angle = (ANGLES[legs.length][n] * Math.PI) / 180, x = X(l, s.i);
        add("line", { x1: x, y1: y, x2: x + Math.sin(angle) * 21, y2: y + Math.cos(angle) * 21, class: "leg", style: `stroke:${colour}` });
      });
      if (l.k === 0 && X(l, s.i) < under2) continue;
      press(add("text", { x: X(l, s.i), y: y + 36, class: "cnt" }, "+" + s.t.otherShows),
        `Look at the ${plural(s.t.otherShows, "other show")} that played ${s.t.artist}, one at a time, beside the route`, () => openBranch(l.k, s.i, 0));
    }
    add("line", { x1: X(l, 0), y1: y, x2: X(l, l.n - 1), y2: y, class: "ride" + (l.b ? " side" : ""), style: `stroke:${showColour(l.e.show)}` });
    // A show with no sound left is drawn hollow: the same line with a core of paper. (It was dotted
    // once, and the dots read as stops that could not be pressed.)
    if (!l.e.show.playable) add("line", { x1: X(l, 0), y1: y, x2: X(l, l.n - 1), y2: y, class: "ride core" + (l.b ? " side" : "") });
  }

  // 4. where two shows played the same artist the route goes from one to the other: a link down the
  //    column they share, and between the bands the name of who they both played
  for (const l of lines.slice(0, E.length - 1)) {
    const x = X(l, l.n - 1), y1 = ys[l.k], y2 = ys[l.k + 1], t = l.e.tracks.at(-1), top = tops[l.k + 1] - GAP / 2 - 11;
    add("line", { x1: x, y1, x2: x, y2, style: "stroke:var(--ink)", "stroke-width": 10, "stroke-linecap": "round" });
    add("line", { x1: x, y1, x2: x, y2, style: "stroke:var(--paper)", "stroke-width": 4.5, "stroke-linecap": "round" });
    for (const yy of [y1, y2]) add("circle", { cx: x, cy: yy, r: 8, style: "fill:var(--paper);stroke:var(--ink)", "stroke-width": 3 });
    const label = `Both shows played ${t.artist}: the route goes from one to the other here`;
    const pill = h("button", { class: "both", type: "button", style: `right:${width - x + 17}px;top:${top}px`, title: label, "aria-label": label,
      onclick: (event) => { event.stopPropagation(); openCard(l.k, l.n - 1); } },
      h("i", { class: "o" }), h("span", {}, "both played ", h("b", { text: short(t.artist, 30) })),
      t.otherShows ? h("small", { text: `+${t.otherShows}`, title: `${plural(t.otherShows, "other show")} played ${t.artist} too` }) : null);
    over(pill);
    const right = pill.offsetLeft < 6;
    if (right) pill.style.cssText = `left:${x + 17}px;top:${top}px`;      // no room on the left: it goes right of the link
    if (l.k === 0 && N.has(3)) {
      // The third note stands on the other side of the link from the plate, or beyond the plate where there is no room.
      const note = sticker(3, "The route changes show here", "", "left");
      over(note);
      const w = note.offsetWidth, from = right ? pill.offsetLeft + pill.offsetWidth + 10 : x + 13;      // the nearest to them it may stand
      const fits = Math.min(from + 11, width - 14 - w);
      if (fits >= from || right || pill.offsetLeft - 14 - w < SIGN + 6) note.style.cssText = `left:${Math.max(fits, from)}px;top:${top - 3}px`;
      else {
        note.className = "sticker right";
        note.style.cssText = `left:${pill.offsetLeft - 14 - w}px;top:${top - 3}px`;
      }
    }
  }

  // 5. stops and their names
  const halo = add("circle", { r: 15, class: "halo", visibility: "hidden" });
  state.geometry.halo = halo;
  state.geometry.nowHalo = add("circle", { r: 15, class: "now-halo", visibility: "hidden" });
  for (const l of lines) {
    const y = ys[l.k], c = showColour(l.e.show);
    for (const s of l.stops) {
      const x = X(l, s.i);
      if (s.kind === "start" || s.kind === "goal") {
        add("circle", { cx: x, cy: y, r: 8, style: "fill:var(--ink);stroke:var(--paper)", "stroke-width": 2.5 });
      } else if (s.kind === "crossing") {
        add("circle", { cx: x, cy: y, r: 6.5, style: `fill:var(--paper);stroke:${c}`, "stroke-width": 2.5 });
      } else if (s.kind !== "change") {
        if (l.e.show.playable) add("circle", { cx: x, cy: y, r: l.b ? 1.9 : 3.2, style: "fill:var(--paper)" });
        else add("circle", { cx: x, cy: y, r: l.b ? 3 : 5, style: `fill:${c}` });      // on a hollow line a stop is a full bead
      }
      const lx = x + s.dx, ly = y - 14;
      add("text", { x: lx, y: ly, class: "lbl" + (s.ends ? " b" : ""), transform: `rotate(-45 ${lx} ${ly})` }, s.name);
      const others = s.t.otherShows ? `, ${plural(s.t.otherShows, "other show")}` : "";
      const hit = add("circle", { cx: x, cy: y, r: 13, class: "hit", tabindex: 0, role: "button", "aria-label": `${s.t.artist}${s.kind ? ", " + s.kind : ""}${others}` });
      hit.addEventListener("click", (event) => { event.stopPropagation(); openCard(l.k, s.i); });
      hit.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openCard(l.k, s.i); }
      });
    }
  }
  state.geometry.nowRing = add("circle", { r: 6.5, class: "now-ring", visibility: "hidden" });

  // 6. the first note takes its place: beside the first sign, or on the strip above the first band
  if (note1 && above) {
    note1.remove();
    note1 = sticker(1, "Each band is one radio show, in the order it aired →", `left:16px;top:${tops[0] - 35}px`, "down");
    over(note1);
  } else if (note1) note1.style.cssText = `left:${SIGN + 18}px;top:${ys[0] - 58}px`;
  for (const note of $("over").querySelectorAll(".sticker")) arrive(note);
  probe.remove();
  markNow();
  colourKey();
  if (again && lines[again.k]?.stops[again.i]) openCard(again.k, again.i, again.ask);   // the map was drawn again under an open card
}

// Hangs a show that crosses at a stop under the map, beside the route: `row` and `i` name the stop,
// `n` which of the shows crossing there. From a stop of the route it starts a new look around; from
// a stop of a show already hung there, it goes on from that one.
async function openBranch(row, i, n) {
  const g = state.geometry, asked = state.route;
  if (!g || !asked) return;
  const t = g.lines[row].stops[i].t, options = crossingShows(t), E = asked.excerpts.length;
  if (!options.length) return;
  const keep = row < E ? [] : state.branches.slice(0, row - E + 1);
  // The stop is kept by its place in the show as the app sent it: a show beside the route may be drawn from a later play on.
  const branch = { row, i: i + g.lines[row].cut, artist: t.artist, artistKey: t.artistKey, options, n: (n + options.length) % options.length, data: null };
  closeCard();
  try {
    const got = await ask("/api/line", { show: options[branch.n].id, artist: t.artistKey });
    if (state.route !== asked) return;
    if (!got.found) return;
    branch.data = got;
    state.branches = [...keep, branch];
    // Its DJ gets a colour, from the least seen of the DJs who only cross the route if none is left.
    if (!state.colours.has(got.show.by)) {
      const kept = new Set([...asked.excerpts.map((e) => e.show.by), ...state.branches.map((b) => b.data.show.by)]);
      const free = PALETTE.map((c) => `var(${c})`).find((c) => ![...state.colours.values()].includes(c));
      const giver = [...state.colours.keys()].reverse().find((by) => !kept.has(by));
      if (free) state.colours.set(got.show.by, free);
      else if (giver) {
        state.colours.set(got.show.by, state.colours.get(giver));
        state.colours.delete(giver);
      }
    }
    drawMap();
    const now = state.geometry, l = now.lines.find((line) => line.b === branch), scroll = $("scroll");
    if (l) {
      // Enough of the view moves for the line, and the three plays after the crossing, to be seen.
      const bottom = now.ys[l.k] + 70, right = now.X(l, Math.min(l.n - 1, l.e.at + 3)) + 60;
      scroll.scrollTo({
        top: bottom > scroll.scrollTop + scroll.clientHeight ? bottom - scroll.clientHeight : scroll.scrollTop,
        left: right > scroll.scrollLeft + scroll.clientWidth ? right - scroll.clientWidth : scroll.scrollLeft,
        behavior: "smooth" });
    }
    showStatement({ title: `${got.show.title}, around ${t.artist}`, cypher: got.cypher, ms: got.ms, params: got.params,
      verdict: "A walk along the show's line from its play of this artist: two plays back and five on. Who made the show, its tracks and the shows that cross it come from three more statements." }, false);
  } catch (error) { /* the app did not answer: the map stays as it is */ }
}

// The header's part about colour: which of the two meanings is on, and what the colours in view stand for.
function colourKey() {
  const r = state.route, genre = state.colourBy === "genre";
  $("by-dj").setAttribute("aria-selected", String(!genre));
  $("by-genre").setAttribute("aria-selected", String(genre));
  if (!genre || !r) return put($("colour-key"));
  const shows = [...r.excerpts.map((e) => e.show), ...state.branches.filter((b) => b.data).map((b) => b.data.show)];
  const names = [...new Set(shows.map((s) => s.genres?.[0]?.name || ""))];
  put($("colour-key"), names.map((name) => h("span", {}, h("i", { class: "dot", style: `background:${genreColour(name)}` }), name ? genreName(name) : "no genre")));
}

// The other meaning of colour: everything that has one is drawn again, and what was open stays open.
function colourBy(what) {
  if (state.colourBy === what) return;
  state.colourBy = what;
  try { localStorage.setItem("segue.colourBy", what); } catch (error) { /* private windows keep nothing */ }
  const like = state.like;
  notes();
  strip();
  playing(state.playing);
  drawMap();
  if (like) likeShow(like.k, like.tab);
}

// ---------- the card of a stop

// `asking` opens the card with one of its questions to the graph already asked: "next" or "far".
function openCard(k, i, asking = null) {
  const g = state.geometry, r = state.route;
  if (!g || !r) return;
  const l = g.lines[k], s = l.stops[i], t = s.t, x = g.X(l, i), y = g.ys[k], card = $("card");
  state.selected = { k, i, ask: null };
  const groups = t.crossings;
  const djs = groups.filter((group) => group.byKind === "dj").length, series = groups.length - djs;
  const makers = [djs ? plural(djs, "DJ") : null, series ? `${series} series` : null].filter(Boolean).join(" and ");
  const list = h("div");
  const fill = (all) => {
    const shown = all ? groups : groups.slice(0, 4);
    put(list,
      shown.map((group) => {
        const one = group.shows[0];
        const what = group.shows.length === 1
          ? [one.title === group.by ? null : one.title, one.station, day(one.airedAt)].filter(Boolean).join(" · ")
          : `${plural(group.shows.length, "show")} · ${[...new Set(group.shows.map((sh) => sh.station))].join(", ")}`;
        return h("button", { class: "ln", type: "button", title: `Look at ${one.title} beside the route`,
          onclick: () => openBranch(k, i, crossingShows(t).findIndex((x) => x.id === one.id)) },
          h("i", { class: "dot", style: `background:${groupColour(group)}` }), h("b", { text: group.by }), h("span", { text: what }), mark());
      }),
      !all && groups.length > 4 ? h("button", { class: "link", type: "button", text: `Show all ${groups.length}`, onclick: () => { fill(true); place(); } }) : null,
    );
  };
  fill(false);
  const place = () => {
    card.style.maxHeight = `${$("scroll").clientHeight - 16}px`;
    const w = card.offsetWidth, hh = card.offsetHeight;
    let left = x + 18, top = y + 18;
    if (left + w > g.width - 8) left = x - 18 - w;
    if (top + hh > g.height - 8) top = y - 18 - hh;
    card.style.left = `${Math.max(8, left)}px`;
    card.style.top = `${Math.max(8, top)}px`;
  };
  // The questions to the graph about this stop's artist, and under them the answer to the one that is open.
  const QUESTIONS = {
    next: ["Played next", `Played right after ${t.artist}`, "/api/ask/next", { artist: t.artistKey }, readNext],
    far: ["How far from here", `How far it is from ${t.artist}`, "/api/ask/far", { artist: t.artistKey, playable: $("playable").checked }, readFar],
  };
  const slot = h("div", { class: "slot" }), buttons = {};
  const open = async (name) => {
    state.selected.ask = name;
    for (const key in buttons) buttons[key].setAttribute("aria-pressed", String(key === name));
    list.hidden = !!name;             // the answer takes the place of the list of crossing shows
    if (!name) {
      put(slot);
      return place();
    }
    const [, title, path, params, read] = QUESTIONS[name];
    const answer = answerBox(title, { close: () => open(null) });
    put(slot, answer.box);
    place();
    if (await answerInto(answer, path, params, read)) {
      place();
      card.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  };
  for (const name in QUESTIONS) {
    buttons[name] = asks(QUESTIONS[name][0], { "aria-pressed": "false", onclick: () => open(state.selected.ask === name ? null : name) });
  }
  card.replaceChildren(
    h("h3", {}, h("span", { text: t.artist }), s.kind ? h("span", { class: "chip", text: s.kind }) : null),
    h("button", { class: "x", type: "button", "aria-label": "Close", text: "×", onclick: closeCard }),
    h("div", { class: "trk" }, picture(t.artworkURL || l.e.show.imageURL, 44, { colour: showColour(l.e.show), lazy: false }),
      h("div", {}, h("b", { text: t.title, title: t.title }), h("span", { text: `${l.e.show.title} · ${l.e.show.stationName}` })),
      heart(t)),
    h("p", { text: groups.length
      ? `${plural(t.otherShows, "other show")} played this artist, from ${makers}. Pick one to look at it beside the route.`
      : "No other show in the store played this artist." }),
    list,
    h("div", { class: "gqs" }, buttons.next, buttons.far),
    slot,
    h("div", { class: "acts" },
      r.playable && !l.b ? h("button", { class: "btn", type: "button", text: "Play from here", onclick: () => { player.jump(k, i); closeCard(); } }) : null,
      s.kind !== "start" ? h("button", { class: "btn", type: "button", text: "Start here", onclick: () => go({ ...current(), from: t.artistKey }) }) : null,
      s.kind !== "goal" ? h("button", { class: "btn", type: "button", text: "Go here", onclick: () => go({ ...current(), to: t.artistKey }) }) : null),
  );
  card.setAttribute("aria-label", t.artist);
  card.hidden = false;
  place();
  g.halo.setAttribute("cx", x);
  g.halo.setAttribute("cy", y);
  g.halo.setAttribute("style", `fill:${showColour(l.e.show)}`);
  g.halo.setAttribute("visibility", "visible");
  for (const row of document.querySelectorAll(".tr")) row.classList.toggle("on", row.dataset.artist === t.artistKey);
  card.scrollIntoView({ block: "nearest", inline: "nearest" });
  if (asking) open(asking);
}

function closeCard() {
  $("card").hidden = true;
  $("card").replaceChildren();      // an answer still on its way finds its box gone, and stays out
  state.selected = null;
  if (state.geometry?.halo) state.geometry.halo.setAttribute("visibility", "hidden");
  for (const row of document.querySelectorAll(".tr.on")) row.classList.remove("on");
}

// ---------- liner notes

// They stand in a shelf at the right: closed, it shows the covers of the route's tracks, show by
// show; pulled out, the notes themselves.
function pull(open, keep = true) {
  const shelf = $("shelf");
  if (shelf.classList.contains("out") === open) return;
  shelf.classList.toggle("out", open);
  $("shelf-tab").setAttribute("aria-expanded", String(open));
  $("shelf-tab").title = open ? "Put the liner notes back" : "Pull out the liner notes";
  if (keep) try { localStorage.setItem("segue.shelf", open ? "open" : "closed"); } catch (error) { /* private windows keep nothing */ }
}

function notes() {
  const r = state.route, box = $("notes");
  $("shelf-n").textContent = r ? plural(r.tracks, "track") : "";
  if (!r) {
    put($("spines"));
    return box.replaceChildren(h("p", { class: "none", text: "The tracks of a route appear here." }));
  }
  put($("spines"), r.excerpts.flatMap((e, k) => [
    h("div", { class: "spine", style: `--c:${showColour(e.show)}` }, e.tracks.map((t, i) => {
      const cover = picture(t.artworkURL || e.show.imageURL, 40, { colour: showColour(e.show) });
      Object.assign(cover.dataset, { k, i });
      cover.title = `${t.credit}: ${t.title}`;
      return cover;
    })),
    k < r.excerpts.length - 1 ? h("i", { class: "ring", title: `Both shows played ${r.changesAt[k]}` }) : null]));
  const blocks = [];
  r.excerpts.forEach((e, k) => {
    const s = e.show, timed = e.startsAt != null;
    const meta = [`tracks ${e.from + 1} to ${e.to + 1} of ${s.plays}`];
    if (timed) meta.push(minutes(e.endsAt - e.startsAt));
    if (!s.playable) meta.push("no sound left");
    else if (s.playableUntil) meta.push(`in the archive until ${day(s.playableUntil, false)}`);
    blocks.push(h("div", { class: "excerpt", style: `border-color:${showColour(s)}` },
      h("div", { class: "top" }, picture(s.imageURL, 46, { colour: showColour(s) }), h("div", {},
        h("h3", {}, s.webURL ? h("a", { href: s.webURL, target: "_blank", rel: "noopener", text: s.title, title: "Open the show at the station" }) : s.title),
        h("div", { class: "by", text: [s.by === s.title ? null : s.by, s.stationName, day(s.airedAt)].filter(Boolean).join(" · ") }),
        h("div", { class: "meta", text: meta.join(" · ") }),
        genreBar(s.genres),
        asks("More like this show", { "aria-expanded": "false", "data-like-button": k,
          onclick: () => likeShow(k, state.like?.k === k ? null : "meaning") }))),
      h("div", { "data-like": k }),
      e.tracks.map((t, i) => {
        const length = timed ? (i < e.tracks.length - 1 ? e.tracks[i + 1].timecode : e.endsAt) - t.timecode : t.duration;
        return h("div", { class: "tr", "data-artist": t.artistKey, "data-k": k, "data-i": i },
          h("button", { class: "go", type: "button",
            title: r.playable ? `Play from here: ${t.credit}, ${t.title}` : `${t.credit}: ${t.title}`,
            onclick: () => { if (r.playable) player.jump(k, i); else openCard(k, i); } },
            picture(t.artworkURL, 22), h("b", { text: t.credit }), h("span", { text: t.title }), length > 0 ? h("time", { text: clock(length) }) : null),
          heart(t),
          h("button", { class: "ask", type: "button", title: `What DJs played right after ${t.artist}`,
            "aria-label": `Ask the graph what DJs played right after ${t.artist}`, onclick: () => openCard(k, i, "next") }, mark()));
      })));
    if (k < r.excerpts.length - 1) {
      blocks.push(h("div", { class: "chg" }, h("i", { class: "ring" }), h("span", {}, "Both played ", h("b", { text: r.changesAt[k] }), ": the route changes show")));
    }
  });
  box.replaceChildren(
    ...blocks,
    h("div", { class: "end" }, h("i", { class: "ring" }), h("span", {}, "You have arrived at ", h("b", { text: r.to.name }))),
    h("div", { class: "foot", text: "Each excerpt is a stretch of one radio show, in the order its DJ played it." }),
  );
}

// ---------- the player

const ICONS = { play: "M5 3v10l8-5z", pause: "M4.5 3h2.6v10H4.5zM8.9 3h2.6v10H8.9z" };

// The scrubber: one piece per excerpt, as long as the excerpt lasts, with a notch where each track starts.
function strip() {
  const r = state.route, box = $("strip");
  box.replaceChildren();
  if (!r || !r.playable) return;
  for (const e of r.excerpts) {
    const length = e.endsAt - e.startsAt, colour = showColour(e.show);
    box.append(h("div", { class: "seg", style: `flex:${Math.max(length, 1)}` },
      h("div", { class: "rest", style: `background:${colour}` }),
      h("div", { class: "done", style: `background:${colour};width:0` }),
      e.tracks.slice(1).map((t) => h("i", { style: `left:${(((t.timecode - e.startsAt) / length) * 100).toFixed(2)}%` }))));
  }
  box.append(h("span", { class: "head", style: "left:0" }));
}

// What a start is waiting for, said once it has waited 2.5 s: most starts take less.
let loadingSince = 0, loadingTimer;
function waitingText(p, show) {
  if (p.status !== "loading" || performance.now() - loadingSince < 2500) return "";
  if (p.again) return `${show.stationName} is slow to answer. Asking once more…`;
  return p.step === "address" ? `Asking ${show.stationName} where its recording of ${show.title} is…`
    : `Waiting for ${show.stationName} to send ${show.title}…`;
}

// Called by the player whenever what it plays, or where it is, changes.
function playing(p) {
  const before = state.playing;
  state.playing = p;
  if (state.notes.size && before.status === "idle" && p.status !== "idle") {      // the first press of play puts the notes away
    showNotes([]);
    drawMap();
  }
  if (p.status === "loading" && before.status !== "loading") {
    loadingSince = performance.now();
    clearTimeout(loadingTimer);
    loadingTimer = setTimeout(() => playing(state.playing), 2550);
  }
  const r = state.route, bar = $("nowbar");
  bar.hidden = !r;
  if (!r) return;
  const silent = !r.playable;
  bar.classList.toggle("silent", silent);
  for (const id of ["prev", "play", "next"]) $(id).disabled = silent;
  $("strip").parentElement.hidden = silent;
  $("playable-route").hidden = !silent || r.playableOnly;
  $("np-like").hidden = silent || !state.canLike || p.status === "idle";
  noteFour();
  if (silent) {
    $("art").replaceChildren();
    $("art").style.background = "";
    $("np-title").textContent = "Part of this route has no sound";
    const why = (s) => s.hasTrackTimes ? `${s.title} has left ${s.stationName}'s archive`
      : `${s.stationName} published no track times for ${s.title}`;
    $("np-sub").textContent = [...new Set(r.excerpts.filter((e) => !e.show.playable).map((e) => why(e.show)))].join(" · ");
    return;
  }
  const e = r.excerpts[p.k], t = e.tracks[p.i], idle = p.status === "idle";
  if ($("np-like").track !== t) setHeart($("np-like"), t);
  $("np-title").textContent = idle ? `${r.from.name} to ${r.to.name}` : t.title;
  $("np-sub").textContent = p.status === "error" ? `Could not play: ${p.message}`
    : idle ? `${plural(r.tracks, "track")} · ${minutes(p.total)} · from the stations' own archives`
      : p.status === "paused" && p.message ? p.message
      : p.status === "ended" ? `You have arrived at ${r.to.name}`
      : waitingText(p, e.show) || `${t.credit} · ${e.show.title}`;
  const shown = idle ? null : t.artworkURL || e.show.imageURL;
  if ($("art").dataset.src !== (shown || "")) {
    $("art").dataset.src = shown || "";
    $("art").replaceChildren(shown ? h("img", { src: smaller(shown, 46), alt: "", referrerpolicy: "no-referrer" }) : "");
  }
  $("art").style.background = showColour(e.show);
  const on = p.status === "playing" || p.status === "loading";
  $("play-icon").setAttribute("d", on ? ICONS.pause : ICONS.play);
  $("play").setAttribute("aria-label", on ? "Pause" : "Play");
  $("play").classList.toggle("busy", p.status === "loading");
  $("elapsed").textContent = clock(p.position);
  const left = Math.max(0, p.total - p.position);
  $("remaining").textContent = (left >= 1 ? "−" : "") + clock(left);
  const box = $("strip"), pieces = box.querySelectorAll(".seg"), segments = player.segments();
  segments.forEach((s, k) => {
    const share = Math.min(1, Math.max(0, (p.position - s.offset) / s.length));
    if (pieces[k]) pieces[k].querySelector(".done").style.width = `${(share * 100).toFixed(2)}%`;
  });
  const head = box.querySelector(".head"), piece = pieces[p.k];
  if (head && piece) {
    const within = Math.min(1, Math.max(0, (p.position - segments[p.k].offset) / segments[p.k].length));
    head.style.left = `${piece.offsetLeft + piece.offsetWidth * within}px`;
  }
  box.setAttribute("aria-valuemax", Math.round(p.total));
  box.setAttribute("aria-valuenow", Math.round(p.position));
  box.setAttribute("aria-valuetext", idle ? "not started" : `${t.credit}, ${t.title}`);
  if (before.k !== p.k || before.i !== p.i || before.status !== p.status) markNow();
  else travel();
}

// Where the route has got to, on the map: at the stop of the track that is on when it begins, and on
// from there as it plays, so that it reaches the next stop as the next track starts. The last track a
// show gives goes down the link instead, to the ring where the next show takes over. It does so
// where motion is to be reduced, too: it marks progress, as the strip in the player does, and only
// the glide between two places is left out there (in the stylesheet).
function whereNow() {
  const p = state.playing, g = state.geometry, l = g.lines[p.k], part = player.segments()[p.k];
  const x = g.X(l, p.i), y = g.ys[p.k];
  if (!part) return [x, y];
  const from = part.tracks[p.i], to = part.tracks[p.i + 1] ?? part.length;
  const done = to > from ? Math.min(1, Math.max(0, (p.position - part.offset - from) / (to - from))) : 0;
  if (p.i < l.n - 1) return [x + done * (g.X(l, p.i + 1) - x), y];
  return p.k < state.route.excerpts.length - 1 ? [x, y + done * (g.ys[p.k + 1] - y)] : [x, y];
}

// Moves the mark there. It glides, except when it has just been drawn or shown: then it is simply there.
function travel(atOnce = false) {
  const g = state.geometry;
  if (!g?.nowRing || g.nowRing.getAttribute("visibility") !== "visible") return;
  const [x, y] = whereNow();
  for (const mark of [g.nowRing, g.nowHalo]) {
    if (atOnce) mark.style.transition = "none";
    mark.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    if (atOnce) {
      mark.getBoundingClientRect();
      mark.style.transition = "";
    }
  }
}

// Marks the track that is on: in the liner notes, and on the map as a ring that travels the route.
function markNow() {
  const p = state.playing, g = state.geometry, started = !["idle", "ended"].includes(p.status) && state.route?.playable;
  for (const row of document.querySelectorAll(".tr, .spine .pic")) {
    const k = Number(row.dataset.k), i = Number(row.dataset.i);
    row.classList.toggle("now", !!started && k === p.k && i === p.i);
    row.classList.toggle("past", !!started && (k < p.k || (k === p.k && i < p.i)));
  }
  for (const id of ["bands", "signs"]) [...$(id).children].forEach((e, k) => e.classList.toggle("now", !!started && k === p.k));
  if (!g?.nowRing) return;
  const l = started ? g.lines[p.k] : null, shown = g.nowRing.getAttribute("visibility") === "visible";
  for (const mark of [g.nowRing, g.nowHalo]) mark.setAttribute("visibility", l ? "visible" : "hidden");
  if (!l) return;
  g.nowHalo.style.fill = showColour(l.e.show);
  travel(!shown);
}

const player = createPlayer([$("deck-a"), $("deck-b")], {
  resolve: (show, fresh) => api("/api/stream", { show, fresh }),
  onChange: playing,
});
window.segue = { player, state };     // for looking at it from the console

// ---------- agents: what they call shows here

function ago(at) {
  const minutesAgo = Math.floor((Date.now() - at) / 60000);
  return minutesAgo < 1 ? "just now" : minutesAgo < 60 ? `${minutesAgo} min ago` : `${Math.floor(minutesAgo / 60)} h ago`;
}

// The foot of the sidebar: who called last, what, and when. A call that found a route leads to it.
function agentStatus(call = state.agent) {
  state.agent = call;
  $("agent-last").hidden = !call;
  if (!call) return;
  $("agent-dot").classList.toggle("fresh", Date.now() - call.at < 5 * 60000);
  $("agent-who").textContent = `${call.by}, ${ago(call.at)}`;
  const button = $("agent-call");
  button.textContent = call.text;
  button.classList.toggle("goes", !!call.journey);
  button.title = call.journey ? "Show this route" : "";
}

// The page shows an agent's call and does nothing else with it: it may be open in several browsers,
// or in none that is looked at, so a call neither changes the route nor starts the player. What an
// agent writes into the graph (a like, a show) is read again by every page.
function listen() {
  const source = new EventSource("/events");     // reconnects by itself when the app restarts
  source.onmessage = (event) => {
    const e = JSON.parse(event.data);
    if (e.type === "hello") return agentStatus(e.call);
    if (e.type === "likes") return loadLikes();     // a like was written, here or by an agent
    if (e.type === "graph") {                       // shows were added or taken out, here or by an agent
      newGraph(e);
      return graphChanged(e);
    }
    if (e.type === "call") agentStatus(e);
  };
  $("agent-call").addEventListener("click", () => { if (state.agent?.journey) go(state.agent.journey); });
  setInterval(() => agentStatus(), 30000);       // keeps "2 min ago" true
}

// ---------- the statement

function highlight(cypher) {
  return cypher.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/:([A-Z][A-Za-z_]*(?:\|[A-Z_]+)*)/g, ":<i>$1</i>")
    .replace(/\b(OPTIONAL MATCH|MATCH|MERGE|ON CREATE SET|DELETE|WITH|WHERE|RETURN|ORDER BY|LIMIT|ALL SHORTEST|SHORTEST \d+|UNION ALL|VECTOR INDEX|FULLTEXT INDEX|CALL|SEARCH|SCORE|UNWIND|COUNT|COLLECT|DISTINCT|DESC|FOR|AS|IN|AND|OR|NOT|CASE|WHEN|THEN|ELSE|END)\b/g, "<u>$1</u>")
    .replace(/(\$[a-z]+)/g, "<em>$1</em>");
}

const sameRoute = (a, b) => a.excerpts.length === b.excerpts.length
  && a.excerpts.every((e, k) => e.show.id === b.excerpts[k].show.id && e.from === b.excerpts[k].from && e.to === b.excerpts[k].to);

// The two ways "more like this show" is asked: [name, label on its tab].
const LIKE_TABS = [["meaning", "by meaning"], ["shared", "by moods and styles"]];

// Puts a statement into the panel: the Cypher, how long it took, and what its parameters were.
function statement(cypher, ms, params) {
  state.cypher = cypher || "";
  $("cypher").innerHTML = cypher ? highlight(cypher) : "";
  $("querytime").textContent = ms != null ? `${ms} ms${state.relate ? ` · Relate ${state.relate}` : ""}` : "";
  const given = Object.entries(params || {});
  put($("params"), given.flatMap(([name, value], n) => [n ? " · " : "", h("em", { text: "$" + name }), ` = ${value}`]));
  $("params").title = given.map(([name, value]) => `$${name} = ${value}`).join(" · ");
}

// The panel shows one statement: the route's, or the last question's. It keeps its height whatever
// it shows, so the map above it stays where it is.
function query() {
  const r = state.route, q = state.asked, open = $("querytoggle").getAttribute("aria-expanded") === "true";
  const asked = state.panel === "asked" && !!q;
  $("query").hidden = !open || (!r && !q);
  $("which").hidden = !q;
  $("which-route").setAttribute("aria-selected", String(!asked));
  $("which-route").disabled = !r;
  $("which-asked").setAttribute("aria-selected", String(asked));
  if (q) {
    $("which-asked").textContent = short(q.title, 46);
    $("which-asked").title = q.title;
  }
  $("tabs").hidden = asked || !r;
  $("tab-index").setAttribute("aria-selected", String(state.tab === "index"));
  $("tab-lines").setAttribute("aria-selected", String(state.tab === "lines"));
  const verdict = $("verdict");
  const say = (...parts) => { put(verdict, parts); verdict.title = verdict.textContent; };
  if (asked) {
    statement(q.cypher, q.ms, q.params);
    return say(q.verdict || "");
  }
  if (!r) {
    statement("", null);
    return say("");
  }
  const ends = { from: r.from.key, to: r.to.key };
  if (state.tab === "index") {
    statement(r.cypher, r.searchMs, ends);
    return say("The loader keeps every excerpt a show offers as one edge between two artists, so a route is a shortest path. The rule: ", RULE, ".");
  }
  const l = state.lines;
  if (!l) {
    statement("", null);
    $("cypher").textContent = "Searching along the lines…";
    return say("");
  }
  if (l.found) {
    statement(l.cypher, l.searchMs, ends);
    const times = Math.round(l.searchMs / Math.max(r.searchMs, 0.01));
    const same = sameRoute(l, r) ? "The same route"
      : l.changes === r.changes && l.tracks === r.tracks ? "Another route of the same length"
        : `A different route (${changesText(l.changes)}, ${plural(l.tracks, "track")})`;
    say(h("b", { text: same }), ` without the index: one statement per number of excerpts, tried in turn. ${l.searchMs} ms against ${r.searchMs} ms${times > 1 ? `, ${number(times)} times as long` : ""}.`);
  } else {
    statement("", l.searchMs);
    say(h("b", { text: "Not found along the lines." }), r.hops > 3
      ? ` That search stops at three excerpts of up to eight tracks, and each further one costs about ten times more; this route needs ${r.hops}. The index finds it in ${r.searchMs} ms.`
      : ` The index finds this route in ${r.searchMs} ms.`);
  }
}

async function showLines() {
  state.tab = "lines";
  query();
  if (state.lines || !state.route) return;
  const asked = state.route, j = current();
  try {
    const found = await api("/api/route", { from: j.from, to: j.to, playable: asked.playableOnly, via: "lines" });
    if (state.route !== asked) return;
    state.lines = found;
  } catch (error) {
    if (state.route !== asked) return;
    state.lines = { found: false, searchMs: null };
  }
  query();
}

// ---------- what the graph answered, as the page shows it: one reader per question

const who = (row) => `${plural(row.shows, "show")} · ${row.djs > 1 ? `${row.djs} DJs: ` : ""}${row.by.join(", ")}`;
const MAKERS = "A pair of hosts counts as one DJ, and a series stands in where no DJ is named.";

// A route from or to an artist that an answer names. With both ends known the map shows it;
// with one, that end is filled in and the other field waits.
function routeWith(side, artist) {
  const j = current(), other = side === "from" ? "to" : "from";
  if (j[other] && j[other] !== artist.key) return go({ ...j, [side]: artist.key });
  setField(side, artist);
  $(other).focus();
}

// An artist an answer names, with the two ways on from there.
function artistRow(a, note) {
  return h("div", { class: "line-row" },
    h("div", { class: "what" }, h("b", { text: a.name, title: a.name }), note ? h("span", { text: note, title: note }) : null),
    h("button", { class: "mini", type: "button", text: "From", "aria-label": `Start from ${a.name}`, onclick: () => routeWith("from", a) }),
    h("button", { class: "mini", type: "button", text: "To", "aria-label": `Go to ${a.name}`, onclick: () => routeWith("to", a) }));
}

function readNext(answer) {
  if (!answer.asked) return { say: sentence(answer.reason) };
  return { cypher: answer.cypher, ms: answer.ms, params: answer.params,
    verdict: `The pattern is the data: a play, the next play of the same show, and the artist of each. ${MAKERS}`,
    say: answer.next.length ? "What DJs played straight after, the ones several DJs chose first."
      : `Nothing in the store was played right after ${answer.artist.name}.`,
    rows: answer.next.map((row) => artistRow(row, who(row))) };
}

function readFar(answer) {
  if (!answer.asked) return { say: sentence(answer.reason) };
  const most = Math.max(1, ...answer.distances.map((d) => d.artists));
  const usual = answer.distances.find((d) => d.artists === most), last = answer.distances.at(-1);
  return { cypher: answer.cypher, ms: answer.ms, params: answer.params,
    verdict: "One shortest path to every other artist, counted by its length. A route can need one excerpt more, where two in a row do not fit together.",
    say: !answer.reached ? `No other artist can be reached from ${answer.artist.name}${answer.playableOnly ? " through shows that still play" : ""}.`
      : [h("b", { text: `${number(answer.reached)} of ${number(answer.everyone)}` }), " other artists can be reached",
        answer.playableOnly ? " through shows that still play" : "", usual ? `, most of them in ${plural(usual.excerpts, "excerpt")}` : "",
        `. ${number(answer.unreached)} cannot.`],
    rows: [h("div", { class: "dist" }, answer.distances.flatMap((d) => [
      h("span", { text: plural(d.excerpts, "excerpt") }),
      h("span", { title: `For example ${d.some.map((x) => x.name).join(", ")}` }, h("i", { class: "bar", style: `width:${(100 * d.artists / most).toFixed(1)}%` })),
      h("span", { class: "n", text: number(d.artists) }),
    ])), last ? h("div", { class: "board" }, h("span", { text: `Farthest, ${plural(last.excerpts, "excerpt")} away:` }),
      last.some.slice(0, 3).map((x) => h("button", { class: "mini", type: "button", text: x.name, title: `The route from ${answer.artist.name} to ${x.name}`,
        onclick: () => go({ from: answer.artist.key, to: x.key, playable: answer.playableOnly }) }))) : null] };
}

// A show an answer names: what it is, why it is in the list, and its best-known artists to start from.
function showRow(s, note, why) {
  return h("div", { class: "show-row" },
    picture(s.imageURL, 38),
    h("div", { class: "what" },
      h("div", { class: "t" },
        s.webURL ? h("a", { href: s.webURL, target: "_blank", rel: "noopener", text: s.title, title: "Open the show at the station" }) : h("b", { text: s.title }),
        note ? h("span", { class: "note", text: note }) : null),
      h("div", { class: "by", text: [s.by === s.title ? null : s.by, s.stationName, day(s.airedAt), s.playable ? null : "no sound left"].filter(Boolean).join(" · ") }),
      genreBar(s.genres, 2),
      why ? h("div", { class: "why", text: why, title: why })
        : h("div", { class: "tags", title: [...s.moods, ...s.styles].join(", ") }, s.moods.slice(0, 3).map((m) => h("i", { text: m }))),
      h("div", { class: "board" }, h("span", { text: "Start from" }),
        s.artists.slice(0, 2).map((x) => h("button", { class: "mini", type: "button", text: x.name, title: `A route that starts at ${x.name}`, onclick: () => routeWith("from", x) })))));
}

function readLike(answer, tab) {
  if (!answer.asked) return { say: sentence(answer.reason) };
  const list = answer[tab], n = answer.meaning.shows.length;
  const both = `${answer.inBoth === 0 ? "No show is" : answer.inBoth === 1 ? "One show is" : `${answer.inBoth} shows are`} in both lists of ${n}. `;
  return { cypher: list.cypher, ms: list.ms, params: answer.params,
    title: `Shows like ${answer.show.title}, ${LIKE_TABS.find(([name]) => name === tab)[1]}`,
    verdict: both + (tab === "meaning" ? "This one uses the show's own vector as the search argument: no model runs."
      : "This one is a pattern: the moods and styles two shows share, as a share of all they have."),
    rows: list.shows.map((s) => tab === "meaning" ? showRow(s, `${s.score.toFixed(2)} alike`)
      : showRow(s, `${Math.round(s.score * 100)}% shared`, `Shares ${s.shared.join(", ")}`)) };
}

function readFeel(answer) {
  if (!answer.asked) return { say: sentence(answer.reason) };
  return { cypher: answer.cypher, ms: answer.ms, params: answer.params,
    title: `Shows that fit “${answer.text}”`,
    verdict: answer.byMeaning && answer.byWords ? "Two searches in one statement: by meaning, over what the curator wrote about each show, and by words, over titles, summaries, styles and moods. A show's place in each list gives it points, and the best-known artists it played come from the graph."
      : !answer.byWords ? "By meaning only: the text has no words to look up."
        : answer.modelPending ? "By words only for now: the model that turns a text into a vector is still loading."
          : "By words only: the model that turns a text into a vector could not be loaded.",
    say: answer.shows.length ? null : `No show${answer.playableOnly ? " that still plays" : ""} fits.` };
}

function readAgreed(answer) {
  return { cypher: answer.cypher, ms: answer.ms, params: answer.params,
    verdict: "Every pair of plays in a row, grouped by its two artists. Only DJs a show names count, and a pair of hosts is one DJ; a show that names none is left out.",
    say: [h("b", { text: plural(answer.segues.length, "segue") }), ", one artist straight into another, that two or more named DJs played."],
    rows: answer.segues.map((x) => h("button", { class: "jr", type: "button", title: `${x.first} → ${x.then}, played by ${x.by.join(", ")}. Shows a route between the two.`,
      onclick: () => go({ from: x.fromKey, to: x.toKey, playable: $("playable").checked }) },
      h("b", { text: `${x.first} → ${x.then}` }), h("span", { text: `${plural(x.djs, "DJ")} · ${plural(x.shows, "show")}` }))) };
}

// Who the paths between far-apart artists run through. A row opens the two farthest apart that the
// artist lies between, through all shows as the count is; the route the map then finds is its own,
// and need not pass the artist.
function readBetween(answer) {
  return { cypher: answer.cypher, ms: answer.ms, params: answer.params,
    verdict: `Relate has no centrality to call, so it is counted: one shortest path for every pair of the DJs' most-played artists, ${number(answer.pairs)} searches in one statement, through all shows.`,
    say: answer.artists.length ? "The artists those paths pass most often: how many paths, and the two farthest apart that the artist lies between." : "No path passes anyone.",
    rows: answer.artists.map((x) => h("button", { class: "jr", type: "button",
      title: `${x.artist} is on ${plural(x.routes, "path")}, from ${plural(x.starts, "artist")} to ${plural(x.goals, "artist")}. The farthest two are ${x.farthest.from} and ${x.farthest.to}, ${plural(x.farthest.excerpts, "excerpt")} apart. Shows a route between them, through all shows.`,
      onclick: () => go({ from: x.farthest.fromKey, to: x.farthest.toKey, playable: false }) },
      h("b", { text: x.artist }),
      h("span", { text: `${number(x.routes)} · ${x.farthest.from} → ${x.farthest.to}` }))) };
}

// "More like this show", in the liner notes under the show it is about. It is asked two ways;
// `tab` says which list is on show, and none closes it.
async function likeShow(k, tab) {
  const r = state.route;
  state.like = tab && r ? { k, tab } : null;
  for (const button of document.querySelectorAll("[data-like-button]")) {
    button.setAttribute("aria-expanded", String(!!state.like && Number(button.dataset.likeButton) === k));
  }
  for (const slot of document.querySelectorAll("[data-like]")) put(slot);
  if (!state.like) return;
  pull(true);
  const slot = document.querySelector(`[data-like="${k}"]`), s = r.excerpts[k].show;
  const answer = answerBox(`Shows like ${s.title}`, { close: () => likeShow(k, null), tabs: LIKE_TABS, chosen: tab, pick: (name) => likeShow(k, name) });
  put(slot, answer.box);
  slot.parentElement.scrollIntoView({ block: "nearest" });
  if (await answerInto(answer, "/api/ask/like", { show: s.id }, (got) => readLike(got, tab))) answer.box.scrollIntoView({ block: "nearest" });
}

// The store-wide question, at the foot of the sidebar's numbers.
async function agreedSegues() {
  const button = $("agreed"), slot = $("agreed-box"), open = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", String(open));
  if (!open) return put(slot);
  const answer = answerBox("Segues DJs agree on", { close: agreedSegues });
  put(slot, answer.box);
  if (await answerInto(answer, "/api/ask/agreed", {}, readAgreed)) answer.box.scrollIntoView({ block: "nearest" });
}

async function betweenArtists() {
  const button = $("between"), slot = $("between-box"), open = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", String(open));
  if (!open) return put(slot);
  const answer = answerBox("Artists that connect the DJs", { close: betweenArtists });
  put(slot, answer.box);
  if (await answerInto(answer, "/api/ask/between", {}, readBetween)) answer.box.scrollIntoView({ block: "nearest" });
}

// ---------- likes: the one thing that is written into the graph

const HEART = "M8 13.7S2.4 10.1 2.4 6.3A3.1 3.1 0 0 1 8 4.5a3.1 3.1 0 0 1 5.6 1.8c0 3.8-5.6 7.4-5.6 7.4z";

// Sets a heart to its track: pressed when the graph holds the like.
function setHeart(button, t) {
  const on = state.likes.has(t.trackKey);
  button.track = t;
  button.setAttribute("aria-pressed", String(on));
  button.setAttribute("aria-label", `${on ? "Take back the like for" : "Like"} ${t.credit}, ${t.title}`);
  button.title = on ? "Liked: it is in the graph. Click to take it back." : "Like: writes it into the graph";
  return button;
}

// A heart on a track, wherever the track is shown. None where this Segue cannot write.
function heart(t) {
  if (!state.canLike || !t.trackKey) return null;
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = `<path d="${HEART}"/>`;
  const button = h("button", { class: "heart", type: "button" }, svg);
  button.addEventListener("click", (event) => { event.stopPropagation(); toggleLike(button.track); });
  return setHeart(button, t);
}

// "1 relationship created, 2 properties set": what a write changed, as Relate counted it.
const wrote = (counters) => Object.entries(counters || {}).map(([name, n]) => {
  const [what, did] = name.split("_");
  return `${number(n)} ${n === 1 ? what.replace(/ies$/, "y").replace(/s$/, "") : what} ${did}`;
}).join(", ") || "nothing, it was so already";

// Writes a like into the graph, or takes it back, and shows the statement that did.
async function toggleLike(t) {
  const liked = !state.likes.has(t.trackKey);
  let got;
  try {
    got = await (await fetch("/api/like", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ track: t.trackKey, liked }) })).json();
  } catch (error) {
    got = { ok: false };
  }
  if (got.ok) {
    if (liked) $("likes-fold").open = true;      // where the like went
    showStatement({ title: `${liked ? "Liked" : "Like taken back"}: ${got.credit}, ${got.title}`, cypher: got.cypher, ms: got.ms,
      params: { ...got.params, track: short(got.params.track, 34) },
      verdict: (liked ? "A write, the only kind Segue makes. MERGE makes the listener at the first like and the LIKED edge once; liking again changes nothing."
        : "The like's edge is deleted; the track and the listener stay.") + ` Relate committed it as it ran: ${wrote(got.written)}.` }, false);
  }
  await loadLikes();      // also when it failed: the hearts then say what the graph holds
}

// A liked track in the sidebar: its heart, and a route from or to its artist.
function likeRow(l) {
  const a = { key: l.artistKey, name: l.artist }, sub = l.via && l.via !== "page" ? `${l.title} · noted by ${l.via}` : l.title;
  return h("div", { class: "line-row like-row" }, heart(l),
    h("div", { class: "what" }, h("b", { text: l.credit, title: l.credit }), h("span", { text: sub, title: sub })),
    h("button", { class: "mini", type: "button", text: "From", "aria-label": `Start from ${a.name}`, onclick: () => routeWith("from", a) }),
    h("button", { class: "mini", type: "button", text: "To", "aria-label": `Go to ${a.name}`, onclick: () => routeWith("to", a) }));
}

// The sidebar's list of likes, and every heart on the page.
let allLikes = false;
function paintLikes() {
  for (const button of document.querySelectorAll(".heart")) if (button.track) setHeart(button, button.track);
  const likes = [...state.likes.values()], shown = allLikes ? likes : likes.slice(0, 4);
  $("likes-title").textContent = likes.length ? `You like · ${plural(likes.length, "track")}` : "You like";
  put($("likes"),
    !state.canLike ? h("p", { class: "none", text: state.readOnly ? "Likes are off here: this Segue is open to everyone and writes nothing. In a copy of your own, a like is written into the graph."
      : "Likes are off: another Segue has the store's working copy open." })
      : !likes.length ? h("p", { class: "none", text: "Press ♥ on a track, and the like is written into the graph." }) : null,
    shown.map(likeRow),
    likes.length > shown.length ? h("button", { class: "link", type: "button", text: `Show all ${likes.length}`, onclick: () => { allLikes = true; paintLikes(); } }) : null);
  $("from-likes").hidden = !likes.length;
  if (!likes.length && state.fromLikes) fromLikes(null);
}

// Reads the likes from the graph: at the start, and whenever one was written, here or by an agent.
async function loadLikes() {
  let got;
  try {
    got = await api("/api/likes");
  } catch (error) {
    return;
  }
  const could = state.canLike;
  state.canLike = got.writable;
  state.readOnly = Boolean(got.readOnly);
  state.likes = new Map(got.likes.map((l) => [l.track, { ...l, trackKey: l.track }]));
  forget("/api/ask/likes");
  if (could !== state.canLike && state.route) {      // hearts come and go with the right to write
    notes();
    markNow();
    playing(state.playing);
  }
  paintLikes();
  if (state.fromLikes) fromLikes(state.fromLikes, true);     // its answer has changed with the likes
}

const FROM_TABS = [["next", "played next"], ["shows", "shows"]];

function readFromLikes(answer, tab) {
  if (!answer.asked) return { say: sentence(answer.reason) };
  const list = answer[tab];
  if (tab === "next") {
    return { cypher: list.cypher, ms: list.ms, params: list.params, title: "Played after what you like",
      verdict: `From the listener along LIKED to the tracks and their artists, then one NEXT on in every show that played them. ${MAKERS}`,
      say: list.artists.length ? "What DJs played straight after the artists you like. Those that most of your likes lead to come first."
        : "Nothing in the store was played right after what you like.",
      rows: list.artists.map((a) => {
        const from = a.playedAfter[0], more = a.playedAfter.length > 1 ? ` and ${a.playedAfter.slice(1).map((x) => x.name).join(", ")}` : "";
        return h("button", { class: "jr", type: "button", title: `${a.name}, played straight after ${from.name}${more} by ${a.by.join(", ")}. Shows a route between the two.`,
          onclick: () => go({ from: from.key, to: a.key, playable: $("playable").checked }) },
          h("b", { text: `${from.name}${a.playedAfter.length > 1 ? ` +${a.playedAfter.length - 1}` : ""} → ${a.name}` }), h("span", { text: who(a) }));
      }) };
  }
  return { cypher: list.cypher, ms: list.ms, params: list.params, title: "Shows that played what you like",
    verdict: "A like is an edge like any other: from the listener to the tracks, to their artists, to the shows that played them. An artist that few shows play counts for more.",
    say: list.shows.length ? null : `No show${answer.playableOnly ? " that still plays" : ""} played them.`,
    rows: list.shows.map((s) => showRow(s, plural(s.liked.length, "artist"), `Played ${s.liked.join(", ")}`)) };
}

// "Where your likes lead", under the likes in the sidebar. It is asked two ways; `tab` says which
// list is on show, and none closes it.
async function fromLikes(tab, quiet = false) {
  state.fromLikes = tab || null;
  $("from-likes").setAttribute("aria-expanded", String(!!tab));
  const slot = $("from-likes-box");
  if (!tab) return put(slot);
  const answer = answerBox("Where your likes lead", { close: () => fromLikes(null), tabs: FROM_TABS, chosen: tab, pick: (name) => fromLikes(name), quiet });
  put(slot, answer.box);
  await answerInto(answer, "/api/ask/likes", { playable: $("playable").checked }, (got) => readFromLikes(got, tab));
}

// ---------- the sidebar

function journeys() {
  const now = current();
  $("journeys").replaceChildren(...state.journeys.map((j) => {
    const parts = [plural(j.changes + 1, "show")];
    if (j.seconds) parts.push(minutes(j.seconds));
    return h("button", { class: "jr" + (state.route && j.from.key === now.from && j.to.key === now.to ? " on" : ""), type: "button",
      // a suggested journey that has no sound left (only ever the first) opens through all shows
      onclick: () => go({ from: j.from.key, to: j.to.key, playable: j.playable !== false && $("playable").checked }) },
      h("b", { text: `${j.from.name} → ${j.to.name}` }), h("span", { text: parts.join(" · ") }));
  }));
}

function stats(s) {
  state.relate = s.relate || "";
  // The agents' address, or why there is none: a Segue open to everyone does not serve them.
  $("agents-say").replaceChildren(...(s.agents === false
    ? ["This Segue is open to everyone and does not serve agents. A copy of your own does, over MCP: ", h("code", { text: "http://127.0.0.1:8765/mcp" })]
    : ["The same functions as tools, over MCP: ", h("code", { text: `${location.origin}/mcp` })]));
  const rows = [["Shows", s.shows], ["DJs", s.djs], ["Artists", s.artists], ["Tracks played", s.plays]];
  $("stats").replaceChildren(
    ...rows.flatMap(([label, n]) => [h("dt", { text: label }), h("dd", { text: number(n) })]),
    h("dt", { text: "Stations" }), h("dd", { text: String(s.stations.length), title: s.stations.join(", ") }),
  );
}

// Shows came into the graph or left it: the numbers are asked for again, and so is every answer that
// was kept. A route on screen that ran through a show that is gone is looked for anew.
// The journey the listener was on before taking a route into a show that was added while Segue ran.
let journeyBefore = null;

function newGraph(event) {
  answers.clear();
  api("/api/stats").then(stats).catch(() => {});
  const gone = new Set((event.removed || []).map(String));
  if (!state.route?.excerpts?.some((excerpt) => gone.has(String(excerpt.show.id)))) return;
  // The route ran through a show that has been taken out again: back to the journey before it.
  const back = journeyBefore;
  journeyBefore = null;
  if (back != null && back !== location.hash) location.hash = back;
  else load();
}

// A description, as opposed to a name: what the search fields also take ("start from a feeling").
const EXAMPLES = ["late-night spiritual jazz", "a sunny Brazilian morning", "slow and heavy", "dub for a rainy day"];
const wordsIn = (text) => (text.match(/[\p{L}\p{N}]+/gu) || []).length;

// The sidebar's search: artists, DJs and shows by name, and under them the shows that fit the text
// as a description, found by meaning and by words in one statement.
function searchBox() {
  const input = $("q"), box = $("results");
  let timer, turn = 0, names = null, felt = null, opened = null;
  const pick = (side, artist) => {
    setField(side, artist);
    input.value = "";
    names = felt = null;
    render();
    submit();
  };
  const artistHit = (a, note) => h("div", { class: "hit-row artist" },
    h("b", { text: a.name, title: a.name }),
    h("div", { class: "sub" }, h("span", { text: note }),
      h("button", { class: "mini", type: "button", text: "From", "aria-label": `Start from ${a.name}`, onclick: () => pick("from", a) }),
      h("button", { class: "mini", type: "button", text: "To", "aria-label": `Go to ${a.name}`, onclick: () => pick("to", a) })));
  const render = () => {
    const found = names;
    box.hidden = !found;
    $("start").hidden = !!found;
    if (!found) return;
    const out = [];
    if (found.artists.length) {
      out.push(h("h2", { class: "sec", text: "Artists" }), ...found.artists.map((a) => artistHit(a, plural(a.shows, "show"))));
    }
    if (found.djs.length) {
      out.push(h("h2", { class: "sec", text: "DJs" }), ...found.djs.map((d) => h("div", { class: "hit-row" },
        h("div", { class: "what" }, h("b", { text: d.name }), h("span", { text: [d.station, d.shows != null ? plural(d.shows, "show") : null].filter(Boolean).join(" · ") })))));
    }
    if (found.shows.length) {
      out.push(h("h2", { class: "sec", text: "Shows" }), ...found.shows.map((s) => h("div", { class: "hit-row" },
        picture(s.imageURL, 30),
        h("div", { class: "what" }, h("b", { text: s.title }), h("span", { text: `${s.station} · ${day(s.airedAt)}` })))));
    }
    if (!out.length && !felt) out.push(h("p", { class: "none", text: `Nothing called “${found.query}”.` }));
    box.replaceChildren(...out);
    if (!felt) return;
    // Shows that fit the text. A show opens to its best-known artists, which is where a route can start.
    const answer = answerBox(`Shows that fit “${felt.text}”`);
    box.append(answer.box);
    const read = readFeel(felt);
    read.rows = (felt.shows || []).flatMap((s) => [
      h("button", { class: "hit-row", type: "button", "aria-expanded": String(opened === s.id),
        title: `${s.title} · ${s.by} · found by ${s.foundBy.join(" and by ")}`,
        onclick: () => { opened = opened === s.id ? null : s.id; render(); } },
        picture(s.imageURL, 30), h("div", { class: "what" }, h("b", { text: s.title }), h("span", { text: `${s.stationName} · ${day(s.airedAt)}` }))),
      opened === s.id ? h("div", { class: "of" }, s.artists.map((a) => artistHit(a, "played on it"))) : null]);
    answer.fill(read);
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const text = input.value.trim();
    if (text.length < 2) {
      ++turn;
      names = felt = null;
      return render();
    }
    timer = setTimeout(async () => {
      const mine = ++turn, still = () => mine === turn && input.value.trim() === text;
      const feeling = text.length < 3 ? null : ask("/api/ask/feel", { q: text, playable: $("playable").checked });
      feeling?.catch(() => {});
      try {
        const found = await api("/api/find", { q: text, limit: 6 });
        if (!still()) return;
        names = found;
        if (felt?.text !== text) felt = null;
        render();
        const got = await feeling;
        if (!got || !still()) return;
        felt = got;
        opened = got.shows?.[0]?.id ?? null;
        render();
        // By words only so far: ask again shortly, for as long as this text stands.
        if (got.modelPending) setTimeout(() => { if (still()) input.dispatchEvent(new Event("input")); }, 2500);
      } catch (error) { /* the next keystroke asks again */ }
    }, 160);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { input.value = ""; names = felt = null; render(); }
  });
  const example = EXAMPLES[Math.floor(Math.random() * EXAMPLES.length)];
  $("feel-hint").querySelector("span").textContent = `or a feeling: “${example}”`;
  $("feel-hint").addEventListener("click", () => {
    input.value = example;
    input.dispatchEvent(new Event("input"));
    input.focus();
  });
}

// A field for an artist: suggests names as you type; Enter takes the first. A description works
// too: under the names come artists of the shows that fit it.
function combo(side) {
  const input = $(side), menu = $(side + "-menu");
  let timer, items = [], felt = [], fits = "", active = -1, turn = 0;
  const close = () => {
    menu.hidden = true;
    active = -1;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  };
  const pick = (artist) => {
    setField(side, artist);
    items = [];
    felt = [];
    close();
    submit();
  };
  const paint = () => {
    const option = (a, n) => h("li", {
      role: "option", id: `${side}-option-${n}`, class: n === active ? "on" : "", "aria-selected": String(n === active),
      onmousedown: (event) => { event.preventDefault(); pick(a); },
    }, h("b", { text: a.name }), h("span", { text: a.note ?? plural(a.shows, "show") }));
    menu.replaceChildren(...items.map(option),
      ...(felt.length ? [h("li", { class: "grp", role: "presentation" }, mark(), h("span", { text: `Artists of shows that fit “${short(fits, 28)}”` }))] : []),
      ...felt.map((a, n) => option(a, items.length + n)));
    menu.hidden = !items.length && !felt.length;
    input.setAttribute("aria-expanded", String(!menu.hidden));
    if (active >= 0) input.setAttribute("aria-activedescendant", `${side}-option-${active}`);
    else input.removeAttribute("aria-activedescendant");
  };
  input.addEventListener("input", () => {
    delete input.dataset.key;
    clearTimeout(timer);
    const text = input.value.trim();
    if (text.length < 2) { items = []; felt = []; ++turn; return close(); }
    timer = setTimeout(async () => {
      const mine = ++turn;
      let found;
      try {
        found = await api("/api/find", { q: text, limit: 6 });
      } catch (error) { return; }
      if (mine !== turn) return;
      items = found.artists;
      felt = [];
      active = -1;
      paint();
      // Two words or more, or a text that names nobody, may be a description of what to hear.
      if (wordsIn(text) < 2 && items.length) return;
      let got;
      try {
        got = await ask("/api/ask/feel", { q: text, playable: $("playable").checked });
      } catch (error) { return; }
      if (mine !== turn || !got.asked) return;
      const taken = new Set(items.map((a) => a.key));
      for (const s of got.shows) {
        const a = s.artists.find((x) => !taken.has(x.key));
        if (!a || felt.length >= 6) continue;
        taken.add(a.key);
        felt.push({ ...a, note: short(s.title, 30) });
      }
      fits = text;
      paint();
      const read = readFeel(got);
      showStatement({ title: read.title, cypher: read.cypher, ms: read.ms, params: read.params, verdict: read.verdict }, false);
    }, 120);
  });
  input.addEventListener("keydown", (event) => {
    const all = [...items, ...felt];
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && all.length) {
      event.preventDefault();
      active = (active + (event.key === "ArrowDown" ? 1 : -1) + all.length) % all.length;
      paint();
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (!menu.hidden && all.length) pick(all[Math.max(active, 0)]);
      else submit();
    } else if (event.key === "Escape") {
      close();
    }
  });
  input.addEventListener("blur", () => setTimeout(close, 120));
  input.addEventListener("focus", () => input.select());
}

// ---------- start

function wire() {
  combo("from");
  combo("to");
  searchBox();
  $("journey").addEventListener("submit", (event) => { event.preventDefault(); submit(); });
  $("playable").addEventListener("change", () => go({ ...current(), playable: $("playable").checked }));
  $("back").addEventListener("click", () => {
    const j = current();
    go({ from: j.to, to: j.from, playable: j.playable });
  });
  $("querytoggle").addEventListener("click", () => {
    const button = $("querytoggle");
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
    query();
  });
  $("tab-index").addEventListener("click", () => { state.tab = "index"; query(); });
  $("tab-lines").addEventListener("click", showLines);
  $("which-route").addEventListener("click", () => { state.panel = "route"; query(); });
  $("which-asked").addEventListener("click", () => { state.panel = "asked"; query(); });
  $("agreed").addEventListener("click", agreedSegues);
  $("between").addEventListener("click", betweenArtists);
  $("from-likes").addEventListener("click", () => fromLikes(state.fromLikes ? null : "next"));
  $("np-like").addEventListener("click", () => { if ($("np-like").track) toggleLike($("np-like").track); });
  // The schema opens over the page and leaves it as it was; its statements go to the Cypher panel.
  for (const id of ["schema", "schema-link"]) {
    $(id).addEventListener("click", () => openSchema({ api, onStatement: (q) => showStatement(q, false) }));
  }
  // So does what the station has aired since: a show is added there, and a route to one of its artists asked for.
  $("onair").addEventListener("click", () => openOnAir({ api, from: () => current().from, onStatement: (q) => showStatement(q, false),
    onRoute: (way) => { journeyBefore ??= location.hash; go(way); } }));
  // The liner notes come out of their shelf by its tab or by a cover, which is then looked up in them.
  $("shelf-tab").addEventListener("click", () => pull(!$("shelf").classList.contains("out")));
  $("spines").addEventListener("click", (event) => {
    const cover = event.target.closest(".pic");
    pull(true);
    if (cover) document.querySelector(`.tr[data-k="${cover.dataset.k}"][data-i="${cover.dataset.i}"]`)?.scrollIntoView({ block: "center" });
  });
  // The notes of a first visit: the button in the header puts all of them away, or up again on this route.
  $("how").addEventListener("click", () => {
    showNotes(state.notes.size ? [] : allNotes(), true);
    drawMap();
  });
  $("note-play").addEventListener("click", () => putAway(4));
  try {
    notesDue = !["seen", "off"].includes(localStorage.getItem("segue.notes"));      // "off" is what an earlier version wrote
    if (localStorage.getItem("segue.shelf") === "open") pull(true, false);
  } catch (error) { notesDue = true; }
  $("by-dj").addEventListener("click", () => colourBy("dj"));
  $("by-genre").addEventListener("click", () => colourBy("genre"));
  try { if (localStorage.getItem("segue.colourBy") === "genre") state.colourBy = "genre"; } catch (error) { /* then by DJ */ }
  $("copy").addEventListener("click", async () => {
    if (!state.cypher) return;
    await navigator.clipboard.writeText(state.cypher);
    $("copy").textContent = "Copied";
    setTimeout(() => ($("copy").textContent = "Copy"), 1200);
  });
  $("surprise").addEventListener("click", async () => {
    const drawn = await api("/api/surprise", { playable: $("playable").checked });
    if (drawn.found) go({ from: drawn.from.key, to: drawn.to.key, playable: $("playable").checked });
  });
  // A click on the map closes the card. One inside the card stays there: what was clicked may be
  // gone from the page by the time the click arrives at the map.
  $("card").addEventListener("click", (event) => event.stopPropagation());
  $("scroll").addEventListener("click", closeCard);
  addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("card").hidden) closeCard();
  });
  addEventListener("hashchange", load);
  // Redraw when the map's room changes (window, query panel). Its outer size is watched: scrollbars
  // coming and going change the inner one.
  let resizing, room = "";
  new ResizeObserver(() => {
    const now = `${$("map").offsetWidth}x${$("map").offsetHeight}`;
    if (now === room || now === "0x0") return;
    const first = room === "";
    room = now;
    if (first) return;
    clearTimeout(resizing);
    resizing = setTimeout(drawMap, 100);
  }).observe($("map"));

  $("play").addEventListener("click", () => player.toggle());
  $("prev").addEventListener("click", () => player.previous());
  $("next").addEventListener("click", () => player.next());
  $("playable-route").addEventListener("click", () => go({ ...current(), playable: true }));
  const seek = (event) => {
    const p = state.playing, box = $("strip"), pieces = [...box.querySelectorAll(".seg")], segments = player.segments();
    if (!segments.length) return;
    const x = event.clientX - box.getBoundingClientRect().left;
    const k = Math.max(0, pieces.findLastIndex((piece) => piece.offsetLeft <= x));
    const within = Math.min(1, Math.max(0, (x - pieces[k].offsetLeft) / pieces[k].offsetWidth));
    player.start(segments[k].offset + within * segments[k].length);
  };
  $("strip").addEventListener("click", seek);
  $("strip").addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    player.start(state.playing.position + (event.key === "ArrowRight" ? 15 : -15));
  });
  addEventListener("keydown", (event) => {      // space plays and pauses, unless something else wants it
    if (event.key !== " " || event.target.closest("input, button, [role=button], [role=slider], a, pre")) return;
    event.preventDefault();
    player.toggle();
  });
}

async function start() {
  wire();
  listen();
  loadLikes();
  api("/api/stats").then(stats).then(query).catch(() => {});
  const suggested = api("/api/suggest").then((answer) => {
    state.journeys = answer.journeys;
    journeys();
  }).catch(() => {});
  if (!readHash().from && !readHash().to) {
    await suggested;
    const first = state.journeys[0];
    if (first) history.replaceState(null, "", hashOf({ from: first.from.key, to: first.to.key, playable: first.playable !== false }));
  }
  load();
}

start();
