"""What the listener likes, written into the graph, and what the graph says back.

    (:Listener {name})-[:LIKED {at, via}]->(:Track)

The only part of Segue that writes. A like is one statement, committed as it runs, in the working
copy of the store (segue/store.py); `via` says who wrote it, the page or an agent by name. Because
a like is an edge like any other, the questions that follow it are ordinary patterns: from the
liked tracks to their artists, and from there along the plays to what DJs played next, or to the
shows that played them.

    uv run python -m segue.likes                      # what the working copy holds
"""

import json
from pathlib import Path

from .ask import MAKER, cards, now_text, timed
from .route import PLAYABLE

LISTENER = "you"    # one listener: the person at this machine

LIKE = """MATCH (t:Track {key: $track})
MERGE (l:Listener {name: $listener})
MERGE (l)-[r:LIKED]->(t)
  ON CREATE SET r.at = datetime(), r.via = $via
RETURN t.key AS track, t.title AS title, t.credit AS credit, toString(r.at) AS at, r.via AS via"""

UNLIKE = """MATCH (:Listener {name: $listener})-[r:LIKED]->(t:Track {key: $track})
DELETE r
RETURN t.key AS track, t.title AS title, t.credit AS credit"""

LIKED = """MATCH (:Listener {name: $listener})-[r:LIKED]->(t:Track)-[:BY]->(a:Artist)
RETURN t.key AS track, t.title AS title, t.credit AS credit, a.key AS artistKey, a.name AS artist,
       t.artworkURL AS artworkURL, toString(r.at) AS at, r.via AS via
ORDER BY r.at DESC, title"""

# From what is liked to what DJs played straight after it: the artists most of the liked ones lead to.
NEXT = f"""MATCH (:Listener {{name: $listener}})-[:LIKED]->(:Track)-[:BY]->(a:Artist)
WITH collect(DISTINCT a) AS liked
UNWIND liked AS a
MATCH (a)<-[:BY]-(p:Play)-[:NEXT]->(:Play)-[:BY]->(b:Artist)
WHERE NOT b IN liked
MATCH (s:Show {{id: p.show}})
{MAKER.format(keep="a, b, s")}
RETURN b.key AS key, b.name AS name, count(DISTINCT a) AS likedArtists,
       collect(DISTINCT {{key: a.key, name: a.name}})[..3] AS playedAfter,
       count(DISTINCT s) AS shows, count(DISTINCT dj) AS djs, collect(DISTINCT dj)[..3] AS by
ORDER BY likedArtists DESC, djs DESC, shows DESC, name LIMIT 12"""

# The shows that played the liked artists. An artist that few shows play says more about a show.
SHOWS = """MATCH (:Listener {{name: $listener}})-[:LIKED]->(:Track)-[:BY]->(a:Artist)
WITH DISTINCT a
MATCH (a)<-[:BY]-(p:Play)
WITH a, collect(DISTINCT p.show) AS playedBy
UNWIND playedBy AS id
MATCH (s:Show {{id: id}}){playable}
WITH s, collect(a.name) AS artists, sum(1.0 / size(playedBy)) AS weight
RETURN s.id AS show, artists, weight
ORDER BY size(artists) DESC, weight DESC, s.airedAt DESC LIMIT {limit}"""


def shows_statement(playable_only: bool, limit: int) -> str:
    return SHOWS.format(playable=f"\nWHERE {PLAYABLE.format(k='')}" if playable_only else "", limit=limit)


def likes(db, listener: str = LISTENER) -> dict:
    """The tracks the listener likes, latest first."""
    found, ms = timed(db, LIKED, {"listener": listener})
    seen, out = set(), []
    for row in found:
        if row["track"] not in seen:        # a track credited to two artists is still one like
            seen.add(row["track"])
            out.append(row)
    return {"likes": out, "cypher": LIKED, "params": {"listener": listener}, "ms": ms}


def set_like(db, track: str, liked: bool = True, via: str = "page", listener: str = LISTENER) -> dict:
    """Writes or removes one like. `track` is a track's key, as routes give it. Liking twice keeps
    the first like, with its time and who wrote it."""
    statement = LIKE if liked else UNLIKE
    params = {"track": track, "listener": listener, **({"via": via} if liked else {})}
    cursor = db.execute(statement, params)
    found = [dict(row) for row in cursor]
    summary = cursor.consume()
    known = found or [dict(row) for row in db.execute(
        "MATCH (t:Track {key: $track}) RETURN t.key AS track, t.title AS title, t.credit AS credit", {"track": track})]
    if not known:
        return {"ok": False, "reason": f"no track with the key {track}"}
    counters = {name: n for name, n in summary.counters.items() if n}
    count = list(db.execute("MATCH (:Listener {name: $listener})-[r:LIKED]->() RETURN count(r) AS n",
                            {"listener": listener}))[0]["n"]
    return {"ok": True, "liked": liked, **known[0], "likes": count, "written": counters,
            "cypher": statement, "params": params, "ms": round(summary.execute_ms, 2)}


def from_likes(db, playable_only: bool = False, now: str | None = None, limit: int = 8,
               listener: str = LISTENER) -> dict:
    """Where the likes lead: the artists DJs played straight after the liked ones, and the shows
    that played them."""
    now = now or now_text()
    limit = max(1, min(int(limit), 20))
    count = list(db.execute("MATCH (:Listener {name: $listener})-[:LIKED]->(t:Track) RETURN count(DISTINCT t) AS n",
                            {"listener": listener}))[0]["n"]
    if not count:
        return {"asked": False, "likes": 0, "reason": "nothing is liked yet"}
    out: dict = {"asked": True, "likes": count, "playableOnly": playable_only}
    found, ms = timed(db, NEXT, {"listener": listener})
    out["next"] = {"cypher": NEXT, "ms": ms, "params": {"listener": listener}, "artists": found}
    statement = shows_statement(playable_only, limit)
    params = {"listener": listener, **({"now": now} if playable_only else {})}
    found, ms = timed(db, statement, params)
    about = cards(db, [row["show"] for row in found], now)
    out["shows"] = {"cypher": statement, "ms": ms, "params": dict(params, **({"now": now[:16]} if playable_only else {})),
                    "shows": [dict(about[row["show"]], liked=row["artists"]) for row in found if row["show"] in about]}
    return out


def main():
    import relate

    from .store import working_copy

    path = working_copy(Path("data/wren.rl"))
    if not path.exists():
        raise SystemExit(f"{path} is not there yet: Segue makes it on its first start.")
    db = relate.connect(str(path), read_only=True)
    print(json.dumps({"likes": likes(db)["likes"], "fromLikes": from_likes(db)}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
