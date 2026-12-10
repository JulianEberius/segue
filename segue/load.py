"""Builds the Segue graph (a single Relate .rl file) from Wren curator records.

    uv run python -m segue.load [--raw data/raw] [--out data/wren.rl] [--now 2026-12-11T12:00:00+00:00]

Input: `profiles/show-*.json` (one ShowProfile per archived radio show) and `artists.json` (the
curator's MusicBrainz cache, keyed by `names.artist_key`). The store is rebuilt from scratch.

A show is in the graph in two shapes, both built here from the same tracklist:

    (:Show)-[:PLAYED {pos, timecode}]->(:Track)-[:BY]->(:Artist)     the show as a thing with its tracks
    (:Show)-[:HAS]->(:Play)-[:NEXT]->(:Play)                          the show as a line, in air order
    (:Play)-[:OF]->(:Track), (:Play)-[:BY]->(:Artist)                 what each play was, and where lines cross

Two shortcuts are derived from them: `SEGUED_INTO` (artist to artist, directly after one another, over
all shows) and `PLAYED_BEFORE` (artist to artist, 2 to 7 plays apart on one show), the index that
makes a route of any length one shortest-path search.
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta

import relate

from .embed import DIMENSIONS, show_vectors
from .names import NOT_AN_ARTIST, artist_key, normalized, primary_name, track_key

STATIONS = {
    "bandcamp": "Bandcamp Radio",
    "kexp": "KEXP",
    "fm4": "FM4",
    "radioeins": "radioeins",
}

SCHEMA = [
    "CREATE CONSTRAINT station_id IF NOT EXISTS FOR (n:Station) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT series_key IF NOT EXISTS FOR (n:Series) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT host_key IF NOT EXISTS FOR (n:Host) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT show_id IF NOT EXISTS FOR (n:Show) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT track_key IF NOT EXISTS FOR (n:Track) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT artist_key IF NOT EXISTS FOR (n:Artist) REQUIRE n.key IS UNIQUE",
    "CREATE CONSTRAINT tag_name IF NOT EXISTS FOR (n:Tag) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT country_code IF NOT EXISTS FOR (n:Country) REQUIRE n.code IS UNIQUE",
    "CREATE CONSTRAINT genre_name IF NOT EXISTS FOR (n:Genre) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT mood_name IF NOT EXISTS FOR (n:Mood) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT style_name IF NOT EXISTS FOR (n:Style) REQUIRE n.name IS UNIQUE",
]

SEARCH_INDEXES = [
    # Shows by what they are like: the curator's summary, the station's text, styles and moods.
    # `english` stems ("grooves" finds "groove") but not every form: "dreams" misses "dreamy".
    """CREATE FULLTEXT INDEX show_text IF NOT EXISTS FOR (s:Show)
       ON EACH [s.title, s.summary, s.description, s.styles, s.moods]
       OPTIONS {indexConfig: {`fulltext.analyzer`: 'english'}}""",
    # Names as people type them: accents folded ("sigur ros"), and fuzzy terms ("kokoroco~1") work.
    """CREATE FULLTEXT INDEX artist_name IF NOT EXISTS FOR (a:Artist) ON EACH [a.name]
       OPTIONS {indexConfig: {`fulltext.analyzer`: 'standard-folding'}}""",
    """CREATE FULLTEXT INDEX host_name IF NOT EXISTS FOR (h:Host) ON EACH [h.name]
       OPTIONS {indexConfig: {`fulltext.analyzer`: 'standard-folding'}}""",
    """CREATE FULLTEXT INDEX track_title IF NOT EXISTS FOR (t:Track) ON EACH [t.title, t.album]
       OPTIONS {indexConfig: {`fulltext.analyzer`: 'standard-folding'}}""",
    # "More like this": station and energy can filter inside the search, before its LIMIT.
    f"""CREATE VECTOR INDEX show_vec IF NOT EXISTS FOR (s:Show) ON s.embedding WITH [s.station, s.energy]
       OPTIONS {{indexConfig: {{`vector.dimensions`: {DIMENSIONS}, `vector.similarity_function`: 'cosine'}}}}""",
]

# How long a station keeps a show's audio, counted from the broadcast (KEXP 14 days,
# FM4 about 30; one day of margin each). Stations not listed showed no expiry.
ARCHIVE_DAYS = {"kexp": 13, "fm4": 29}

# radioeins lists the hours of a long show as rows ("Passion: 2.Stunde"); they are not plays.
_HOUR_MARKER = re.compile(r"^\s*(passion\s*:?\s*)?\d\s*\.?\s*stunde\s*$", re.IGNORECASE)

BATCH = 2000

# The statements that write shows, artists and plays. A rebuild runs them over everything; segue/ingest.py
# runs the same ones for one show that is added later. Such a show carries `fetchedAt`, and what came
# into the graph with it carries `addedWith` (the show's id), so that it can be told apart and taken
# out again. In a rebuild both are null, and a property set to null is not stored.
LOAD_SHOWS = """
UNWIND $rows AS row
MATCH (st:Station {id: row.station})
CREATE (s:Show {id: row.id, title: row.title, programme: row.programme,
                summary: row.summary, description: row.description, energy: row.energy,
                webURL: row.webURL, imageURL: row.imageURL, locator: row.locator,
                station: row.station, moods: row.moodText, styles: row.styleText,
                streamStart: row.streamStart, streamDuration: row.streamDuration,
                hasTrackTimes: row.hasTrackTimes})
SET s.airedAt = CASE WHEN row.airedAt IS NULL THEN NULL ELSE datetime(row.airedAt) END,
    s.playableUntil = CASE WHEN row.playableUntil IS NULL THEN NULL ELSE datetime(row.playableUntil) END,
    s.fetchedAt = CASE WHEN row.fetchedAt IS NULL THEN NULL ELSE datetime(row.fetchedAt) END
FOREACH (_ IN CASE WHEN row.series IS NULL THEN [] ELSE [1] END |
  MERGE (se:Series {key: row.station + '/' + row.series})
    ON CREATE SET se.name = row.series, se.addedWith = row.addedWith
  MERGE (se)-[:ON]->(st)
  MERGE (s)-[:EPISODE_OF]->(se))
FOREACH (h IN row.hosts |
  MERGE (ho:Host {key: row.station + '/' + toLower(h)})
    ON CREATE SET ho.name = h, ho.addedWith = row.addedWith
  MERGE (ho)-[:HOSTS_ON]->(st)
  MERGE (s)-[:HOSTED_BY]->(ho))
FOREACH (m IN row.moods |
  MERGE (mo:Mood {name: m}) ON CREATE SET mo.addedWith = row.addedWith
  MERGE (s)-[:FEELS]->(mo))
FOREACH (y IN row.styles |
  MERGE (sy:Style {name: y}) ON CREATE SET sy.addedWith = row.addedWith
  MERGE (s)-[:HAS_STYLE]->(sy))
FOREACH (g IN row.genres |
  MERGE (ge:Genre {name: g.name}) ON CREATE SET ge.addedWith = row.addedWith
  MERGE (s)-[r:IN_GENRE]->(ge) SET r.share = g.share)
"""

LOAD_ARTISTS = """
UNWIND $rows AS row
CREATE (a:Artist {key: row.key, name: row.name, mbid: row.mbid, addedWith: row.addedWith})
FOREACH (c IN CASE WHEN row.country IS NULL THEN [] ELSE [row.country] END |
  MERGE (co:Country {code: c}) ON CREATE SET co.addedWith = row.addedWith
  CREATE (a)-[:FROM]->(co))
FOREACH (i IN range(0, size(row.tags) - 1) |
  MERGE (t:Tag {name: row.tags[i]}) ON CREATE SET t.addedWith = row.addedWith
  CREATE (a)-[:TAGGED {rank: i}]->(t))
"""

LOAD_PLAYS = """
UNWIND $rows AS row
MATCH (s:Show {id: row.show}), (a:Artist {key: row.artist})
MERGE (t:Track {key: row.track})
  ON CREATE SET t.title = row.title, t.album = row.album, t.credit = row.credit,
                t.webURL = row.webURL, t.artworkURL = row.artworkURL, t.addedWith = row.addedWith
MERGE (t)-[by:BY]->(a)
  ON CREATE SET by.addedWith = row.addedWith
CREATE (s)-[:PLAYED {pos: row.pos, timecode: row.timecode}]->(t)
CREATE (s)-[:HAS]->(p:Play {show: row.show, pos: row.pos, timecode: row.timecode,
                            duration: row.duration})
CREATE (p)-[:OF]->(t)
CREATE (p)-[:BY]->(a)
"""


def show_row(show: dict) -> dict:
    """A show as LOAD_SHOWS takes it. Moods and styles are nodes for traversal, and also text on the
    show for full-text search."""
    return dict({k: v for k, v in show.items() if k != "plays"},
                moodText=", ".join(show["moods"]), styleText=", ".join(show["styles"]))


def play_rows(show: dict) -> list[dict]:
    return [dict(p, show=show["id"]) for p in show["plays"]]


def batches(rows, size=BATCH):
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


def read_records(raw: str):
    shows, artists = [], {}
    facts = json.load(open(os.path.join(raw, "artists.json")))
    # Artists of shows fetched after the curator's snapshot (segue/refresh.py); the curator's word stands.
    later = os.path.join(raw, "artists-segue.json")
    if os.path.exists(later):
        facts = {**json.load(open(later)), **facts}
    for path in sorted(glob.glob(os.path.join(raw, "profiles", "show-*.json"))):
        p = json.load(open(path))
        if p.get("gone"):
            continue
        shows.append(show_record(p, artists, facts))
    return shows, list(artists.values())


def show_record(p: dict, artists: dict, facts: dict) -> dict:
    """One show as the statements below take it, from a record in the curator's shape. Artists that
    `artists` does not hold yet are added to it, with what `facts` knows about them. Shared with
    segue/ingest.py, so that a show added later is the show a rebuild would have made."""
    tracks = p.get("tracks") or []
    # Stations list tracks in air order; radioeins gives no times, so keep the list order there.
    if any(t.get("timecode") for t in tracks):
        tracks = sorted(tracks, key=lambda t: t.get("timecode") or 0)
    plays = []
    for t in tracks:
        key = artist_key(t["artist"])
        if key in NOT_AN_ARTIST or _HOUR_MARKER.match(t["title"] or ""):
            continue
        if key not in artists:
            f = (facts.get(key) or {}).get("facts") or {}
            artists[key] = {
                "key": key,
                "name": f.get("name") or primary_name(t["artist"]),
                "mbid": f.get("mbid"),
                "country": f.get("country"),
                "tags": [normalized(x) for x in (f.get("tags") or [])],
            }
        cover = t.get("cover") or {}
        plays.append({
            "pos": len(plays),
            "timecode": t.get("timecode") or 0,
            "duration": t.get("duration"),
            "track": track_key(t["artist"], t["title"]),
            "title": t["title"],
            "credit": t["artist"],
            "artist": key,
            "album": t.get("album"),
            "webURL": t.get("webURL") or cover.get("pageURL"),
            "artworkURL": t.get("artworkURL") or cover.get("artworkURL"),
        })
    # A jump to a track needs times that lie inside the show's audio: radioeins gives none, and
    # two Bandcamp shows carry times far beyond their stream.
    length = p.get("streamDuration")
    timed = any(x["timecode"] for x in plays) and not (length and any(x["timecode"] > length for x in plays))
    keep = ARCHIVE_DAYS.get(p["source"])
    until = None
    if keep and p.get("airedAt"):
        aired = datetime.fromisoformat(p["airedAt"].replace("Z", "+00:00"))
        until = (aired + timedelta(days=keep)).isoformat()
    return {
        "id": p["showID"],
        "station": p["source"],
        "title": p["title"],
        "programme": p.get("programme"),
        "series": p.get("series"),
        "hosts": p.get("hosts") or [],
        "airedAt": p.get("airedAt"),
        "summary": p.get("summary"),
        "description": p.get("description") or None,
        "energy": p.get("energy"),
        "moods": p.get("moods") or [],
        "styles": [normalized(s) for s in p.get("styles") or []],
        "genres": [{"name": g["genre"], "share": g["share"]} for g in p.get("genreMix") or []],
        "webURL": p.get("webURL"),
        "imageURL": p.get("imageURL"),
        "locator": p.get("locator"),
        "streamStart": p.get("streamStart"),
        "streamDuration": length,
        "hasTrackTimes": bool(timed),
        "playableUntil": until,
        "stationTags": p.get("stationTags") or [],
        "plays": plays,
    }


def remove_store(path: str):
    if os.path.exists(path):
        (shutil.rmtree if os.path.isdir(path) else os.remove)(path)


def build(raw: str, out: str, now: str | None = None):
    """Writes the graph to `out`. A `.rl` file written directly keeps the space of its recycled
    write-ahead log (55 MB instead of 8 MB), so with the `relate` CLI on the PATH the graph is
    built in a directory store first and `relate clone` writes the compact single file."""
    started = time.time()
    now = now or datetime.now().astimezone().isoformat(timespec="seconds")
    shows, artists = read_records(raw)
    print(f"read {len(shows)} shows, {sum(len(s['plays']) for s in shows)} plays, {len(artists)} artists")
    vectors = show_vectors(shows)
    remove_store(out)
    cli = shutil.which("relate")
    if not out.endswith(".rl") or not cli:
        if out.endswith(".rl"):
            print("note: no `relate` CLI on the PATH, so the .rl file is written directly and stays large")
        build_store(shows, artists, vectors, out, now)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            store = os.path.join(tmp, "store")
            build_store(shows, artists, vectors, store, now)
            subprocess.run([cli, "clone", store, out], check=True, capture_output=True, text=True)
    size = os.path.getsize(out) / 1e6 if os.path.isfile(out) else None
    print(f"wrote {out}" + (f" ({size:.1f} MB)" if size else "") + f" in {time.time() - started:.1f}s")


def build_store(shows: list, artists: list, vectors: dict, out: str, now: str):
    started = time.time()
    db = relate.connect(out)
    for statement in SCHEMA:
        db.execute(statement)

    db.execute(
        "UNWIND $rows AS row MERGE (s:Station {id: row.id}) SET s.name = row.name",
        {"rows": [{"id": k, "name": v} for k, v in STATIONS.items()]},
    )

    for chunk in batches([show_row(s) for s in shows], 500):
        db.execute(LOAD_SHOWS, {"rows": chunk})
    print(f"shows loaded ({time.time() - started:.1f}s)")

    for chunk in batches(artists):
        db.execute(LOAD_ARTISTS, {"rows": chunk})
    print(f"artists loaded ({time.time() - started:.1f}s)")

    for chunk in batches([row for s in shows for row in play_rows(s)]):
        db.execute(LOAD_PLAYS, {"rows": chunk})
    print(f"plays loaded ({time.time() - started:.1f}s)")

    # The show as a line: each play points at the next one of its show.
    db.execute(
        """
        MATCH (s:Show)-[:HAS]->(p:Play), (s)-[:HAS]->(q:Play)
        WHERE q.pos = p.pos + 1
        CREATE (p)-[:NEXT]->(q)
        """
    )
    print(f"lines linked ({time.time() - started:.1f}s)")

    # The DJ transitions: one edge per ordered pair of different artists played back to back,
    # with the shows it happened on.
    db.execute(
        """
        MATCH (s:Show)-[p1:PLAYED]->(:Track)-[:BY]->(a:Artist),
              (s)-[p2:PLAYED]->(:Track)-[:BY]->(b:Artist)
        WHERE p2.pos = p1.pos + 1 AND a <> b
        WITH a, b, collect(DISTINCT s.id) AS shows
        CREATE (a)-[:SEGUED_INTO {count: size(shows), shows: shows}]->(b)
        """
    )
    print(f"transitions derived ({time.time() - started:.1f}s)")

    # The index for long routes: one edge per excerpt of 3 to 8 plays, from its first artist to its
    # last. Relate's fast shortest path filters by type only, so whether the excerpt can be played
    # (as of `now`) is in the type.
    playable = "s.hasTrackTimes AND (s.playableUntil IS NULL OR s.playableUntil > datetime($now))"
    for kind, condition in (("PLAYED_BEFORE", playable), ("PLAYED_BEFORE_NO_AUDIO", f"NOT ({playable})")):
        db.execute(
            f"""
            MATCH (s:Show)-[:HAS]->(p:Play)-[:NEXT]->{{2,7}}(q:Play), (p)-[:BY]->(x:Artist), (q)-[:BY]->(y:Artist)
            WHERE x <> y AND {condition}
            CREATE (x)-[:{kind} {{show: p.show, from: p.pos, to: q.pos, len: q.pos - p.pos + 1}}]->(y)
            """,
            {"now": now},
        )
    print(f"route index built, playable as of {now[:16]} ({time.time() - started:.1f}s)")

    vector_rows = [{"id": k, "v": v} for k, v in vectors.items()]
    for chunk in batches(vector_rows, 200):
        db.execute(
            f"UNWIND $rows AS row MATCH (s:Show {{id: row.id}}) "
            f"SET s.embedding = vector(row.v, {DIMENSIONS}, FLOAT32)",
            {"rows": chunk},
        )
    for statement in SEARCH_INDEXES:
        db.execute(statement)
    print(f"{len(vector_rows)} show vectors and search indexes ({time.time() - started:.1f}s)")

    for label, rel in [("Show", None), ("Artist", None), ("Track", None), ("Play", None), ("Host", None),
                       ("Tag", None), (None, "PLAYED"), (None, "NEXT"), (None, "SEGUED_INTO"),
                       (None, "PLAYED_BEFORE"), (None, "PLAYED_BEFORE_NO_AUDIO"), (None, "TAGGED")]:
        q = f"MATCH (n:{label}) RETURN count(n) AS n" if label else f"MATCH ()-[r:{rel}]->() RETURN count(r) AS n"
        print(f"  {label or rel}: {list(db.execute(q))[0]['n']}")
    db.commit()
    db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw", default="data/raw")
    parser.add_argument("--out", default="data/wren.rl")
    parser.add_argument("--now", help="the moment 'playable' is judged at in the route index (ISO; default: now)")
    args = parser.parse_args()
    build(args.raw, args.out, args.now)


if __name__ == "__main__":
    main()
