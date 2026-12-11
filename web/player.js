// Plays a route: each excerpt from its station's own file, one after the other.
//
// Two plain audio elements take turns. The one that is not playing is pointed at the next excerpt a
// few seconds ahead, so a change of show is a switch and not a wait. Positions
// are seconds along the route; the player turns them into a show and a second in its file.
//
// An excerpt starts and ends in the middle of a show, so nothing here cuts in or out at full
// level: a start fades in, a change of show cross-fades the end of one excerpt into the start of
// the next, and the end of the route fades out. The fades are ramps of the elements' own volume.
// Mixing them in Web Audio is not open to us: two of the stations send no CORS header, and such
// sound comes out of Web Audio silent.

const PATIENCE = 10;   // seconds a station gets to start playing before it is asked again
const FADE_IN = 0.8;   // seconds from silence to full level after a start or a jump
const CROSS = 2.5;     // seconds two shows are heard together at a change
const FADE_OUT = 1.5;  // seconds the end of the route takes to go quiet
const RESUME = 0.25;   // seconds back to full level after a pause that caught a fade
const AHEAD = 12;      // seconds before a change at which the other deck is pointed at the next show

export function createPlayer(decks, { resolve, onChange }) {
  // `step` says what a start is waiting for: the "address" of the file, then its "sound".
  // `again` is set on the second try, after a station that did not answer.
  const state = { status: "idle", step: "", again: false, k: 0, i: 0, position: 0, total: 0, message: "" };
  const lookups = new Map();     // show id -> promise of {url, lead}, as the app resolved it
  let segments = [];             // one per excerpt: {k, show, start, length, offset, tracks}
  let active = 0;                // which deck plays
  let prepared = -1;             // the excerpt the other deck is being pointed at
  let ready = -1;                // the excerpt it has been pointed at: its file is set and sought
  let turn = 0;                  // counts starts, so a late answer to an old one is dropped
  let switching = false;
  const ramps = new Map();       // deck -> the timer of a fade under way

  const emit = () => onChange({ ...state });

  // Ends a deck's fade where it is. Whatever plays a deck next sets its level first.
  function settle(deck) {
    clearInterval(ramps.get(deck));
    ramps.delete(deck);
  }
  // Moves a deck's level to `to` within `seconds`, by the clock and not by frames: a page in the
  // background gets no frames. Up follows a sine and down a cosine, so the two halves of a
  // cross-fade add up to the same loudness all the way through.
  function ramp(deck, to, seconds, done) {
    settle(deck);
    const from = deck.volume, began = performance.now();
    const step = () => {
      const t = Math.min(1, (performance.now() - began) / (Math.max(seconds, 0.05) * 1000));
      const level = to > from ? from + (to - from) * Math.sin((t * Math.PI) / 2) : to + (from - to) * Math.cos((t * Math.PI) / 2);
      deck.volume = Math.min(1, Math.max(0, level));
      if (t < 1) return;
      settle(deck);
      if (done) done();
    };
    ramps.set(deck, setInterval(step, 30));
  }
  const silence = () => decks.forEach((deck) => { settle(deck); deck.pause(); });
  // A deck that was asked to play did not: a pause got there first and nothing is owed, or the
  // station failed and the excerpt is asked for again.
  function missed(mine, position) {
    if (mine !== turn) return;
    switching = false;
    if (state.status === "playing") start(position, true);
  }

  // Starts a deck, and gives up if the station sends nothing for too long.
  function begin(deck) {
    let timer;
    const late = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("the station did not answer in time")), PATIENCE * 1000);
    });
    return Promise.race([deck.play(), late]).finally(() => clearTimeout(timer));
  }

  function load(route) {
    turn += 1;
    silence();
    for (const deck of decks) {
      deck.removeAttribute("src");
      deck.load();
      delete deck.dataset.show;
    }
    segments = [];
    prepared = -1;
    ready = -1;
    switching = false;
    let offset = 0;
    if (route && route.playable) {
      segments = route.excerpts.map((e, k) => {
        const segment = { k, show: e.show.id, start: e.startsAt, length: e.endsAt - e.startsAt, offset,
          tracks: e.tracks.map((t) => Math.max(0, t.timecode - e.startsAt)) };
        offset += segment.length;
        return segment;
      });
    }
    Object.assign(state, { status: "idle", step: "", again: false, k: 0, i: 0, position: 0, total: offset, message: "" });
    emit();
    if (segments.length) open(segments[0]);
  }

  // Opens the first excerpt's file at its first second as soon as the route is there, so that a
  // press of play finds the sound waiting: the address is looked up, the station is asked for the
  // file and for the place in it, all before the press. A press that comes first takes over.
  function open(first) {
    const mine = turn, deck = decks[active];
    stream(first.show).then((found) => {
      if (mine !== turn || deck.dataset.show === first.show) return;
      deck.src = found.url;
      deck.dataset.show = first.show;
      deck.dataset.lead = found.lead;
      deck.currentTime = first.start + found.lead;
    }).catch(() => {});
  }

  function locate(position) {
    const p = Math.min(Math.max(position, 0), Math.max(state.total - 0.5, 0));
    const segment = segments.findLast((s) => s.offset <= p) || segments[0];
    return { segment, within: p - segment.offset };
  }
  const trackAt = (segment, within) => Math.max(0, segment.tracks.findLastIndex((t) => t <= within + 0.25));

  // Where a show's file is. Asked once and kept; a lookup under way is shared, a failed one is forgotten.
  function stream(show, fresh) {
    if (!fresh && lookups.has(show)) return lookups.get(show);
    const lookup = Promise.resolve(resolve(show, fresh)).then((found) => {
      if (!found.playable) throw new Error(found.reason || "this show cannot be played");
      return found;
    });
    lookups.set(show, lookup);
    lookup.catch(() => { if (lookups.get(show) === lookup) lookups.delete(show); });
    return lookup;
  }
  // A lookup can take a station 20 s, so once something plays, the rest of the route is looked up too.
  const lookAhead = () => { for (const s of segments) stream(s.show).catch(() => {}); };

  // Points a deck at a second of an excerpt. The station's file is asked for only if the deck holds another.
  async function cue(deck, segment, within, fresh = false) {
    const found = await stream(segment.show, fresh);
    if (deck.dataset.show !== segment.show || fresh) {
      deck.src = found.url;
      deck.dataset.show = segment.show;
      deck.dataset.lead = found.lead;
    }
    deck.currentTime = segment.start + found.lead + within;
  }

  async function start(position, fresh = false) {
    if (!segments.length) return;
    const mine = ++turn, { segment, within } = locate(position), deck = decks[active];
    silence();
    prepared = -1;
    ready = -1;
    switching = false;
    Object.assign(state, { status: "loading", step: "address", again: fresh, k: segment.k, i: trackAt(segment, within),
      position: segment.offset + within, message: "" });
    emit();
    try {
      await cue(deck, segment, within, fresh);
      if (mine !== turn) return;
      state.step = "sound";
      emit();
      deck.volume = 0;                 // it comes in from silence, wherever in the show it lands
      await begin(deck);
      if (mine !== turn) return;
      ramp(deck, 1, FADE_IN);
      state.status = "playing";
      lookAhead();
    } catch (error) {
      if (mine !== turn || error.name === "AbortError") return;
      if (error.name === "NotAllowedError") {            // nobody has clicked on the page yet: it stays cued
        silence();
        Object.assign(state, { status: "paused", message: "Press play: the browser wants a click before it plays sound" });
        return emit();
      }
      if (!fresh) return start(position, true);          // a link that has aged, or a stall: ask once more
      silence();
      Object.assign(state, { status: "error", message: error.message || "the station's file did not play" });
    }
    emit();
  }

  // The end of an excerpt, reached without a cross-fade: the route is over, or the next show was
  // not ready in time and starts now, fading in.
  async function advance() {
    if (switching) return;
    switching = true;
    const next = segments[state.k + 1], from = decks[active];
    if (!next) {
      settle(from);
      from.pause();
      Object.assign(state, { status: "ended", position: state.total });
      switching = false;
      return emit();
    }
    if (ready !== next.k) return start(next.offset);
    const mine = turn, to = decks[1 - active];
    active = 1 - active;
    prepared = -1;
    ready = -1;
    settle(from);
    from.pause();
    Object.assign(state, { k: next.k, i: 0, position: next.offset });
    emit();
    try {
      to.volume = 0;
      await begin(to);
      if (mine !== turn) return;
      ramp(to, 1, FADE_IN);
    } catch (error) {
      return missed(mine, next.offset);
    }
    switching = false;
  }

  // A change of show, begun `left` seconds before the excerpt ends: the next show starts under the
  // one that plays and comes up while that one goes down, and both arrive when the excerpt is over.
  async function change(next, left) {
    switching = true;
    const mine = turn, from = decks[active], to = decks[1 - active], began = performance.now();
    // Should the next show be slow to start, this one still stops where its excerpt ends.
    let over = false;
    const stop = setTimeout(() => { over = true; settle(from); from.pause(); }, left * 1000);
    try {
      to.volume = 0;
      await begin(to);
    } catch (error) {
      clearTimeout(stop);
      return missed(mine, next.offset);
    }
    clearTimeout(stop);
    if (mine !== turn) return;            // a jump came in between, and has silenced both
    active = 1 - active;
    prepared = -1;
    ready = -1;
    Object.assign(state, { k: next.k, i: 0, position: next.offset });
    const rest = over ? 0 : left - (performance.now() - began) / 1000;
    if (rest > 0.3) {
      ramp(from, 0, rest, () => from.pause());
      ramp(to, 1, rest);
    } else {
      settle(from);
      from.pause();
      ramp(to, 1, FADE_IN);
    }
    switching = false;
    emit();
  }

  function tick(event) {
    const deck = decks[active];
    if (event.target !== deck || state.status !== "playing" || switching) return;
    const segment = segments[state.k], within = deck.currentTime - Number(deck.dataset.lead || 0) - segment.start;
    const next = segments[segment.k + 1], left = segment.length - within, other = decks[1 - active];
    if (within >= segment.length) return advance();
    // A short excerpt gets a shorter cross-fade: never more than a quarter of it.
    if (next && ready === next.k && left <= Math.min(CROSS, segment.length / 4)) return change(next, left);
    if (!next && left <= FADE_OUT && !ramps.has(deck)) ramp(deck, 0, left);
    state.position = segment.offset + Math.max(0, within);
    state.i = trackAt(segment, within);
    // The other deck is left alone while the show before still fades out on it.
    if (next && prepared !== next.k && left < AHEAD && !ramps.has(other)) {
      prepared = next.k;
      cue(other, next, 0).then(() => { if (prepared === next.k) ready = next.k; })
        .catch(() => { if (prepared === next.k) prepared = -1; });
    }
    emit();
  }

  function failed(event) {
    if (event.target !== decks[active] || !["playing", "loading"].includes(state.status)) return;
    const again = !event.target.dataset.retried;
    event.target.dataset.retried = "1";
    if (again) start(state.position, true);
    else { Object.assign(state, { status: "error", message: "the station's file stopped playing" }); emit(); }
  }

  for (const deck of decks) {
    deck.addEventListener("timeupdate", tick);
    deck.addEventListener("ended", (event) => { if (event.target === decks[active] && state.status === "playing") advance(); });
    deck.addEventListener("error", failed);
    deck.addEventListener("playing", (event) => { delete event.target.dataset.retried; });
  }

  function toggle() {
    if (!segments.length) return;
    const deck = decks[active];
    if (state.status === "playing") {
      silence();                        // also the show that was still fading out under this one
      Object.assign(state, { status: "paused", message: "" });
      emit();
    } else if (state.status === "loading") {
      turn += 1;
      silence();
      state.status = "paused";
      emit();
    } else if (state.status === "paused" && deck.dataset.show === segments[state.k].show && deck.readyState >= 3) {
      // It has sound ready and goes on at once. Otherwise start() does the waiting, and says so.
      deck.play().then(() => {
        if (deck.volume < 1) ramp(deck, 1, RESUME);      // the pause caught it in a fade
        Object.assign(state, { status: "playing", message: "" });
        emit();
      }).catch(() => start(state.position));
    } else {
      start(state.status === "ended" ? 0 : state.position);
    }
  }

  const starts = () => segments.flatMap((s) => s.tracks.map((t, i) => ({ k: s.k, i, at: s.offset + t })));
  const jump = (k, i) => start(segments[k].offset + segments[k].tracks[i]);
  function next() {
    const ahead = starts().find((t) => t.at > state.position + 0.5);
    if (ahead) start(ahead.at);
  }
  function previous() {
    const all = starts(), here = all.findLast((t) => t.at <= state.position + 0.25) || all[0];
    const before = all.findLast((t) => t.at < here.at - 0.25);
    start(state.position - here.at > 3 || !before ? here.at : before.at);   // first back to the start of this track
  }

  return { load, toggle, start, jump, next, previous, decks, segments: () => segments, state: () => ({ ...state }) };
}
