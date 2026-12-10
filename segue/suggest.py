"""Journeys to start from, and what the store holds.

Suggestions are routes between artists that many shows played: the reference journey first, then
pairs drawn with a fixed seed, so every start of the app offers the same ones. "Surprise me" draws
afresh.

    uv run python -m segue.suggest
"""

import json
import random

from .route import route, rows, search_index

# The journey the documentation walks through. Left out if the store does not hold both artists.
REFERENCE = ("alice coltrane", "little simz")


def well_known(db, shows: int) -> list[str]:
    """Keys of the artists that at least this many shows played."""
    return [row["key"] for row in rows(db, """
        MATCH (a:Artist)<-[:BY]-(p:Play)
        WITH a, count(DISTINCT p.show) AS shows WHERE shows >= $shows
        RETURN a.key AS key ORDER BY key""", {"shows": shows})]


def brief(found: dict) -> dict:
    return {key: found[key] for key in ("from", "to", "changes", "tracks", "seconds", "djs", "stations", "playable")}


def suggestions(db, count: int = 5, now: str | None = None) -> list[dict]:
    """Routes of one or two changes between well-known artists, each through shows by different
    DJs, playable where possible."""
    pool = well_known(db, 10)
    drawn = random.Random(20261204)
    pairs = [REFERENCE] + [tuple(drawn.sample(pool, 2)) for _ in range(60)] if len(pool) > 1 else [REFERENCE]
    out, seen = [], set()
    for start, goal in pairs:
        if len(out) == count:
            break
        if start in seen or goal in seen:
            continue
        found = route(db, start, goal, playable_only=True, now=now)
        if not found["found"]:
            found = route(db, start, goal, now=now) if (start, goal) == REFERENCE else found
        if not found["found"]:
            continue
        if (start, goal) != REFERENCE and not (1 <= found["changes"] <= 2 and found["djs"] == found["changes"] + 1):
            continue
        seen.update((start, goal))
        out.append(brief(found))
    return out


def surprise(db, playable_only: bool = False) -> dict:
    """Two artists with a route between them of one to three changes, drawn at random."""
    pool = well_known(db, 5)
    for _ in range(40):
        start, goal = random.sample(pool, 2)
        best, _ = search_index(db, start, goal, playable_only)
        if best and 2 <= len(best["excerpts"]) <= 4:
            names = {row["key"]: row["name"] for row in rows(
                db, "MATCH (a:Artist) WHERE a.key IN $keys RETURN a.key AS key, a.name AS name", {"keys": [start, goal]})}
            return {"found": True, "from": {"key": start, "name": names[start]}, "to": {"key": goal, "name": names[goal]}}
    return {"found": False}


def stats(db) -> dict:
    """How much is in the store."""
    count = lambda pattern: rows(db, f"MATCH {pattern} RETURN count(*) AS n")[0]["n"]
    import relate

    return {"relate": relate.__version__,
            "shows": count("(:Show)"), "plays": count("(:Play)"), "tracks": count("(:Track)"),
            "artists": count("(:Artist)"), "djs": count("(:Host)"), "series": count("(:Series)"),
            "stations": [row["name"] for row in rows(db, "MATCH (s:Station) RETURN s.name AS name ORDER BY name")]}


def main():
    import relate

    db = relate.connect("data/wren.rl", read_only=True)
    print(json.dumps({"stats": stats(db), "suggestions": suggestions(db), "surprise": surprise(db)},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
