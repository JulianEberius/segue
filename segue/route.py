"""Routes from one artist to another through excerpts of shows.

An excerpt is 3 to 8 consecutive plays of one show, in air order: `(:Play)-[:NEXT]->{2,7}(:Play)`.
Two excerpts in a row are joined at an artist that both shows played, or the second goes on in the
same show from the play where the first ended. Fewest excerpts first, then fewest changes of show,
then fewest tracks.

The loader has stored every excerpt as one edge from its first artist to its last, `PLAYED_BEFORE`
(`PLAYED_BEFORE_NO_AUDIO` where the show cannot be played), so a route of any length is one shortest
path over those edges. The same search along the lines themselves is kept for comparison: Relate 1.5
does not nest quantified patterns, so it needs one statement per number of excerpts, and each further
excerpt costs about ten times more.

    uv run python -m segue.route "Alice Coltrane" "Little Simz" [--playable] [--lines] [--json]
"""

import json
import sys
import time
from datetime import datetime, timezone

from .names import artist_key

# Along the lines, three excerpts take about 0.1 s and four would take seconds.
MAX_LINE_EXCERPTS = 3
# Over the index. Twelve excerpts are at least 25 tracks; the longest route seen needs ten.
MAX_EXCERPTS = 12

PLAYABLE = "s{k}.hasTrackTimes AND (s{k}.playableUntil IS NULL OR s{k}.playableUntil > datetime($now))"


def rows(db, statement: str, params: dict | None = None) -> list[dict]:
    return [dict(row) for row in db.execute(statement, params or {})]


def index_statement(playable_only: bool = False, selector: str = "ALL SHORTEST") -> str:
    """The Cypher for the best route over the index. The path search takes relationship types only,
    so whether a show can be played is in the type, and the rule for two excerpts in a row is
    applied to the paths it returns."""
    types = "PLAYED_BEFORE" if playable_only else "PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO"
    return f"""MATCH p = {selector} (a:Artist {{key: $from}})-[:{types}]->{{1,{MAX_EXCERPTS}}}(b:Artist {{key: $to}})
WITH relationships(p) AS rs
WHERE all(i IN range(1, size(rs) - 1) WHERE rs[i].show <> rs[i - 1].show OR rs[i].from = rs[i - 1].to)
WITH rs, reduce(c = 0, i IN range(1, size(rs) - 1) |
                c + CASE WHEN rs[i].show <> rs[i - 1].show THEN 1 ELSE 0 END) AS changes
RETURN [r IN rs | [r.show, r.from, r.to]] AS excerpts, changes,
       reduce(t = 0, r IN rs | t + r.len) - (size(rs) - 1 - changes) AS tracks
ORDER BY size(excerpts), changes, tracks LIMIT 1"""


def line_statement(excerpts: int, playable_only: bool = False) -> str:
    """The Cypher for a route of exactly this many excerpts, along the lines. One MATCH per excerpt:
    Cypher uses a relationship once per MATCH, and an excerpt that goes on where the last one ended
    comes back to the same play."""
    ks = range(1, excerpts + 1)
    lines = []
    for k in ks:
        start = "(a:Artist {key: $from})" if k == 1 else f"(x{k - 1})"
        end = "(b:Artist {key: $to})" if k == excerpts else f"(x{k}:Artist)"
        show = f", (s{k}:Show)-[:HAS]->(p{k})" if playable_only else ""
        lines.append(f"MATCH {start}<-[:BY]-(p{k}:Play)-[:NEXT]->{{2,7}}(q{k}:Play)-[:BY]->{end}{show}")
        where = [f"(p{k}.show <> q{k - 1}.show OR p{k} = q{k - 1})"] if k > 1 else []
        if playable_only:
            where.append(PLAYABLE.format(k=k))
        if where:
            lines.append("WHERE " + " AND ".join(where))
    joined = [f"CASE WHEN p{k} = q{k - 1} THEN 0 ELSE 1 END" for k in ks if k > 1]
    changes = " + ".join(joined) or "0"
    tracks = " + ".join(f"q{k}.pos - p{k}.pos + 1" for k in ks)
    if joined:
        tracks += f" - ({excerpts - 1} - ({changes}))"
    lines.append("RETURN [" + ", ".join(f"[p{k}.show, p{k}.pos, q{k}.pos]" for k in ks) + "] AS excerpts,")
    lines.append(f"       {changes} AS changes,")
    lines.append(f"       {tracks} AS tracks")
    lines.append("ORDER BY changes, tracks LIMIT 1")
    return "\n".join(lines)


def artist(db, name_or_key: str) -> dict | None:
    found = rows(db, "MATCH (a:Artist {key: $key}) RETURN a.key AS key, a.name AS name",
                 {"key": artist_key(name_or_key)})
    return found[0] if found else None


def _attempt(db, tried: list, via: str, cypher: str, params: dict, **note) -> dict | None:
    began = time.perf_counter()
    try:
        found = rows(db, cypher, params)
    except Exception as error:  # the store's memory limit, on a pair with very many shortest paths
        found, note = [], dict(note, error=str(error).split(".")[0])
    tried.append(dict(note, via=via, ms=round((time.perf_counter() - began) * 1000, 2), found=bool(found)))
    return dict(found[0], cypher=cypher, via=via) if found else None


def search_index(db, start: str, goal: str, playable_only: bool) -> tuple[dict | None, list[dict]]:
    """The best route over the index. All shortest paths are compared; should none of them keep the
    rule, or should there be too many to hold, the 200 shortest paths of any length are."""
    tried, params = [], {"from": start, "to": goal}
    for selector in ("ALL SHORTEST", "SHORTEST 200"):
        best = _attempt(db, tried, "index", index_statement(playable_only, selector), params, paths=selector)
        if best:
            return best, tried
    return None, tried


def search_lines(db, start: str, goal: str, playable_only: bool, now: str) -> tuple[dict | None, list[dict]]:
    """The best route along the lines, of up to three excerpts: the first number of excerpts that
    finds anything."""
    tried, params = [], {"from": start, "to": goal}
    if playable_only:
        params["now"] = now
    for n in range(1, MAX_LINE_EXCERPTS + 1):
        best = _attempt(db, tried, "lines", line_statement(n, playable_only), params, excerpts=n)
        if best:
            return best, tried
    return None, tried


def still_playable(db, excerpts: list[list], now: str) -> bool:
    """The index says what could be played when the store was built; archives run out after that."""
    shows = sorted({show for show, _, _ in excerpts})
    found = rows(db, f"MATCH (s:Show) WHERE s.id IN $ids AND {PLAYABLE.format(k='')} RETURN count(s) AS n",
                 {"ids": shows, "now": now})
    return found[0]["n"] == len(shows)


def search(db, start: str, goal: str, playable_only: bool, now: str, via: str = "index") -> tuple[dict | None, list[dict]]:
    """The best route as its statement returns it, and what was tried."""
    if via == "lines":
        return search_lines(db, start, goal, playable_only, now)
    best, tried = search_index(db, start, goal, playable_only)
    if best and playable_only and not still_playable(db, best["excerpts"], now):
        # A show's archive has run out since the build: the lines know, and are asked instead.
        tried[-1]["stale"] = True
        best, more = search_lines(db, start, goal, playable_only, now)
        tried += more
    return best, tried


def merged(excerpts: list[list]) -> list[list]:
    """Two excerpts in a row on one show, the second starting where the first ended, are one."""
    out = []
    for show, first, last in excerpts:
        if out and out[-1][0] == show and out[-1][2] == first:
            out[-1][2] = last
        else:
            out.append([show, first, last])
    return out


def made_by(hosts: list[str], series: str | None) -> dict:
    """Who a show's line is named and coloured after: its DJ, a pair of hosts counting as one, or
    its series where no DJ is named."""
    if hosts:
        return {"by": " & ".join(sorted(hosts)), "byKind": "dj"}
    return {"by": series or "", "byKind": "series"}


def genres_of(db, shows: list[int]) -> dict[int, list[dict]]:
    """The genre mix of each show, largest share first. The curator works the shares out from the
    tags of the artists a show played; a few shows have none."""
    mix: dict[int, list[dict]] = {}
    for row in rows(db, """
            MATCH (s:Show)-[g:IN_GENRE]->(x:Genre) WHERE s.id IN $ids
            RETURN s.id AS id, x.name AS name, g.share AS share ORDER BY share DESC""", {"ids": shows}):
        mix.setdefault(row["id"], []).append({"name": row["name"], "share": row["share"]})
    return mix


def excerpt(db, show: int, first: int, last: int, now: str, around: int = 3) -> dict:
    """One excerpt as liner notes: the show, who made it, the plays in air order, and the few plays
    before and after it."""
    info = rows(db, f"""
        MATCH (s:Show {{id: $id}})
        OPTIONAL MATCH (s)-[:EPISODE_OF]->(se:Series)
        OPTIONAL MATCH (s)-[:HOSTED_BY]->(h:Host)
        OPTIONAL MATCH (st:Station {{id: s.station}})
        RETURN s.title AS title, s.station AS station, coalesce(st.name, s.station) AS stationName,
               se.name AS series, collect(h.name) AS hosts,
               toString(s.airedAt) AS airedAt, s.webURL AS webURL, s.imageURL AS imageURL,
               s.locator AS locator, s.streamStart AS streamStart, s.streamDuration AS streamDuration,
               s.hasTrackTimes AS hasTrackTimes, toString(s.playableUntil) AS playableUntil,
               {PLAYABLE.format(k="")} AS playable""", {"id": show, "now": now})[0]
    info["plays"] = rows(db, "MATCH (s:Show {id: $id})-[:HAS]->(p:Play) RETURN count(p) AS n", {"id": show})[0]["n"]
    info["hosts"] = sorted(info["hosts"])
    info.update(made_by(info["hosts"], info["series"]))
    info["genres"] = genres_of(db, [show]).get(show, [])
    plays = rows(db, """
        MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:OF]->(t:Track), (p)-[:BY]->(x:Artist)
        WHERE p.pos >= $first AND p.pos <= $last
        RETURN p.pos AS pos, p.timecode AS timecode, p.duration AS duration, t.title AS title,
               t.credit AS credit, x.key AS artistKey, x.name AS artist, t.key AS trackKey,
               t.webURL AS webURL, t.artworkURL AS artworkURL
        ORDER BY pos""", {"id": show, "first": first - around, "last": last + around + 1})
    tracks = [t for t in plays if first <= t["pos"] <= last]
    # Where the excerpt starts and ends in the show's audio: from its first play to the play after
    # its last one. KEXP gives no track lengths, so the next play's time is the better end.
    starts = ends = None
    if info["hasTrackTimes"]:
        after = [t for t in plays if t["pos"] == last + 1]
        starts = tracks[0]["timecode"]
        if after:
            ends = after[0]["timecode"]
        elif tracks[-1]["duration"]:
            ends = tracks[-1]["timecode"] + tracks[-1]["duration"]
        else:
            ends = info["streamDuration"]
        if ends is None or ends <= starts:
            starts = ends = None
    brief = lambda t: {"pos": t["pos"], "artist": t["artist"], "artistKey": t["artistKey"], "title": t["title"]}
    # Show ids go out as strings: some are 64-bit and lose digits as JavaScript numbers.
    return {"show": dict(info, id=str(show)), "from": first, "to": last, "startsAt": starts, "endsAt": ends,
            "tracks": tracks,
            "before": [brief(t) for t in plays if t["pos"] < first],
            "after": [brief(t) for t in plays if last < t["pos"] <= last + around]}


def crossings(db, excerpts: list[dict], now: str) -> None:
    """Adds to every stop of the route the other shows that played its artist, grouped by who made
    them. The shows of the route itself are left out."""
    on_route = {e["show"]["id"] for e in excerpts}
    keys = sorted({t["artistKey"] for e in excerpts for t in e["tracks"]})
    found = rows(db, f"""
        MATCH (x:Artist)<-[:BY]-(p:Play)<-[:HAS]-(s:Show)
        WHERE x.key IN $keys
        OPTIONAL MATCH (s)-[:HOSTED_BY]->(h:Host)
        OPTIONAL MATCH (s)-[:EPISODE_OF]->(se:Series)
        OPTIONAL MATCH (st:Station {{id: s.station}})
        RETURN x.key AS key, s.id AS show, s.title AS title, coalesce(st.name, s.station) AS station,
               toString(s.airedAt) AS airedAt, se.name AS series, collect(DISTINCT h.name) AS hosts,
               min(p.pos) AS pos, {PLAYABLE.format(k="")} AS playable""", {"keys": keys, "now": now})
    mix = genres_of(db, sorted({row["show"] for row in found}))
    by_artist: dict[str, dict[tuple, list]] = {}
    for row in found:
        if str(row["show"]) in on_route:
            continue
        who = made_by(row["hosts"], row["series"])
        group = by_artist.setdefault(row["key"], {}).setdefault((who["by"], who["byKind"]), [])
        main = mix.get(row["show"])
        group.append({"id": str(row["show"]), "title": row["title"], "station": row["station"],
                      "airedAt": row["airedAt"], "pos": row["pos"], "playable": row["playable"],
                      "genre": main[0]["name"] if main else None})
    for e in excerpts:
        for t in e["tracks"]:
            groups = by_artist.get(t["artistKey"], {})
            t["crossings"] = sorted(
                ({"by": by, "byKind": kind, "shows": sorted(shows, key=lambda s: s["airedAt"] or "", reverse=True)}
                 for (by, kind), shows in groups.items()),
                key=lambda g: (-len(g["shows"]), g["by"]))
            t["otherShows"] = sum(len(g["shows"]) for g in t["crossings"])


# A stretch of a show around one play: two plays back along the line and five on. Each walk is
# written from the play that is known; written towards it, the same walk back takes 60 ms and not 0.1
# (docs/RELATE-NOTES.md).
AROUND = """MATCH (s:Show {id: $show})-[:HAS]->(at:Play)-[:BY]->(:Artist {key: $artist})
WITH at ORDER BY at.pos LIMIT 1
MATCH (at)<-[:NEXT]-{0,2}(first:Play)
WITH at, min(first.pos) AS first
MATCH (at)-[:NEXT]->{0,5}(last:Play)
RETURN at.pos AS at, first, max(last.pos) AS last"""


def line(db, show: int, artist_key: str, now: str | None = None) -> dict:
    """A show that crosses the route, to look at beside it: the plays around the first time it played
    an artist, in the shape of a route's excerpt, with the shows that cross at each of its stops."""
    now = now or datetime.now(timezone.utc).isoformat()
    began = time.perf_counter()
    found = rows(db, AROUND, {"show": show, "artist": artist_key})
    ms = round((time.perf_counter() - began) * 1000, 2)
    if not found or found[0]["at"] is None:
        return {"found": False, "reason": "that show did not play that artist"}
    at = found[0]
    e = excerpt(db, show, at["first"], at["last"], now)
    crossings(db, [e], now)
    return dict(e, found=True, at=at["at"] - at["first"], cypher=AROUND, ms=ms,
                params={"show": e["show"]["title"], "artist": artist_key})


def route(db, start: str, goal: str, playable_only: bool = False, now: str | None = None,
          via: str = "index") -> dict:
    """The route from one artist to another, as liner notes. `start` and `goal` are artist names or
    keys. `via` is "index" (any length) or "lines" (the same search without the index, up to two
    changes)."""
    now = now or datetime.now(timezone.utc).isoformat()
    began = time.perf_counter()
    a, b = artist(db, start), artist(db, goal)
    missing = [name for name, hit in ((start, a), (goal, b)) if not hit]
    if missing:
        return {"found": False, "reason": "no such artist: " + ", ".join(missing)}
    result = {"from": a, "to": b, "playableOnly": playable_only}
    if a["key"] == b["key"]:
        return dict(result, found=False, reason="start and goal are the same artist")
    best, tried = search(db, a["key"], b["key"], playable_only, now, via)
    result.update(tried=tried, searchMs=round(sum(t["ms"] for t in tried), 2))
    if not best:
        # The way back is only worth a mention where no route of any length was found.
        back = None if via == "lines" else search_index(db, b["key"], a["key"], playable_only)[0]
        reason = "no route" if via == "index" else f"no route with {MAX_LINE_EXCERPTS - 1} changes or fewer along the lines"
        if playable_only:
            reason += " through shows that can still be played"
        if back:
            reason += "; there is one the other way round"
        return dict(result, found=False, reason=reason, wayBack=bool(back), via=via,
                    ms=round((time.perf_counter() - began) * 1000, 1))
    excerpts = [excerpt(db, *e, now=now) for e in merged(best["excerpts"])]
    crossings(db, excerpts, now)
    seconds = [e["endsAt"] - e["startsAt"] if e["startsAt"] is not None else None for e in excerpts]
    return dict(
        result,
        found=True,
        via=best["via"],
        changes=len(excerpts) - 1,
        hops=len(best["excerpts"]),     # excerpts of up to 8 plays, before two on one show were joined
        tracks=best["tracks"],
        seconds=round(sum(seconds)) if all(x is not None for x in seconds) else None,
        playable=all(e["show"]["playable"] for e in excerpts),
        changesAt=[e["tracks"][-1]["artist"] for e in excerpts[:-1]],
        djs=len({e["show"]["by"] for e in excerpts}),
        stations=len({e["show"]["station"] for e in excerpts}),
        excerpts=excerpts,
        cypher=best["cypher"],
        ms=round((time.perf_counter() - began) * 1000, 1),
    )


def main():
    import relate

    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__.strip().splitlines()[-1].strip())
    db = relate.connect("data/wren.rl", read_only=True)
    found = route(db, args[0], args[1], playable_only="--playable" in sys.argv,
                  via="lines" if "--lines" in sys.argv else "index")
    if "--json" in sys.argv:
        print(json.dumps(found, indent=2, ensure_ascii=False))
        return
    if not found["found"]:
        print(found["reason"])
        return
    print(f"{found['from']['name']} to {found['to']['name']}: {found['changes']} changes, "
          f"{found['tracks']} tracks, found over the {found['via']} in {found['searchMs']} ms")
    for e in found["excerpts"]:
        show = e["show"]
        print(f"\n  {show['title']} · {show['by']} · {show['station']} · {(show['airedAt'] or '')[:10]}"
              f" · plays {e['from'] + 1} to {e['to'] + 1} of {show['plays']}"
              + ("" if show["playable"] else " · no sound"))
        for t in e["tracks"]:
            print(f"    {t['credit']}: {t['title']}" + (f"   (+{t['otherShows']})" if t["otherShows"] else ""))


if __name__ == "__main__":
    main()
