"""Questions to the graph beyond "how do I get from A to B". Each is one statement of Cypher, and
the page shows the statement next to its answer.

    uv run python -m segue.ask feel "late-night spiritual jazz"     # shows by meaning and by words
    uv run python -m segue.ask like 686                             # shows like a show, two ways
    uv run python -m segue.ask next "Bonobo"                        # who is played right after
    uv run python -m segue.ask agreed                               # segues that several DJs played
    uv run python -m segue.ask between                              # artists that routes between DJs pass
    uv run python -m segue.ask far "Alice Coltrane"                 # how far everyone is from an artist

Shows are found two ways at once: by meaning (a vector index over what the curator wrote about each
show) and by words (full text over titles, summaries, styles and moods). The lists are merged by
rank, so neither score has to be translated into the other.
"""

import json
import re
import sys
import time
from datetime import datetime, timezone

from .embed import DIMENSIONS
from .route import PLAYABLE, artist, genres_of, made_by, rows

CANDIDATES = 40  # how many shows each search may put forward
RRF = 60         # reciprocal rank fusion: a show at rank r in a list gets 1 / (60 + r) points


def timed(db, statement: str, params: dict) -> tuple[list[dict], float]:
    started = time.perf_counter()
    found = rows(db, statement, params)
    return found, round((time.perf_counter() - started) * 1000, 2)


def now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- shows, as the page lists them

def cards(db, ids: list[int], now: str) -> dict[int, dict]:
    """What the page shows of a show: who made it, when, its picture, moods and styles, and the four
    best-known artists it played, as places to start a route from."""
    if not ids:
        return {}
    found = rows(db, f"""
        UNWIND $ids AS id
        MATCH (s:Show) WHERE s.id = id
        OPTIONAL MATCH (s)-[:EPISODE_OF]->(se:Series)
        OPTIONAL MATCH (st:Station {{id: s.station}})
        RETURN s.id AS id, s.title AS title, s.station AS station, coalesce(st.name, s.station) AS stationName,
               se.name AS series, COLLECT {{ MATCH (s)-[:HOSTED_BY]->(h:Host) RETURN h.name ORDER BY h.name }} AS hosts,
               toString(s.airedAt) AS airedAt, s.imageURL AS imageURL, s.webURL AS webURL, s.energy AS energy,
               s.moods AS moods, s.styles AS styles, s.summary AS summary, {PLAYABLE.format(k="")} AS playable""",
                 {"ids": ids, "now": now})
    played = rows(db, """
        UNWIND $ids AS id
        MATCH (s:Show) WHERE s.id = id
        MATCH (s)-[:HAS]->(:Play)-[:BY]->(x:Artist)
        WITH s, x, COUNT { (x)<-[:BY]-(:Play) } AS plays ORDER BY plays DESC
        RETURN s.id AS id, collect(DISTINCT {key: x.key, name: x.name})[..4] AS artists""", {"ids": ids})
    artists = {row["id"]: row["artists"] for row in played}
    mix = genres_of(db, ids)
    out = {}
    for row in found:
        split = lambda text: [word for word in (text or "").split(", ") if word]
        out[row["id"]] = dict(row, id=str(row["id"]), moods=split(row["moods"]), styles=split(row["styles"]),
                              artists=artists.get(row["id"], []), genres=mix.get(row["id"], []),
                              **made_by(row["hosts"], row["series"]))
    return out


# ---------- 1. start from a feeling

def words_of(text: str) -> str:
    """The text as a full-text query: any of its words, without the characters the syntax reserves."""
    return " OR ".join(dict.fromkeys(re.findall(r"\w+", text.lower())))


def feel_statement(by_meaning: bool, by_words: bool, playable_only: bool, limit: int) -> str:
    def search(index: str, how: str) -> str:
        return f"""  MATCH (s:Show)
  SEARCH s IN ({index} LIMIT {CANDIDATES}) SCORE AS score
  WITH s ORDER BY score DESC
  WITH collect(s) AS hits
  UNWIND range(0, size(hits) - 1) AS rank
  RETURN hits[rank] AS s, rank, '{how}' AS how"""

    parts = []
    if by_meaning:
        parts.append(search(f"VECTOR INDEX show_vec FOR vector($vector, {DIMENSIONS}, FLOAT32)", "meaning"))
    if by_words:
        parts.append(search("FULLTEXT INDEX show_text FOR $words", "words"))
    where = f"\nWHERE {PLAYABLE.format(k='')}" if playable_only else ""
    return "CALL () {\n" + "\n  UNION ALL\n".join(parts) + f"""
}}
WITH s, sum(1.0 / ({RRF} + rank)) AS points, collect(how) AS foundBy{where}
WITH s, points, foundBy ORDER BY points DESC LIMIT {limit}
MATCH (s)-[:HAS]->(:Play)-[:BY]->(x:Artist)
WITH s, points, foundBy, x, COUNT {{ (x)<-[:BY]-(:Play) }} AS plays ORDER BY plays DESC
RETURN s.id AS show, foundBy, points, collect(DISTINCT {{key: x.key, name: x.name}})[..4] AS artists
ORDER BY points DESC"""


def feel(db, text: str, vector: list[float] | None, playable_only: bool = False, now: str | None = None,
         limit: int = 8) -> dict:
    """Shows that fit a description, found by meaning and by words in one statement, each with the
    best-known artists it played. `vector` is the text as the embedding model sees it; without it
    (the model could not be loaded) the words alone are searched."""
    now = now or now_text()
    limit = max(1, min(int(limit), 20))
    words = words_of(text)
    if not words and vector is None:
        return {"asked": False, "reason": "nothing to search for"}
    statement = feel_statement(vector is not None, bool(words), playable_only, limit)
    params: dict = {}
    if vector is not None:
        params["vector"] = vector
    if words:
        params["words"] = words
    if playable_only:
        params["now"] = now
    found, ms = timed(db, statement, params)
    about = cards(db, [row["show"] for row in found], now)
    shows = [dict(about[row["show"]], foundBy=sorted(row["foundBy"]), points=round(row["points"], 4), artists=row["artists"])
             for row in found if row["show"] in about]
    shown = {"words": words} if words else {}
    if vector is not None:
        shown["vector"] = f"the text as {DIMENSIONS} numbers"
    if playable_only:
        shown["now"] = now[:16]
    return {"asked": True, "text": text, "byMeaning": vector is not None, "byWords": bool(words),
            "playableOnly": playable_only, "cypher": statement, "params": shown, "ms": ms, "shows": shows}


# ---------- 2. more like this show

LIKE_BY_MEANING = """MATCH (seed:Show {{id: $show}})
MATCH (s:Show)
SEARCH s IN (VECTOR INDEX show_vec FOR seed.embedding LIMIT {more}) SCORE AS score
WHERE s <> seed
RETURN s.id AS show, score
ORDER BY score DESC LIMIT {limit}"""

LIKE_BY_SHARED = """MATCH (seed:Show {{id: $show}})-[:FEELS|HAS_STYLE]->(x)<-[:FEELS|HAS_STYLE]-(s:Show)
WITH seed, s, collect(x.name) AS shared
WITH s, shared, COUNT {{ (seed)-[:FEELS|HAS_STYLE]->() }} AS mine,
     COUNT {{ (s)-[:FEELS|HAS_STYLE]->() }} AS theirs
RETURN s.id AS show, shared, 1.0 * size(shared) / (mine + theirs - size(shared)) AS score
ORDER BY score DESC, s.airedAt DESC LIMIT {limit}"""


def like(db, show: int, now: str | None = None, limit: int = 8) -> dict:
    """Shows like one show, asked two ways: by meaning (its own vector is the search argument, so no
    model is needed) and by the moods and styles the two share (their share of all the two have)."""
    now = now or now_text()
    limit = max(1, min(int(limit), 20))
    seed = cards(db, [show], now).get(show)
    if seed is None:
        return {"asked": False, "reason": "no such show"}
    out = {"asked": True, "show": seed, "params": {"show": seed["title"]}}
    lists = {}
    for name, template in (("meaning", LIKE_BY_MEANING), ("shared", LIKE_BY_SHARED)):
        statement = template.format(limit=limit, more=limit + 1)
        found, ms = timed(db, statement, {"show": show})
        lists[name] = found
        out[name] = {"cypher": statement, "ms": ms}
    about = cards(db, list({row["show"] for found in lists.values() for row in found}), now)
    for name, found in lists.items():
        out[name]["shows"] = [dict(about[row["show"]], score=round(row["score"], 3), shared=row.get("shared"))
                              for row in found if row["show"] in about]
    out["inBoth"] = len({row["show"] for row in lists["meaning"]} & {row["show"] for row in lists["shared"]})
    return out


# ---------- 3. what comes next

# Who made a show: its hosts, a pair counting as one, or its series where no DJ is named.
MAKER = """OPTIONAL MATCH (s)-[:EPISODE_OF]->(se:Series)
WITH {keep}, COLLECT {{ MATCH (s)-[:HOSTED_BY]->(h:Host) RETURN h.name ORDER BY h.name }} AS hosts, se
WITH {keep}, CASE WHEN size(hosts) > 0 THEN string.join(hosts, ' & ') ELSE se.name END AS dj"""

NEXT = f"""MATCH (a:Artist {{key: $artist}})<-[:BY]-(p:Play)-[:NEXT]->(q:Play)-[:BY]->(b:Artist)
WHERE b <> a
MATCH (s:Show {{id: p.show}})
{MAKER.format(keep="b, s")}
RETURN b.key AS key, b.name AS name, count(DISTINCT s) AS shows, count(DISTINCT dj) AS djs,
       collect(DISTINCT dj)[..3] AS by
ORDER BY djs DESC, shows DESC, name LIMIT 12"""

# Only DJs who are named count here. A show without a host (all of FM4's) would have its series
# stand in, and two series playing one station's rotation are not two people choosing the same thing.
AGREED = f"""MATCH (s:Show)-[:HAS]->(p:Play)-[:NEXT]->(q:Play), (p)-[:BY]->(a:Artist), (q)-[:BY]->(b:Artist)
WHERE a <> b
WITH a, b, s, COLLECT {{ MATCH (s)-[:HOSTED_BY]->(h:Host) RETURN h.name ORDER BY h.name }} AS hosts
WHERE size(hosts) > 0
WITH a, b, s, string.join(hosts, ' & ') AS dj
WITH a, b, count(DISTINCT dj) AS djs, count(DISTINCT s) AS shows, collect(DISTINCT dj) AS by
WHERE djs >= 2
RETURN a.key AS fromKey, a.name AS first, b.key AS toKey, b.name AS then, djs, shows, by
ORDER BY djs DESC, shows DESC, first"""

# Which artists do routes between far-apart artists run through? Relate has no centrality to call,
# so it is counted: one shortest path for every pair of the DJs' most-played artists, and for every
# artist a path passes, how many paths, from how many starts to how many goals, and the two farthest
# apart that it lies between. One path a pair, whichever Relate picks: all of them do not fit in a
# statement's memory (docs/RELATE-NOTES.md, note 15). It goes through all shows, with sound or
# without: the edges of shows that have left a station's archive since the store was built are still
# of the playable type, so a count kept to those would not be of what plays.
BETWEEN = """MATCH (h:Host)<-[:HOSTED_BY]-(:Show)-[:HAS]->(:Play)-[:BY]->(a:Artist)
WITH h, a, count(*) AS plays ORDER BY plays DESC, a.key
WITH h, collect(a)[0] AS most
WITH collect(DISTINCT most) AS ends
UNWIND ends AS a UNWIND ends AS b
WITH ends, a, b WHERE a <> b
MATCH p = ANY SHORTEST (a)-[:PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO]->{1,12}(b)
UNWIND nodes(p)[1..-1] AS via
WITH ends, via, a, b, length(p) AS excerpts ORDER BY excerpts DESC, a.key, b.key
WITH ends, via, count(*) AS routes, count(DISTINCT a) AS starts, count(DISTINCT b) AS goals,
     collect({fromKey: a.key, from: a.name, toKey: b.key, to: b.name, excerpts: excerpts})[0] AS farthest
RETURN via.key AS key, via.name AS artist, routes, starts, goals, farthest, size(ends) AS ends
ORDER BY routes DESC, artist LIMIT 15"""

_agreed: dict | None = None
_between: dict | None = None


def forget() -> None:
    """The store-wide answers are asked once; when shows come or go they are asked again."""
    global _agreed, _between
    _agreed = _between = None


def next_after(db, name: str) -> dict:
    """The artists played right after an artist, with how many shows and how many DJs did so."""
    a = artist(db, name)
    if a is None:
        return {"asked": False, "reason": f"no artist called {name}"}
    found, ms = timed(db, NEXT, {"artist": a["key"]})
    return {"asked": True, "artist": a, "cypher": NEXT, "params": {"artist": a["key"]}, "ms": ms, "next": found}


def agreed(db) -> dict:
    """Every segue, one artist straight into another, that two or more DJs played. The same for as
    long as the store is, so it is asked once."""
    global _agreed
    if _agreed is None:
        found, ms = timed(db, AGREED, {})
        _agreed = {"asked": True, "cypher": AGREED, "params": {}, "ms": ms, "segues": found}
    return _agreed


def between(db) -> dict:
    """The artists that the shortest paths between the DJs' most-played artists pass most often.
    Some twelve thousand searches in one statement, so it is asked once for as long as the store is."""
    global _between
    if _between is None:
        found, ms = timed(db, BETWEEN, {})
        ends = found[0]["ends"] if found else 0
        _between = {"asked": True, "cypher": BETWEEN, "params": {}, "ms": ms, "ends": ends, "pairs": ends * (ends - 1),
                    "artists": [{k: v for k, v in row.items() if k != "ends"} for row in found]}
    return _between


# ---------- 4. how far is everyone

def far_statement(playable_only: bool) -> str:
    types = "PLAYED_BEFORE" if playable_only else "PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO"
    return f"""MATCH p = SHORTEST 1 (a:Artist {{key: $from}})-[:{types}]->{{1,30}}(b:Artist)
WITH length(p) AS excerpts, b, COUNT {{ (b)<-[:BY]-(:Play) }} AS plays ORDER BY plays DESC
RETURN excerpts, count(*) AS artists, collect({{key: b.key, name: b.name}})[..5] AS some
ORDER BY excerpts"""


def far(db, name: str, playable_only: bool = False) -> dict:
    """How many excerpts away every other artist is: one shortest path to each, counted by length,
    with the best-known artists at each distance. The rest cannot be reached at all."""
    a = artist(db, name)
    if a is None:
        return {"asked": False, "reason": f"no artist called {name}"}
    statement = far_statement(playable_only)
    found, ms = timed(db, statement, {"from": a["key"]})
    everyone = rows(db, "MATCH (x:Artist) RETURN count(x) AS n")[0]["n"] - 1
    reached = sum(row["artists"] for row in found)
    return {"asked": True, "artist": a, "playableOnly": playable_only, "cypher": statement, "params": {"from": a["key"]},
            "ms": ms, "distances": found, "reached": reached, "unreached": everyone - reached, "everyone": everyone}


def main():
    import relate

    from . import embed

    what, rest = (sys.argv[1] if len(sys.argv) > 1 else "agreed"), " ".join(sys.argv[2:])
    db = relate.connect("data/wren.rl", read_only=True)
    if what == "feel":
        answer = feel(db, rest, embed.query_vector(rest))
    elif what == "like":
        answer = like(db, int(rest))
    elif what == "next":
        answer = next_after(db, rest)
    elif what == "far":
        answer = far(db, rest)
    elif what == "between":
        answer = between(db)
    else:
        answer = agreed(db)
    print(json.dumps(answer, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
