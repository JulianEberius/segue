"""Adds one show to a graph that is already there, and takes added shows out again.

    uv run python -m segue.ingest STORE add 68474            # a KEXP show, by the station's number
    uv run python -m segue.ingest STORE add show.json        # a record in the curator's shape
    uv run python -m segue.ingest STORE added | remove

A rebuild (segue/load.py) writes every show at once and then derives the shortcuts over all of
them. Here one show arrives in a graph that holds the others: the same statements write the show,
the artists nobody had played yet and the plays, and then the shortcuts are brought up to date for
this show alone. A segue two DJs now share is the same edge with one more show on it, not a second
edge. All of it is one transaction, so a show is in the graph whole or not at all.

    Show.fetchedAt            when the show was added (a show that came with the store has none)
    addedWith: <show id>      on the artists, tracks, hosts, series and SEGUED_INTO edges that came
                              into the graph with it (and on a tag, country, mood, style or genre,
                              when a curator's record brings one that is new)

Those two marks are what the page draws from (what is new, what was there, and what joins the two)
and what `remove` goes by. `segue.same` checks both directions: a store with a show added is the
store a rebuild with that show makes, and after `remove` it is the store it was.
"""

import json
import sys
import time
from datetime import datetime, timezone

from .embed import DIMENSIONS, show_text, station_text
from .load import LOAD_ARTISTS, LOAD_PLAYS, LOAD_SHOWS, play_rows, show_record, show_row
from .names import artist_key
from .route import artist as artist_named
from .route import search

FEWEST_PLAYS = 3

LINE = """MATCH (s:Show {id: $id})-[:HAS]->(p:Play), (s)-[:HAS]->(q:Play)
WHERE q.pos = p.pos + 1
CREATE (p)-[:NEXT]->(q)"""

# A pair of artists this show played back to back: a new edge, or one more show on the edge that
# other DJs' shows put there.
SEGUES = """MATCH (s:Show {id: $id})-[p1:PLAYED]->(:Track)-[:BY]->(a:Artist),
      (s)-[p2:PLAYED]->(:Track)-[:BY]->(b:Artist)
WHERE p2.pos = p1.pos + 1 AND a <> b
WITH DISTINCT a, b
MERGE (a)-[r:SEGUED_INTO]->(b)
  ON CREATE SET r.count = 1, r.shows = [$id], r.addedWith = $id
  ON MATCH SET r.count = r.count + 1, r.shows = r.shows + $id"""

# The route index: one edge per excerpt of 3 to 8 plays of this show, from its first artist to its last.
BEFORE = """MATCH (s:Show {{id: $id}})-[:HAS]->(p:Play)-[:NEXT]->{{2,7}}(q:Play), (p)-[:BY]->(x:Artist), (q)-[:BY]->(y:Artist)
WHERE x <> y
CREATE (x)-[:{kind} {{show: p.show, from: p.pos, to: q.pos, len: q.pos - p.pos + 1}}]->(y)"""

VECTOR = f"MATCH (s:Show {{id: $id}}) SET s.embedding = vector($v, {DIMENSIONS}, FLOAT32)"

THERE = """MATCH (s:Show)
WHERE s.id = $id OR (s.station = $station AND s.locator = $locator)
RETURN s.id AS id, s.title AS title"""

ADDED = """MATCH (s:Show) WHERE s.fetchedAt IS NOT NULL
OPTIONAL MATCH (s)-[:EPISODE_OF]->(se:Series)
OPTIONAL MATCH (s)-[:HOSTED_BY]->(h:Host)
WITH s, se, collect(h.name) AS hosts
RETURN s.id AS id, s.locator AS locator, s.station AS station, s.title AS title, se.name AS programme, hosts,
       toString(s.airedAt) AS airedAt, toString(s.fetchedAt) AS fetchedAt
ORDER BY s.fetchedAt, s.airedAt"""

# Taking the added shows out, in the order that leaves nothing hanging: the shortcuts first (they
# are found through the shows), then the plays, then what came with the shows, then the shows.
REMOVE = [
    ("Their shows leave the segues they share with others",
     """MATCH (s:Show)-[:HAS]->(:Play)-[:BY]->(a:Artist) WHERE s.id IN $ids
WITH DISTINCT a
MATCH (a)-[r:SEGUED_INTO]->(:Artist)
WHERE any(id IN r.shows WHERE id IN $ids)
WITH r, [id IN r.shows WHERE NOT id IN $ids] AS left
SET r.shows = left, r.count = size(left)"""),
    ("The segues only they played go",
     """MATCH (s:Show)-[:HAS]->(:Play)-[:BY]->(a:Artist) WHERE s.id IN $ids
WITH DISTINCT a
MATCH (a)-[r:SEGUED_INTO]->(:Artist) WHERE r.count = 0
DELETE r"""),
    ("Their excerpts leave the route index",
     """MATCH (s:Show)-[:HAS]->(p:Play)-[:BY]->(x:Artist) WHERE s.id IN $ids
MATCH (x)-[r:PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO]->(:Artist)
WHERE r.show = s.id AND r.from = p.pos
DELETE r"""),
    ("Their plays",
     "MATCH (s:Show)-[:HAS]->(p:Play) WHERE s.id IN $ids DETACH DELETE p"),
    ("The tracks that came with them (and a like on one of those)",
     "MATCH (t:Track) WHERE t.addedWith IN $ids DETACH DELETE t"),
    ("A credit they added to a track that was there",
     "MATCH (:Track)-[by:BY]->(:Artist) WHERE by.addedWith IN $ids DELETE by"),
    ("The artists that came with them",
     "MATCH (a:Artist) WHERE a.addedWith IN $ids DETACH DELETE a"),
    ("The shows",
     "MATCH (s:Show) WHERE s.id IN $ids DETACH DELETE s"),
    ("The hosts, series and whatever else came with them",
     "MATCH (n:Host|Series|Tag|Country|Mood|Style|Genre) WHERE n.addedWith IN $ids DETACH DELETE n"),
]

ABOUT = """MATCH (s:Show {id: $id})
OPTIONAL MATCH (s)-[:HOSTED_BY]->(h:Host)
WITH s, collect(h) AS hosts
OPTIONAL MATCH (s)-[:EPISODE_OF]->(se:Series)
RETURN s.id AS id, s.title AS title, s.station AS station, s.locator AS locator, s.description AS description,
       toString(s.airedAt) AS airedAt, toString(s.fetchedAt) AS fetchedAt, toString(s.playableUntil) AS playableUntil,
       s.hasTrackTimes AS hasTrackTimes, s.embedding IS NOT NULL AS hasVector,
       [h IN hosts | {key: h.key, name: h.name, new: coalesce(h.addedWith = s.id, false)}] AS hosts,
       se.key AS seriesKey, se.name AS series, coalesce(se.addedWith = s.id, false) AS newSeries"""

# Every play of the show with its track and its artist: whether each came with this show, and how
# many other shows had it. Those other shows are what the new one is joined to.
PLAYS = """MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:OF]->(t:Track), (p)-[:BY]->(a:Artist)
OPTIONAL MATCH (a)<-[:BY]-(q:Play) WHERE q.show <> s.id
WITH s, p, t, a, count(DISTINCT q.show) AS artistShows
OPTIONAL MATCH (t)<-[:OF]-(o:Play) WHERE o.show <> s.id
WITH s, p, t, a, artistShows, count(DISTINCT o.show) AS trackShows
RETURN p.pos AS pos, p.timecode AS timecode, t.key AS track, t.title AS title, t.credit AS credit,
       coalesce(t.addedWith = s.id, false) AS newTrack, trackShows,
       a.key AS artist, a.name AS name, coalesce(a.addedWith = s.id, false) AS newArtist, artistShows
ORDER BY pos"""

SEGUED = """MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:NEXT]->(q:Play), (p)-[:BY]->(a:Artist), (q)-[:BY]->(b:Artist)
WHERE a <> b
MATCH (a)-[r:SEGUED_INTO]->(b)
RETURN p.pos AS pos, r.count AS count, coalesce(r.addedWith = s.id, false) AS new
ORDER BY pos"""

INDEXED = """MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:BY]->(x:Artist)
MATCH (x)-[r:PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO]->(:Artist)
WHERE r.show = s.id AND r.from = p.pos
RETURN type(r) AS kind, count(r) AS n"""


def rows(db, cypher: str, params: dict | None = None) -> list[dict]:
    return [dict(row) for row in db.execute(cypher, params or {})]


class Steps:
    """Runs statements and keeps what each one was, how long it took and what it wrote."""

    def __init__(self, db):
        self.db, self.steps = db, []

    def run(self, what: str, cypher: str, params: dict) -> None:
        started = time.perf_counter()
        cursor = self.db.execute(cypher, params)
        list(cursor)
        written = {name: n for name, n in cursor.consume().counters.items() if n}
        self.steps.append({"what": what, "cypher": cypher.strip(), "ms": round((time.perf_counter() - started) * 1000, 1),
                           "written": written})

    def written(self) -> dict:
        total: dict = {}
        for step in self.steps:
            for name, n in step["written"].items():
                total[name] = total.get(name, 0) + n
        return total

    def ms(self) -> float:
        return round(sum(step["ms"] for step in self.steps), 1)


def in_one_transaction(db, work):
    """Runs `work()` so that everything it writes is committed together, or nothing is."""
    was = db.autocommit
    db.autocommit = False
    try:
        out = work()
        db.commit()
        return out
    except BaseException:
        db.rollback()
        raise
    finally:
        db.autocommit = was


def since(db, station: str = "kexp") -> dict | None:
    """The latest show of a station that came with the store: what the station aired after it is new."""
    found = rows(db, """MATCH (s:Show {station: $station}) WHERE s.fetchedAt IS NULL AND s.airedAt IS NOT NULL
        RETURN s.title AS title, toString(s.airedAt) AS airedAt ORDER BY s.airedAt DESC LIMIT 1""", {"station": station})
    return found[0] if found else None


def there(db, station: str, since_: str) -> dict:
    """{locator: {id, added}} for the station's shows in the graph from a moment on."""
    found = rows(db, """MATCH (s:Show {station: $station}) WHERE s.airedAt >= datetime($since)
        RETURN s.locator AS locator, s.id AS id, s.fetchedAt IS NOT NULL AS added""", {"station": station, "since": since_})
    return {row["locator"]: row for row in found}


def record_of(record: dict, facts: dict | None = None) -> tuple[dict, list[dict]]:
    """The show and its artists as the loader's statements take them. A record from a station names
    an artist's MusicBrainz id with the track; a curator's record comes with `facts` about artists."""
    if facts is None:
        facts = {}
        for track in record.get("tracks") or []:
            if track.get("mbid"):
                facts.setdefault(artist_key(track["artist"]), {"facts": {"mbid": track["mbid"]}})
    artists: dict = {}
    show = show_record(record, artists, facts)
    return show, list(artists.values())


def text_of(show: dict, record: dict) -> str:
    """What a show is embedded from. A curator's record has a summary, styles and moods. A show
    straight from the station has its title, what the station says about it, and whom it played."""
    return show_text(show) or station_text(dict(show, stationTags=record.get("stationTags")))


def add(db, record: dict, facts: dict | None = None, vector: list[float] | None = None,
        now: str | None = None, at: str | None = None) -> dict:
    """Writes one show into the graph. `now` is the moment "can still be played" is judged at for the
    route index, `at` the moment written down as when the show was added."""
    moment = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
    at = at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    show, artists = record_of(record, facts)
    id = show["id"]
    if len(show["plays"]) < FEWEST_PLAYS:
        return {"ok": False, "reason": f"the station lists {len(show['plays'])} tracks for this show, too few for a line"}
    found = rows(db, THERE, {"id": id, "station": show["station"], "locator": show["locator"]})
    if found:
        return {"ok": False, "reason": f"{found[0]['title']} is in the graph already", "show": str(found[0]["id"])}
    known = set(rows(db, "UNWIND $keys AS key MATCH (a:Artist {key: key}) RETURN collect(key) AS keys",
                     {"keys": [a["key"] for a in artists]})[0]["keys"])
    until = show["playableUntil"] and datetime.fromisoformat(show["playableUntil"])
    plays = show["hasTrackTimes"] and (until is None or until > moment)
    steps = Steps(db)

    def work():
        steps.run("The show, with its host and its series", LOAD_SHOWS,
                  {"rows": [dict(show_row(show), fetchedAt=at, addedWith=id)]})
        new = [dict(a, addedWith=id) for a in artists if a["key"] not in known]
        if new:
            steps.run("The artists nobody in the graph had played", LOAD_ARTISTS, {"rows": new})
        steps.run("The plays, their tracks, and whom each is by", LOAD_PLAYS,
                  {"rows": [dict(row, addedWith=id) for row in play_rows(show)]})
        steps.run("The show as a line: each play points at the next", LINE, {"id": id})
        steps.run("Segues: new ones, and one more show on those other DJs played", SEGUES, {"id": id})
        steps.run("The route index: every excerpt of 3 to 8 plays", BEFORE.format(
            kind="PLAYED_BEFORE" if plays else "PLAYED_BEFORE_NO_AUDIO"), {"id": id})
        if vector:
            steps.run("The show's vector, for search by meaning", VECTOR, {"id": id, "v": vector})

    in_one_transaction(db, work)
    return {"ok": True, "show": str(id), "title": show["title"], "steps": steps.steps, "ms": steps.ms(),
            "written": steps.written(), "picture": picture(db, id)}


def added(db) -> list[dict]:
    """The shows that were added, in the order they were."""
    return [dict(row, id=str(row["id"])) for row in rows(db, ADDED)]


def picture(db, id: int) -> dict | None:
    """One show as the page draws it: its plays in air order, each with its track and its artist, what
    came with the show and what was in the graph, and the segues between neighbours."""
    about = rows(db, ABOUT, {"id": int(id)})
    if not about:
        return None
    show = dict(about[0], id=str(about[0]["id"]))
    plays = rows(db, PLAYS, {"id": int(id)})
    segues = rows(db, SEGUED, {"id": int(id)})
    indexed = rows(db, INDEXED, {"id": int(id)})
    new_artists = {p["artist"] for p in plays if p["newArtist"]}
    old_artists = {p["artist"] for p in plays if not p["newArtist"]}
    new_tracks = {p["track"] for p in plays if p["newTrack"]}
    old_tracks = {p["track"] for p in plays if not p["newTrack"]}
    joined = max((p["artistShows"] for p in plays), default=0)
    numbers = {
        "plays": len(plays),
        "newArtists": len(new_artists), "knownArtists": len(old_artists),
        "newTracks": len(new_tracks), "knownTracks": len(old_tracks),
        "newSegues": sum(1 for s in segues if s["new"]), "sharedSegues": sum(1 for s in segues if not s["new"]),
        "indexed": sum(row["n"] for row in indexed), "indexedAs": indexed[0]["kind"] if indexed else None,
        "mostShows": joined,
    }
    return {"show": show, "plays": plays, "segues": segues, "numbers": numbers}


NEW_ARTISTS = """MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:BY]->(a:Artist)
WHERE a.addedWith = s.id
RETURN a.key AS key, a.name AS name, max(p.pos) AS pos ORDER BY pos"""


def ways_in(db, id: int, starts: list[str], most: int = 8) -> list[dict]:
    """Routes that end at an artist the show brought. Such an artist is in no other show, so every
    route to it ends with an excerpt of this one. An excerpt has three plays at least, so an artist
    the show opened with cannot be arrived at. `starts` are tried in turn: where the page is, then
    the well-known starts. A route that can be played all the way is taken before one that cannot."""
    now = datetime.now(timezone.utc).isoformat()
    out, starts = [], [found for found in (artist_named(db, key) for key in dict.fromkeys(starts) if key) if found]
    for artist in rows(db, NEW_ARTISTS, {"id": int(id)}):
        if artist["pos"] < 2 or len(out) == most:
            continue
        for playable in (True, False):
            found = next(((start, best) for start in starts if start["key"] != artist["key"]
                          for best in [search(db, start["key"], artist["key"], playable, now)[0]] if best), None)
            if found:
                start, best = found
                out.append({"from": start, "to": {"key": artist["key"], "name": artist["name"]}, "playable": playable,
                            "changes": best["changes"], "tracks": best["tracks"]})
                break
    return out


def remove(db) -> dict:
    """Takes every added show out again, and what came with it."""
    shows = added(db)
    if not shows:
        return {"ok": True, "removed": [], "steps": [], "ms": 0, "written": {}}
    ids = [int(show["id"]) for show in shows]
    steps = Steps(db)

    def work():
        for what, cypher in REMOVE:
            steps.run(what, cypher, {"ids": ids})

    in_one_transaction(db, work)
    return {"ok": True, "removed": shows, "steps": [step for step in steps.steps if step["written"]],
            "ms": steps.ms(), "written": steps.written()}


def main():
    import asyncio

    import relate

    from . import kexp

    if len(sys.argv) < 3 or sys.argv[2] not in ("add", "added", "remove"):
        sys.exit(__doc__)
    path, what = sys.argv[1], sys.argv[2]
    db = relate.connect(path, read_only=what == "added")
    if what == "added":
        out = added(db)
    elif what == "remove":
        out = remove(db)
    else:
        options = dict(arg.split("=", 1) for arg in sys.argv[4:])
        facts = None
        if sys.argv[3].endswith(".json"):
            record = json.load(open(sys.argv[3]))
            if "facts" in options:
                facts = json.load(open(options["facts"]))
        else:
            async def fetch():
                async with kexp.client() as http:
                    return (await kexp.show(http, sys.argv[3]))["record"]
            record = asyncio.run(fetch())
        out = add(db, record, facts=facts, now=options.get("now"))
        out.pop("picture", None)
    db.close()
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
