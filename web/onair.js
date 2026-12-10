// New on air: what KEXP has aired since the store was built, and one show at a time into the graph
// (segue/kexp.py, segue/ingest.py). For a show that was added the dialog draws three things side
// by side: what the station answered, what of it became new nodes and relationships, and where
// those meet what was in the graph already. The added shows can be taken out again, all at once.

const SVG = "http://www.w3.org/2000/svg";
const TITLE = "New on air";
const MARK = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.5 5 12.5 3.5 9 12.5z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><circle cx="3.5" cy="5" r="2.3" fill="currentColor"/><circle cx="12.5" cy="3.5" r="2.3" fill="currentColor"/><circle cx="9" cy="12.5" r="2.3" fill="currentColor"/></svg>';

function make(space, tag, attrs = {}, ...children) {
  const e = space ? document.createElementNS(space, tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key === "text") e.textContent = value;
    else if (key === "onclick") e.addEventListener("click", value);
    else e.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child != null && child !== false) e.append(child);
  return e;
}
const h = (tag, attrs, ...children) => make(null, tag, attrs, ...children);
const s = (tag, attrs, ...children) => make(SVG, tag, attrs, ...children);

const number = (n) => n.toLocaleString("en");
const plural = (n, one, many = one + "s") => `${number(n)} ${n === 1 ? one : many}`;
const clock = (iso) => new Date(iso).toLocaleTimeString("en", { hour: "2-digit", minute: "2-digit", hour12: false });
const day = (iso) => new Date(iso).toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
const when = (iso) => `${new Date(iso).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" })}, ${clock(iso)}`;
const cut = (text, most) => (text.length > most ? text.slice(0, most - 1).trimEnd() + "…" : text);
const seconds = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`);

const STATES = { there: "came with the store", "on air": "on air now", "too recent": "not in KEXP's archive yet" };

async function post(path, body = {}) {
  const answer = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  try { return await answer.json(); } catch { return { ok: false, reason: `the app answered ${answer.status}` }; }
}

// What a write did, in words: "78 nodes and 456 relationships".
function wrote(written, verb = "created") {
  const nodes = written[`nodes_${verb}`] || 0, relationships = written[`relationships_${verb}`] || 0;
  return [nodes && plural(nodes, "node"), relationships && plural(relationships, "relationship")].filter(Boolean).join(" and ") || "nothing";
}

// The statements of one transaction as one text for the Cypher panel.
const script = (steps) => steps.map((step) => `// ${step.what} (${step.ms} ms)\n${step.cypher}\n;`).join("\n");

let shown = null;   // while the dialog is open: { dialog, changed(event) }

// The page tells the dialog that shows came or went (an agent added one, say).
export function graphChanged(event) {
  shown?.changed(event);
}

// Opens the dialog. `api(path, params)` resolves to the JSON of a GET. `from()` is the artist the
// page's route starts from. `onStatement({title, cypher, ms, verdict})` hands the page the statements
// of a write, `onRoute({from, to})` asks it for a route that ends at an artist a show brought, and
// `onChange()` says that the graph is not what it was.
export async function openOnAir({ api, from, onStatement, onRoute, onChange } = {}) {
  if (shown?.dialog.open) return;
  const title = h("h2", { id: "air-title" });
  title.innerHTML = MARK;
  title.append(TITLE);
  const close = h("button", { class: "schema-x", type: "button", "aria-label": "Close", text: "×" });
  const said = h("p", { class: "schema-numbers", text: "Asking KEXP what it has aired…" });
  const list = h("div", { class: "air-list" });
  const pane = h("div", { class: "air-pane" });
  const dialog = h("dialog", { class: "schema air", "aria-labelledby": "air-title" },
    h("div", { class: "schema-frame" }, h("header", {}, title, close), said, h("div", { class: "schema-body" }, list, pane)));
  let pressed = null;
  dialog.addEventListener("pointerdown", (event) => { pressed = event.target; });
  dialog.addEventListener("click", (event) => { if (event.target === dialog && pressed === dialog) dialog.close(); });
  dialog.addEventListener("keydown", (event) => event.stopPropagation());
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (shown?.dialog === dialog) shown = null;
  });
  close.addEventListener("click", () => dialog.close());
  document.body.append(dialog);
  dialog.showModal();

  let listing = null, chosen = null, busy = null, trouble = null;

  const intro = () => pane.replaceChildren(h("div", { class: "air-intro" },
    h("p", { text: "The store is a snapshot. KEXP goes on playing." }),
    h("p", { text: "Add a show and Segue asks the station for its plays, writes them into the graph in one transaction, and draws what came of it: what the station said, what is new, and where the new meets what was there. From then on routes run through the show." }),
    h("p", { class: "air-quiet", text: "Shows are written to the working copy of the store, never to data/wren.rl, and can be taken out again." })));

  function paintList() {
    if (!listing) return;
    const shows = listing.shows, fresh = shows.filter((one) => one.state === "new"), added = shows.filter((one) => one.state === "added");
    // The station may not answer (no network): what was added earlier is in the graph all the same.
    if (listing.offline) {
      said.replaceChildren(h("b", { text: listing.station }), " does not answer just now, so nothing can be added. ",
        h("b", { text: number(added.length) }), added.length === 1 ? " show added earlier is in the graph." : " shows added earlier are in the graph.");
    } else {
      said.replaceChildren(h("b", { text: listing.station }), " has aired ", h("b", { text: number(shows.filter((one) => one.state !== "there").length) }),
        ` shows since the store's latest (${listing.since.title}, ${when(listing.since.airedAt)}). `,
        added.length ? h("b", { text: number(added.length) }) : "None", added.length === 1 ? " is in the graph." : " are in the graph.");
    }
    const next = fresh[0];
    const add = h("button", { class: "air-main", type: "button", disabled: !next || busy != null || !listing.writable,
      onclick: () => next && addShow(next) },
      next ? "Add the next show" : listing.offline ? "KEXP does not answer" : "Nothing new to add",
      next && h("span", { text: `${cut(next.title, 34)}, ${when(next.airedAt)}` }));
    const out = added.length > 0 && h("button", { class: "air-out", type: "button", disabled: busy != null, onclick: takeOut,
      text: `Take the ${added.length === 1 ? "added show" : `${added.length} added shows`} out again` });
    const rows = [];
    let last = null;
    for (const one of shows) {
      const d = day(one.airedAt);
      if (d !== last) rows.push(h("h4", { text: d }));
      last = d;
      const adding = busy === one.number;
      const chip = adding ? h("i", { class: "air-chip air-busy", text: "asking KEXP…" })
        : one.state === "added" ? h("i", { class: "air-chip air-in", text: "in the graph" })
          : one.state === "new" ? h("i", { class: "air-chip air-add", text: "add" })
            : h("i", { class: "air-chip", text: STATES[one.state] });
      const can = one.state === "added" || (one.state === "new" && busy == null && listing.writable);
      rows.push(h("button", { class: "air-row", type: "button", disabled: !can, "aria-pressed": String(chosen === one.id),
        title: [one.tagline, one.tags.join(", ")].filter(Boolean).join(" · ") || null,
        onclick: () => (one.state === "added" ? choose(one.id) : addShow(one)) },
        h("span", { class: "air-time", text: clock(one.airedAt) }),
        h("span", { class: "air-what" }, h("b", { text: one.programme }), h("span", { text: one.hosts.join(" & ") || " " })), chip));
    }
    list.replaceChildren(...[
      h("p", { class: "air-asked" }, listing.offline ? "Asked, without an answer: " : "From the station: ", h("code", { text: "GET " + listing.asked.replace("https://", "") })),
      add, out,
      !listing.writable && h("p", { class: "air-trouble", text: listing.readOnly ? "This Segue is open to everyone and writes nothing, so shows are not added here. In a copy of your own, one click writes the show into the graph."
        : "This Segue has its store open read-only, so nothing can be added." }),
      trouble && h("p", { class: "air-trouble", text: trouble }),
      h("div", { class: "air-rows" }, rows)].filter(Boolean));
  }

  async function load(fresh) {
    try {
      const answer = await api("/api/new", fresh ? { fresh: 1 } : {});
      if (!answer.ok) throw new Error(answer.reason);
      listing = answer;
    } catch (error) {
      if (!dialog.open) return;
      // Nothing to list. What the pane says stays (the account of a taking out, say) unless it says nothing yet.
      listing = null;
      said.textContent = `KEXP's list could not be read: ${error.message}.`;
      list.replaceChildren(h("p", { class: "air-trouble", text: "Without the station's list there is nothing to add. Try again in a moment." }));
      if (!pane.firstChild) intro();
      return;
    }
    if (dialog.open) paintList();
  }

  async function addShow(one) {
    if (busy != null) return;
    busy = one.number;
    trouble = null;
    paintList();
    const answer = await post("/api/add", { number: one.number, from: from?.() || null });
    busy = null;
    if (!dialog.open) return;
    if (!answer.ok) {
      trouble = answer.reason || "The show could not be added.";
      await load(true);
      return;
    }
    chosen = answer.show;
    one.state = "added";
    paintList();
    draw(answer, answer, true);
    onStatement?.({ title: `Adding ${answer.title}`, cypher: script(answer.steps), ms: answer.ms,
      verdict: `One show into the graph, in one transaction: ${wrote(answer.written)}. The loader's own statements write the show, the artists nobody had played and the plays; three more bring the line, the segues and the route index up to date for this show alone.` });
    onChange?.({ added: answer.show });
    load(false);
  }

  async function choose(id) {
    chosen = id;
    paintList();
    try {
      const answer = await api("/api/added", { show: id, from: from?.() });
      if (dialog.open && chosen === id) draw(answer, null, false);
    } catch (error) {
      pane.replaceChildren(h("p", { class: "schema-said", text: "The app did not answer." }));
    }
  }

  async function takeOut() {
    if (busy != null) return;
    busy = -1;
    paintList();
    const answer = await post("/api/remove-added");
    busy = null;
    if (!dialog.open) return;
    chosen = null;
    if (!answer.ok) trouble = answer.reason || "The shows could not be taken out.";
    else {
      const n = answer.removed.length;
      pane.replaceChildren(h("div", { class: "air-intro" },
        h("p", {}, h("b", { text: `${plural(n, "show")} taken out again` }), ` in ${answer.ms} ms: ${wrote(answer.written, "deleted")} deleted, and the segues they shared with other shows count one show less.`),
        h("p", { class: "air-quiet", text: "The graph is the one the store came with, plus your likes. The same shows can be added again." }),
        statements(answer.steps, `${answer.steps.length} statements, one transaction · ${answer.ms} ms`)));
      onStatement?.({ title: "Taking the added shows out", cypher: script(answer.steps), ms: answer.ms,
        verdict: `Everything that came with the added shows is found by two marks they left (fetchedAt on the show, addedWith on what it brought): ${wrote(answer.written, "deleted")} deleted.` });
      onChange?.({ removed: answer.removed.map((show) => show.id) });
    }
    await load(true);
  }

  function statements(steps, summary) {
    return h("details", { class: "air-steps" }, h("summary", { text: summary }),
      steps.map((step) => h("div", {}, h("p", {}, h("b", { text: step.what }), ` · ${step.ms} ms · `,
        Object.entries(step.written).map(([name, n]) => `${number(n)} ${name.replace(/_/g, " ")}`).join(", ") || "nothing written"),
      h("pre", { text: step.cypher }))));
  }

  // ---------- one show: the station's rows, the new subgraph, and what it is joined to

  function draw({ picture, scrape, ways = [] }, meta, fresh) {
    const { show, plays, segues, numbers: n } = picture;
    const take = (way) => () => { dialog.close(); onRoute({ from: way.from.key, to: way.to.key, playable: way.playable }); };
    const wayTo = new Map(onRoute ? ways.map((way) => [way.to.key, way]) : []);
    const chips = [
      [`${plural(n.plays, "play")}${scrape ? ` from ${plural(scrape.rows.length, "row")}` : ""}`, ""],
      [`${plural(n.newArtists, "artist")} and ${plural(n.newTracks, "track")} are new`, "air-k-new"],
      [`${plural(n.knownArtists, "artist")} ${n.knownArtists === 1 ? "was" : "were"} in the graph, in up to ${plural(n.mostShows, "other show")}`, "air-k-join"],
      [`${plural(n.newSegues, "new segue")}${n.sharedSegues ? `, ${n.sharedSegues} that other shows played too` : ""}`, "air-k-join"],
      [`${plural(n.indexed, "excerpt")} in the route index`, ""],
    ];
    const head = h("div", { class: "air-head" },
      h("h3", { text: show.title }),
      h("p", { class: "air-sub", text: [when(show.airedAt), show.description, show.playableUntil && `plays until ${day(show.playableUntil)}`].filter(Boolean).join(" · ") }),
      h("p", { class: "air-chips" }, chips.map(([text, kind]) => h("span", { class: kind, text }))),
      meta && h("p", { class: "air-sub" }, `Fetched from KEXP in ${seconds(meta.fetchMs)} (${scrape.asked.length} requests). Written in `,
        h("b", { text: `${meta.ms} ms` }), `, one transaction: ${wrote(meta.written)}.`),
      wayTo.size > 0 && h("p", { class: "air-reach" }, "Routes into this show: ",
        [...wayTo.values()].map((way) => h("button", { type: "button", onclick: take(way),
          title: `${plural(way.tracks, "track")}, ${plural(way.changes, "change")}${way.playable ? "" : ", not all of it with sound"}: the last stretch is this show`,
          text: `${way.from.name} → ${way.to.name}` }))));
    pane.replaceChildren(...[head, diagram(show, plays, segues, scrape, fresh, wayTo, take),
      h("p", { class: "air-legend" },
        h("span", { class: "air-k-play", text: "a play" }), h("span", { class: "air-k-track", text: "its track" }),
        h("span", { class: "air-k-artist", text: "the track's artist" }),
        h("span", { class: "air-k-new", text: "new with this show" }), h("span", { class: "air-k-old", text: "was in the graph" })),
      h("p", { class: "air-legend" },
        h("span", { class: "air-k-join", text: "joins the new to what was there" }),
        h("span", { class: "air-k-was", text: "was joined before: nothing written" }),
        h("span", { class: "air-k-shared", text: "a segue other shows had played, now on ×N shows" })),
      h("p", { class: "air-note", text: "A play with no green square is of a track the graph already had: its square is the hollow one on the right, and the dotted line from there to the artist was in the graph too. Each play is also joined to its artist, and the show to every track it played: counted above, not drawn." }),
      meta && statements(meta.steps, `${meta.steps.length} statements, one transaction · ${meta.ms} ms`)].filter(Boolean));
    pane.scrollTop = 0;
  }

  // The rows of the drawing: the station's rows in air order where this Segue fetched them (an air
  // break has a row and no play), otherwise the plays alone.
  function lines(plays, scrape) {
    if (!scrape) return plays.map((play) => ({ play, text: `${play.credit} – ${play.title}` }));
    const left = [...plays];
    return scrape.rows.map((row) => {
      const text = row.type === "trackplay" ? `${row.artist || "?"} – ${row.title || "?"}` : "air break";
      // by air time, not by name: a track the graph already had keeps the spelling it came with
      const k = row.kept ? left.findIndex((play) => play.timecode === row.timecode) : -1;
      const play = k >= 0 ? left.splice(k, 1)[0] : null;
      return { play, text, at: row.at, why: play ? null : row.why || "not an artist" };
    });
  }

  const X = { time: 2, text: 44, play: 368, track: 424, artist: 480, divide: 520, oldTrack: 560, oldArtist: 616, segue: 884 };
  const ROW = 22, TOP = 96, WIDE = 940;

  function diagram(show, plays, segues, scrape, fresh, wayTo, take) {
    const rows = lines(plays, scrape), y = (k) => TOP + k * ROW;
    const rowOf = new Map(rows.map((row, k) => [row.play?.pos, k]).filter(([pos]) => pos != null));
    const a = s("g", { class: "air-a" }), b = s("g", { class: "air-b" }), c = s("g", { class: "air-c" }), d = s("g", { class: "air-d" });
    const delay = (e, k) => { e.style.setProperty("--k", k); return e; };
    const line = (x1, y1, x2, y2, kind) => s("path", { class: `air-edge ${kind}`, d: `M${x1} ${y1}L${x2} ${y2}` });
    const node = (x, yy, what, isNew, name) => (what === "Track"
      ? s("rect", { class: isNew ? "air-node air-new" : "air-node air-old", x: x - 4.5, y: yy - 4.5, width: 9, height: 9, rx: 2 }, s("title", { text: name }))
      : s("circle", { class: isNew ? "air-node air-new" : "air-node air-old", cx: x, cy: yy, r: what === "Show" ? 7.5 : what === "Play" ? 4 : 5.5 }, s("title", { text: name })));
    const label = (x, yy, text, kind, title) => s("text", { class: `air-text ${kind || ""}`, x, y: yy, dy: ".33em" }, title && s("title", { text: title }), text);

    // the heads
    const heads = s("g", { class: "air-heads" },
      label(X.time, 10, scrape ? "FROM THE STATION" : "THE PLAYS, IN AIR ORDER", "air-cap"),
      label(X.play - 6, 10, "NEW WITH THIS SHOW", "air-cap air-k-new"), label(X.divide + 14, 10, "WAS IN THE GRAPH", "air-cap"),
      label(X.segue - 30, 10, "SEGUED_INTO", "air-cap"),
      s("path", { class: "air-divide", d: `M${X.divide} 20V${y(rows.length) - 6}` }));
    for (const [x, text] of [[X.play, "Play"], [X.track, "Track"], [X.artist, "Artist"], [X.oldTrack, "Track"], [X.oldArtist, "Artist"]]) {
      heads.append(s("text", { class: "air-text air-kind", x, y: TOP - 20, "text-anchor": "middle" }, text));
    }
    for (const [x, text] of [[(X.play + X.track) / 2, "OF"], [(X.track + X.artist) / 2, "BY"]]) {
      heads.append(s("text", { class: "air-text air-type", x, y: TOP - 9, "text-anchor": "middle" }, text));
    }

    // the show itself, its series and its hosts
    const ys = 30;
    b.append(node(X.play, ys, "Show", true, `Show: ${show.title}`), label(X.play - 14, ys, cut(show.title, 44), "air-strong air-end"));
    const about = [show.series && { type: "EPISODE_OF", name: show.series, isNew: show.newSeries }, ...show.hosts.map((host) => ({ type: "HOSTED_BY", name: host.name, isNew: host.new }))].filter(Boolean);
    about.forEach((one, k) => {
      const yy = ys + k * 17, x = one.isNew ? X.artist : X.oldArtist, group = one.isNew ? b : c;
      group.append(s("path", { class: `air-edge ${one.isNew ? "air-new" : "air-join"}`, d: `M${X.play + 9} ${ys}${k ? `C${X.play + 60} ${ys} ${X.play + 40} ${yy} ${X.play + 90} ${yy}` : ""}L${x - 7} ${yy}` }),
        s("text", { class: "air-text air-type", x: X.play + 96, y: yy - 4 }, one.type),
        node(x, yy, "Artist", one.isNew, one.name), label(x + 11, yy, cut(one.name, 36), one.isNew ? "air-k-new" : ""));
    });
    const firstPlay = rows.findIndex((row) => row.play);
    if (firstPlay >= 0) {
      b.append(line(X.play, ys + 8, X.play, y(firstPlay) - 5, "air-new"),
        s("text", { class: "air-text air-type", x: X.play - 7, y: ys + 24, "text-anchor": "end" }, "HAS, to every play"));
    }

    let before = null;
    rows.forEach((row, k) => {
      const yy = y(k), p = row.play;
      a.append(delay(s("g", {}, row.at && label(X.time, yy, clock(row.at), "air-num"),
        label(X.text, yy, cut(row.text, p ? 46 : Math.max(16, Math.floor((304 - 5.4 * row.why.length) / 6.2))), p ? "" : "air-dropped", row.text),
        !p && label(X.play - 8, yy, row.why, "air-why")), k));
      if (!p) return;
      const here = delay(s("g", {}), k), far = delay(s("g", {}), k);
      // the line: this play follows the one before
      if (before != null) here.append(line(X.play, y(before) + 4.5, X.play, yy - 4.5, "air-new air-next"));
      before = k;
      here.append(node(X.play, yy, "Play", true, `Play ${p.pos + 1}`));
      const tx = p.newTrack ? X.track : X.oldTrack, ax = p.newArtist ? X.artist : X.oldArtist;
      const track = node(tx, yy, "Track", p.newTrack, `Track: ${p.title}${p.newTrack ? "" : `, in ${plural(p.trackShows, "other show")}`}`);
      const artist = node(ax, yy, "Artist", p.newArtist, `Artist: ${p.name}${p.newArtist ? "" : `, in ${plural(p.artistShows, "other show")}`}`);
      (p.newTrack ? here : far).append(line(X.play + 4.5, yy, tx - 5, yy, p.newTrack ? "air-new" : "air-join"), track);
      (p.newArtist ? here : far).append(line(tx + 5, yy, ax - 6, yy, p.newArtist ? "air-new" : p.newTrack ? "air-join" : "air-old"), artist);
      if (p.newArtist) {
        const way = wayTo.get(p.artist);
        const name = s("text", { class: "air-text air-k-new air-go", x: ax + 11, y: yy, dy: ".33em", tabindex: way ? 0 : null, role: way ? "button" : null },
          way && s("title", { text: `A route from ${way.from.name} to ${p.name}` }), cut(p.name, 40));
        if (way) {
          const route = take(way);
          name.addEventListener("click", route);
          name.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); route(); } });
        }
        here.append(name);
      } else {
        far.append(s("text", { class: "air-text", x: ax + 11, y: yy, dy: ".33em" }, cut(p.name, 26),
          s("tspan", { class: "air-shows", dx: 6 }, p.artistShows ? plural(p.artistShows, "show") : "")));
      }
      b.append(here);
      c.append(far);
    });

    // the segues between neighbours: new edges, and edges other shows had put there
    const isNew = new Map(plays.map((p) => [p.pos, p.newArtist]));
    for (const segue of segues) {
      const from = rowOf.get(segue.pos), to = rowOf.get(segue.pos + 1);
      if (from == null || to == null) continue;
      const y1 = y(from) + 3, y2 = y(to) - 3, both = isNew.get(segue.pos) && isNew.get(segue.pos + 1);
      const kind = !segue.new ? "air-shared" : both ? "air-new" : "air-join";
      d.append(delay(s("g", {},
        s("path", { class: `air-edge ${kind}`, d: `M${X.segue} ${y1}C${X.segue + 22} ${y1} ${X.segue + 22} ${y2} ${X.segue} ${y2}` },
          s("title", { text: segue.new ? "A segue no show in the graph had played" : `Played on ${segue.count} shows now` })),
        !segue.new && s("text", { class: "air-text air-k-join", x: X.segue + 22, y: (y1 + y2) / 2, dy: ".33em" }, `×${segue.count}`)), from));
    }

    const height = y(rows.length) + 4;
    return h("div", { class: "air-sheet" }, s("svg", { class: fresh ? "air-diagram air-fresh" : "air-diagram", viewBox: `0 0 ${WIDE} ${height}`,
      width: WIDE, height, role: "group", "aria-label": "The show as it came into the graph" }, heads, a, c, b, d));
  }

  shown = {
    dialog,
    async changed(event) {
      if (busy != null) return;       // this dialog's own write: its answer is on the way
      await load(true);
      if (!dialog.open) return;
      if (event.added && event.added !== chosen) choose(event.added);
      if (event.removed && chosen && !listing?.shows.some((one) => one.id === chosen && one.state === "added")) {
        chosen = null;
        intro();
        paintList();
      }
    },
  };
  intro();
  await load(false);
}
