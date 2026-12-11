"""The local process: opens the store, serves the page, and offers the same functions to agents.

    uv run segue [--port N] [--no-browser] [--store PATH]
    uv run segue --read-only --no-agents --host 0.0.0.0 --no-browser      # one Segue for everyone

Without `--port` it takes 8765, or the next free port after it. `--store` names the working copy
that likes are written to (default: `data/wren.local.rl`, made from `data/wren.rl` on the first start).

A Segue that many people open is started with `--read-only`: it opens the published store itself,
makes no working copy and writes nothing, so nobody finds another visitor's likes or shows. The page
says so where the like and the "add" would be. `--no-agents` leaves out `/mcp`: an agent's call is
shown on every open page, which is right on one person's machine and wrong among strangers.
`--host` names the address to listen on, for a process behind a proxy or in a container.

The page calls `/api/...`; an agent connects to `/mcp` (streamable HTTP) and calls tools. Both end
in the same functions: `segue.search`, `segue.route` and `segue.suggest` for routes, `segue.ask` for
the other questions to the graph, `segue.likes` for what the listener likes, `segue.kexp` and
`segue.ingest` for shows the station has aired since the store was built (likes and those shows
are what is written), `segue.schema` and `segue.query` for an agent that wants to ask in its own Cypher.
The page plays sound from the stations' own servers; `segue.stream` only finds the address.
What an agent calls reaches the open page over `/events` (`segue.live`), and the page shows the
call. An agent asks the graph and writes to it; it does not steer the page. A route comes with a
link to the page, for the person to open.
"""

import argparse
import asyncio
import json
import logging
import socket
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pydantic import AliasChoices, Field
from sse_starlette import EventSourceResponse
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

from . import ask, embed, ingest, kexp, likes, live, query, search, stream, suggest
from . import schema as schemas
from . import route as routes
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "wren.rl"

store = Store(STORE)


def also(*names: str):
    """A tool's argument under its own name, the first, and under the names an agent guesses when it
    calls before it has read the tool's schema (Claude Code loads the schemas of an MCP server's
    tools late, and a first call with `query` for `statement` would otherwise fail)."""
    return Field(validation_alias=AliasChoices(*names))


mcp = MCPServer(
    "segue",
    instructions="Segue finds routes between artists through radio shows: excerpts of DJs' sets, in the "
    "order they were played, joined where two shows played the same artist. Use `find` to look up "
    "artists by name, then `route` for the way from one to another; `surprise` draws a pair. Segue has "
    "a page that draws a route as a map and plays it from the stations' archives: you cannot open or "
    "steer it, but every route comes with a `link` to it, which you give the person who wants to see "
    "or hear the route. `shows_that_fit` finds shows by a description, "
    "`shows_like` by another show, `played_next` says what DJs played after an artist, `how_far` how "
    "far every other artist is. `like_track` writes a like into the graph for the person (use it when "
    "they say they like a track; a route's tracks carry the key), `liked_tracks` reads them "
    "back and `from_likes` follows them. `new_shows` lists what KEXP has aired since the store was "
    "built, `add_show` fetches one of them from the station and writes it into the graph, so that "
    "routes can run through it, and `remove_added_shows` takes them all out again. For anything else, "
    "read `schema` and ask with `cypher`.",
)


def journey_of(found: dict, playable_only: bool) -> dict | None:
    """What the page needs to show a route that was found."""
    if not found.get("found"):
        return None
    return {"from": found["from"]["key"], "to": found["to"]["key"], "playable": playable_only}


@mcp.tool(structured_output=True)
async def find(text: Annotated[str, also("text", "query", "name", "q")], ctx: Context, limit: int = 8) -> dict[str, Any]:
    """Artists, DJs and shows whose name or description matches the text. Tolerates a typo per word.
    Artists come with the number of shows that played them; routes start and end at artists."""
    live.called("find", live.text_of("find", text), live.caller(ctx))
    return await store.call(search.find, text, limit)


@mcp.tool(structured_output=True)
async def route(start: Annotated[str, also("start", "source", "from", "origin")],
                goal: Annotated[str, also("goal", "target", "to", "destination", "end")], ctx: Context, playable_only: bool = False) -> dict[str, Any]:
    """The route from one artist to another: excerpts of 3 to 8 tracks from radio shows, each in the
    order its DJ played it, joined where two shows played the same artist. Fewest excerpts first,
    then fewest changes of show, then fewest tracks. `start` and `goal` are artist names. With
    `playable_only`, only shows whose audio the station still keeps, with track times, are used.
    Every track comes with the other shows that played its artist, grouped by DJ. `link` is the
    route on Segue's page, as a map that plays: give it to the person who wants to see or hear it."""
    found = await store.call(routes.route, start, goal, playable_only)
    journey = journey_of(found, playable_only)
    live.called("route", live.text_of("route", start, goal, playable_only=playable_only), live.caller(ctx), journey)
    return dict(found, link=live.link(journey)) if journey else found


@mcp.tool(structured_output=True)
async def surprise(ctx: Context, playable_only: bool = False) -> dict[str, Any]:
    """Two artists, drawn at random, with a route between them of one to three changes. Pass them
    to `route`."""
    live.called("surprise", live.text_of("surprise", playable_only=playable_only), live.caller(ctx))
    return await store.call(suggest.surprise, playable_only)


def brief_show(show: dict) -> dict:
    """A show as an agent needs it: without the long texts the page shows."""
    return {key: show[key] for key in ("id", "title", "by", "stationName", "airedAt", "playable", "moods", "styles",
                                       "genres", "artists", "foundBy", "score", "shared", "liked") if show.get(key) not in (None, [])}


@mcp.tool(structured_output=True)
async def shows_that_fit(description: Annotated[str, also("description", "query", "text", "feeling")], ctx: Context, playable_only: bool = False) -> dict[str, Any]:
    """Shows that fit a description such as "late-night spiritual jazz", found two ways in one
    statement: by meaning (a vector index over what was written about each show) and by words (full
    text). Each show comes with its best-known artists: pass one to `route` as a start or a goal."""
    live.called("shows_that_fit", live.text_of("shows_that_fit", description, playable_only=playable_only), live.caller(ctx))
    text = description.strip()[:200]
    answer = await store.call(ask.feel, text, await vector_of(text) if text else None, playable_only)
    return dict(answer, shows=[brief_show(s) for s in answer.get("shows", [])])


@mcp.tool(structured_output=True)
async def shows_like(show: str, ctx: Context) -> dict[str, Any]:
    """Shows like one show, asked two ways: by meaning (the show's own vector is the search argument)
    and by the moods and styles the two share. `show` is a show's id, as `route` and the other tools
    give it."""
    live.called("shows_like", live.text_of("shows_like", show), live.caller(ctx))
    try:
        answer = await store.call(ask.like, int(show))
    except ValueError:
        return {"asked": False, "reason": "no such show"}
    for name in ("meaning", "shared"):
        if name in answer:
            answer[name] = dict(answer[name], shows=[brief_show(s) for s in answer[name]["shows"]])
    if "show" in answer:
        answer["show"] = brief_show(answer["show"])
    return answer


@mcp.tool(structured_output=True)
async def played_next(artist: str, ctx: Context) -> dict[str, Any]:
    """The artists DJs played straight after an artist, with how many shows and how many DJs did so."""
    live.called("played_next", live.text_of("played_next", artist), live.caller(ctx))
    return await store.call(ask.next_after, artist)


@mcp.tool(structured_output=True)
async def how_far(artist: str, ctx: Context, playable_only: bool = False) -> dict[str, Any]:
    """How many excerpts away every other artist is from one: one shortest path to each, counted by
    its length, with a few well-known artists at each distance."""
    live.called("how_far", live.text_of("how_far", artist, playable_only=playable_only), live.caller(ctx))
    return await store.call(ask.far, artist, playable_only)


def likes_changed(answer: dict) -> dict:
    """Tells the open pages that the likes are not what they were, and forgets answers that used them."""
    if answer.get("ok"):
        schemas.forget()
        live.tell({"type": "likes", "likes": answer["likes"]})
    return answer


def cannot_write() -> str:
    """Why nothing can be written, for the page or the agent that asked."""
    if store.read_only:
        return "This Segue is open to everyone and read-only. Likes and added shows are written in a copy of your own."
    return "This Segue has its store open read-only (another one holds the working copy), so nothing can be written."


@mcp.tool(structured_output=True)
async def like_track(track: str, ctx: Context) -> dict[str, Any]:
    """Writes into the graph that the person likes a track: (:Listener)-[:LIKED]->(:Track), with the
    time and your name. `track` is a track's key (`trackKey` in a route's tracks). An open page
    shows the like at once, since it reads the graph. Use it when the person says so, not on your own."""
    by = live.caller(ctx)
    live.called("like_track", live.text_of("like_track", track), by)
    if not await store.open():
        return {"ok": False, "reason": cannot_write()}
    return likes_changed(await store.call(likes.set_like, track, True, by))


@mcp.tool(structured_output=True)
async def unlike_track(track: str, ctx: Context) -> dict[str, Any]:
    """Removes a like from the graph. `track` is the track's key."""
    live.called("unlike_track", live.text_of("unlike_track", track), live.caller(ctx))
    if not await store.open():
        return {"ok": False, "reason": cannot_write()}
    return likes_changed(await store.call(likes.set_like, track, False))


@mcp.tool(structured_output=True)
async def liked_tracks(ctx: Context) -> dict[str, Any]:
    """The tracks the person likes, latest first, each with when it was liked and who wrote it down
    (the page, or an agent by name)."""
    live.called("liked_tracks", "liked_tracks()", live.caller(ctx))
    return await store.call(likes.likes)


@mcp.tool(structured_output=True)
async def from_likes(ctx: Context, playable_only: bool = False) -> dict[str, Any]:
    """Where the person's likes lead: the artists DJs played straight after the liked ones (pass one
    to `route` as a goal), and the shows that played the liked artists."""
    live.called("from_likes", live.text_of("from_likes", playable_only=playable_only), live.caller(ctx))
    answer = await store.call(likes.from_likes, playable_only)
    if "shows" in answer:
        answer["shows"] = dict(answer["shows"], shows=[brief_show(s) for s in answer["shows"]["shows"]])
    return answer


_scrapes: dict[str, dict] = {}      # what the station answered for the shows added since this start


async def aired_since(fresh: bool = False) -> dict:
    """What KEXP has aired since the latest of its shows that came with the store, and where each
    of those shows stands: "new", "added", "there" (it came with the store), still "on air", or
    "too recent" for the station's archive."""
    latest = await store.call(ingest.since, "kexp")
    if not latest:
        return {"ok": False, "reason": "the store holds no KEXP show to count from"}
    asked = f"{kexp.API}/v2/shows/?start_time_after={latest['airedAt']}"
    try:
        async with kexp.client() as http:
            listed = await kexp.listing(http, latest["airedAt"], fresh)
    except (httpx.HTTPError, ValueError) as error:
        # The station cannot be asked, but what was added earlier is in the graph: it can still be
        # looked at and taken out.
        reason = f"KEXP did not answer ({type(error).__name__})"
        mine = sorted((one for one in await store.call(ingest.added) if one["station"] == "kexp"), key=lambda one: one["airedAt"])
        if not mine:
            return {"ok": False, "reason": reason}
        return {"ok": True, "offline": reason, "station": "KEXP", "asked": asked, "since": latest, "writable": await store.open(),
                "shows": [{"number": int(one["locator"]), "id": one["id"], "airedAt": one["airedAt"], "title": one["title"],
                           "programme": one["programme"] or one["title"], "hosts": one["hosts"], "tags": [], "tagline": None,
                           "imageURL": None, "endedAt": None, "state": "added"} for one in mine]}
    have = await store.call(ingest.there, "kexp", latest["airedAt"])
    now = datetime.now(timezone.utc)
    shows = []
    for one in listed:
        known = have.get(str(one["number"]))
        shows.append(dict(one, id=str(one["id"]),
                          state=("added" if known["added"] else "there") if known else kexp.state(one, now)))
    return {"ok": True, "station": "KEXP", "asked": asked, "since": latest, "shows": shows, "writable": await store.open()}


async def add_one(number: int, start: str | None = None) -> dict:
    """Fetches one show from KEXP and writes it into the graph. `start` is the artist the page's
    route starts from: routes into the new show are looked for from there first."""
    if not await store.open():
        return {"ok": False, "reason": cannot_write()}
    listed = await aired_since()
    if not listed["ok"] or listed.get("offline"):
        return {"ok": False, "reason": listed.get("offline") or listed["reason"]}
    one = next((show for show in listed["shows"] if show["number"] == number), None)
    if one is None:
        return {"ok": False, "reason": f"KEXP lists no show {number} since {listed['since']['title']}"}
    if one["state"] != "new":
        why = {"added": "it was added already", "there": "it came with the store", "on air": "it is still on air",
               "too recent": "KEXP's archive lags the broadcast by about three hours"}[one["state"]]
        return {"ok": False, "reason": f"{one['title']} cannot be added: {why}", "show": one["id"]}
    started = time.perf_counter()
    try:
        async with kexp.client() as http:
            got = await kexp.show(http, number)
    except LookupError as error:
        return {"ok": False, "reason": str(error)}
    except (httpx.HTTPError, ValueError) as error:
        return {"ok": False, "reason": f"KEXP did not answer ({type(error).__name__})"}
    fetched = round((time.perf_counter() - started) * 1000)
    record, vector = got["record"], None
    if embed.ready():       # without the model the show is found by its words only
        show, _ = ingest.record_of(record)
        vector = await asyncio.to_thread(embed.passage_vector, ingest.text_of(show, record))
    else:
        embed.load_in_background()
    out = await store.call(ingest.add, record, None, vector)
    if out.get("ok"):
        out.update(scrape=got["scrape"], fetchMs=fetched,
                   ways=await store.call(ingest.ways_in, int(out["show"]), [start, *suggest.REFERENCE]))
        _scrapes[out["show"]] = got["scrape"]
        graph_changed({"added": out["show"], "title": out["title"]})
    return out


def graph_changed(what: dict) -> None:
    """Tells the open pages that shows came or went, and forgets answers that counted them."""
    schemas.forget()
    ask.forget()
    live.tell(dict(what, type="graph"))


def brief_added(out: dict) -> dict:
    """What an agent is told about a show it added: the numbers, not the drawing."""
    if not out.get("ok"):
        return out
    plays = out["picture"]["plays"]
    return {"ok": True, "show": out["show"], "title": out["title"], "airedAt": out["picture"]["show"]["airedAt"],
            "fetchMs": out["fetchMs"], "writeMs": out["ms"], "written": out["written"], "numbers": out["picture"]["numbers"],
            "newArtists": list(dict.fromkeys(p["name"] for p in plays if p["newArtist"])),
            "routesIn": [{"start": way["from"]["name"], "goal": way["to"]["name"], "changes": way["changes"],
                          "playable_only": way["playable"],
                          "link": live.link({"from": way["from"]["key"], "to": way["to"]["key"], "playable": way["playable"]})}
                         for way in out["ways"]],
            "knownArtists": list(dict.fromkeys(p["name"] for p in sorted(plays, key=lambda p: -p["artistShows"]) if not p["newArtist"]))[:12]}


@mcp.tool(structured_output=True)
async def new_shows(ctx: Context) -> dict[str, Any]:
    """What KEXP has aired since the latest of its shows that came with the store, oldest first. A
    show whose `state` is "new" can be added with `add_show`, by its `number`."""
    live.called("new_shows", "new_shows()", live.caller(ctx))
    return await aired_since()


@mcp.tool(structured_output=True)
async def add_show(number: int, ctx: Context) -> dict[str, Any]:
    """Fetches one show from KEXP's own API (its `number` in `new_shows`) and writes it into the graph
    in one transaction: the show, its plays, the artists and tracks nobody had played yet, and the
    shortcuts that routes use. `routesIn` names routes that end at an artist the show brought, each
    with its `link` to the page: ask for one with `route`. An open page counts the show at once."""
    live.called("add_show", live.text_of("add_show", number), live.caller(ctx))
    return brief_added(await add_one(int(number)))


@mcp.tool(structured_output=True)
async def remove_added_shows(ctx: Context) -> dict[str, Any]:
    """Takes every show that was added with `add_show` (or on the page) out of the graph again, with
    what came with it. The graph is then the one the store came with, plus the likes."""
    live.called("remove_added_shows", "remove_added_shows()", live.caller(ctx))
    if not await store.open():
        return {"ok": False, "reason": cannot_write()}
    out = await store.call(ingest.remove)
    if out["removed"]:
        graph_changed({"removed": [show["id"] for show in out["removed"]]})
    return {"ok": True, "removed": [show["title"] for show in out["removed"]], "ms": out["ms"], "written": out["written"]}


@mcp.tool(structured_output=True)
async def schema(ctx: Context) -> dict[str, Any]:
    """The graph's schema as the store describes itself: every label and relationship type with its
    properties, indexes and count. Read it before writing a statement for `cypher`."""
    live.called("schema", "schema()", live.caller(ctx))
    found = await store.call(schemas.schema)
    return {"nodes": found["nodes"], "relationships": found["relationships"]}


@mcp.tool(structured_output=True)
async def cypher(statement: Annotated[str, also("statement", "query", "cypher")], ctx: Context,
                 params: Annotated[dict[str, Any] | None, also("params", "parameters")] = None, limit: int = 50) -> dict[str, Any]:
    """Runs one read-only Cypher statement on the graph and returns its rows. A statement that would
    write or change the schema is refused before it runs, and one that takes longer than two seconds
    is stopped. Rows are cut at `limit` (200 at most). Prefix with EXPLAIN or PROFILE for the plan."""
    shown = " ".join(statement.split())
    live.called("cypher", f"cypher({json.dumps(shown[:120] + ('…' if len(shown) > 120 else ''), ensure_ascii=False)})", live.caller(ctx))
    return await store.call(query.read, statement, params, limit)


@mcp.custom_route("/events", methods=["GET"])
async def events(request: Request) -> EventSourceResponse:
    """Agents' calls, to an open page, as they happen."""
    return EventSourceResponse(live.events())


def from_own_page(request: Request) -> bool:
    """Whether a request that changes something comes from Segue's own page on this machine:
    another site open in the same browser must not be able to write likes or shows."""
    host = request.headers.get("host", "")
    if urlsplit(f"//{host}").hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    return urlsplit(request.headers.get("origin", "")).netloc == host


@mcp.custom_route("/api/find", methods=["GET"])
async def api_find(request: Request) -> JSONResponse:
    q = request.query_params
    return JSONResponse(await store.call(search.find, q.get("q", ""), int(q.get("limit", 8))))


@mcp.custom_route("/api/route", methods=["GET"])
async def api_route(request: Request) -> JSONResponse:
    q = request.query_params
    playable = q.get("playable", "") in ("1", "true", "yes")
    via = "lines" if q.get("via") == "lines" else "index"
    return JSONResponse(await store.call(routes.route, q.get("from", ""), q.get("to", ""), playable, None, via))


_suggestions: tuple[str, list] | None = None  # the day they were chosen on, and the journeys


@mcp.custom_route("/api/suggest", methods=["GET"])
async def api_suggest(request: Request) -> JSONResponse:
    global _suggestions
    today = time.strftime("%Y-%m-%d", time.gmtime())
    # Chosen once a day and not once a start: a show that has left its station's archive takes its
    # journey with it, and a Segue that runs for weeks would go on offering it.
    if _suggestions is None or _suggestions[0] != today:
        _suggestions = (today, await store.call(suggest.suggestions))
    return JSONResponse({"journeys": _suggestions[1]})


@mcp.custom_route("/api/surprise", methods=["GET"])
async def api_surprise(request: Request) -> JSONResponse:
    playable = request.query_params.get("playable", "") in ("1", "true", "yes")
    return JSONResponse(await store.call(suggest.surprise, playable))


async def vector_of(text: str) -> list[float] | None:
    """The text as the embedding model sees it, worked out off the store's thread. None while the model
    is not loaded (a second or two after the start): the words are searched alone then.
    The page searches as one types, so a search never waits for the model."""
    if not embed.ready():
        embed.load_in_background()
        return None
    try:
        return await asyncio.to_thread(embed.query_vector, text)
    except Exception as error:  # whatever the model raises: the search goes on without it
        print(f"No embedding model, searching by words only: {type(error).__name__}: {error}", file=sys.stderr)
        return None


def wants_playable(request: Request) -> bool:
    return request.query_params.get("playable", "") in ("1", "true", "yes")


@mcp.custom_route("/api/schema", methods=["GET"])
async def api_schema(request: Request) -> JSONResponse:
    """The graph's schema as the store describes itself: labels, arrows, properties, indexes, counts."""
    return JSONResponse(await store.call(schemas.schema))


@mcp.custom_route("/api/line", methods=["GET"])
async def api_line(request: Request) -> JSONResponse:
    """A stretch of a show around its play of an artist: a show that crosses the route, to look at."""
    try:
        show = int(request.query_params.get("show", ""))
    except ValueError:
        return JSONResponse({"found": False, "reason": "no such show"}, status_code=400)
    return JSONResponse(await store.call(routes.line, show, request.query_params.get("artist", "")))


@mcp.custom_route("/api/ask/feel", methods=["GET"])
async def api_ask_feel(request: Request) -> JSONResponse:
    """Shows that fit a description, by meaning and by words."""
    text = request.query_params.get("q", "").strip()[:200]
    vector = await vector_of(text) if text else None
    answer = await store.call(ask.feel, text, vector, wants_playable(request))
    if text and vector is None:
        answer["modelPending"] = embed.pending()    # by words only for now: the page asks again
    return JSONResponse(answer)


@mcp.custom_route("/api/ask/like", methods=["GET"])
async def api_ask_like(request: Request) -> JSONResponse:
    """Shows like a show, by meaning and by shared moods and styles."""
    try:
        show = int(request.query_params.get("show", ""))
    except ValueError:
        return JSONResponse({"asked": False, "reason": "no such show"}, status_code=400)
    return JSONResponse(await store.call(ask.like, show))


@mcp.custom_route("/api/ask/next", methods=["GET"])
async def api_ask_next(request: Request) -> JSONResponse:
    """The artists played right after an artist."""
    return JSONResponse(await store.call(ask.next_after, request.query_params.get("artist", "")))


@mcp.custom_route("/api/ask/agreed", methods=["GET"])
async def api_ask_agreed(request: Request) -> JSONResponse:
    """The segues that two or more DJs played."""
    return JSONResponse(await store.call(ask.agreed))


@mcp.custom_route("/api/ask/between", methods=["GET"])
async def api_ask_between(request: Request) -> JSONResponse:
    """The artists that the shortest paths between the DJs' most-played artists pass most often."""
    return JSONResponse(await store.call(ask.between))


@mcp.custom_route("/api/ask/far", methods=["GET"])
async def api_ask_far(request: Request) -> JSONResponse:
    """How many excerpts away every other artist is from one."""
    return JSONResponse(await store.call(ask.far, request.query_params.get("artist", ""), wants_playable(request)))


@mcp.custom_route("/api/ask/likes", methods=["GET"])
async def api_ask_likes(request: Request) -> JSONResponse:
    """Where the likes lead: what DJs played next, and the shows that played the liked artists."""
    return JSONResponse(await store.call(likes.from_likes, wants_playable(request)))


@mcp.custom_route("/api/likes", methods=["GET"])
async def api_likes(request: Request) -> JSONResponse:
    """What the listener likes, and whether this Segue can write likes at all."""
    answer = await store.call(likes.likes)
    return JSONResponse(dict(answer, writable=store.writable, readOnly=store.read_only))


@mcp.custom_route("/api/like", methods=["POST"])
async def api_like(request: Request) -> JSONResponse:
    """The page likes a track, or takes a like back: {track, liked}."""
    if store.read_only:
        return JSONResponse({"ok": False, "reason": cannot_write()}, status_code=409)
    if not from_own_page(request):
        return JSONResponse({"ok": False}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("track"), str):
        return JSONResponse({"ok": False, "reason": "no track"}, status_code=400)
    if not await store.open():
        return JSONResponse({"ok": False, "reason": cannot_write()}, status_code=409)
    return JSONResponse(likes_changed(await store.call(likes.set_like, body["track"][:500], body.get("liked") is not False)))


@mcp.custom_route("/api/new", methods=["GET"])
async def api_new(request: Request) -> JSONResponse:
    """What KEXP has aired since the store was built, and which of it has been added."""
    return JSONResponse(dict(await aired_since(request.query_params.get("fresh") in ("1", "true")), readOnly=store.read_only))


async def body_of(request: Request) -> dict | None:
    """The JSON a request from Segue's own page carries, or None."""
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


@mcp.custom_route("/api/add", methods=["POST"])
async def api_add(request: Request) -> JSONResponse:
    """The page adds one of KEXP's new shows: {number, from}."""
    if store.read_only:
        return JSONResponse({"ok": False, "reason": cannot_write()}, status_code=409)
    if not from_own_page(request):
        return JSONResponse({"ok": False}, status_code=403)
    body = await body_of(request)
    if not body or not isinstance(body.get("number"), int):
        return JSONResponse({"ok": False, "reason": "no show"}, status_code=400)
    start = body.get("from") if isinstance(body.get("from"), str) else None
    return JSONResponse(await add_one(body["number"], start and start[:200]))


@mcp.custom_route("/api/added", methods=["GET"])
async def api_added(request: Request) -> JSONResponse:
    """One added show as the page draws it (`show`), with what the station answered when this Segue
    fetched it."""
    try:
        show = int(request.query_params.get("show", ""))
    except ValueError:
        return JSONResponse({"ok": False, "reason": "no such show"}, status_code=400)
    picture = await store.call(ingest.picture, show)
    if not picture:
        return JSONResponse({"ok": False, "reason": "no such show"}, status_code=404)
    ways = await store.call(ingest.ways_in, show, [request.query_params.get("from", "")[:200], *suggest.REFERENCE])
    return JSONResponse({"ok": True, "picture": picture, "scrape": _scrapes.get(str(show)), "ways": ways})


@mcp.custom_route("/api/remove-added", methods=["POST"])
async def api_remove_added(request: Request) -> JSONResponse:
    """The page takes every added show out again."""
    if store.read_only:
        return JSONResponse({"ok": False, "reason": cannot_write()}, status_code=409)
    if not from_own_page(request):
        return JSONResponse({"ok": False}, status_code=403)
    if not await store.open():
        return JSONResponse({"ok": False, "reason": cannot_write()}, status_code=409)
    out = await store.call(ingest.remove)
    if out["removed"]:
        graph_changed({"removed": [show["id"] for show in out["removed"]]})
    return JSONResponse(out)


@mcp.custom_route("/api/stream", methods=["GET"])
async def api_stream(request: Request) -> JSONResponse:
    """Where the page finds a show's audio at its station. `fresh=1` asks the station again."""
    q = request.query_params
    try:
        show = int(q.get("show", ""))
    except ValueError:
        return JSONResponse({"playable": False, "reason": "no such show"}, status_code=400)
    info = await store.call(stream.show_info, show, datetime.now(timezone.utc).isoformat())
    return JSONResponse(await stream.resolve(info, fresh=q.get("fresh") in ("1", "true")))


@mcp.custom_route("/api/stats", methods=["GET"])
async def api_stats(request: Request) -> JSONResponse:
    return JSONResponse(dict(await store.call(suggest.stats), agents=agents))


class Page(StaticFiles):
    """The page's files. The browser asks again each time, so a newer Segue is not shown an older page."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


DEFAULT_PORT = 8765
agents = True       # whether /mcp is served (not with --no-agents)


def is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        # As the server itself binds: a page that was still listening to a Segue stopped a moment ago
        # leaves its connection behind for a while, and that must not count as "in use".
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def choose_port(asked: int | None) -> int:
    """The port asked for, or the first free one from 8765 on. Exits with a plain message otherwise."""
    if asked is not None:
        if not is_free(asked):
            sys.exit(f"Port {asked} is in use, perhaps by another Segue. Leave out --port to take a free one.")
        return asked
    port = next((p for p in range(DEFAULT_PORT, DEFAULT_PORT + 20) if is_free(p)), None)
    if port is None:
        sys.exit(f"No free port from {DEFAULT_PORT} to {DEFAULT_PORT + 19}. Pass one with --port.")
    if port != DEFAULT_PORT:
        print(f"Port {DEFAULT_PORT} is in use, taking {port}.")
    return port


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--port", type=int, help=f"default: {DEFAULT_PORT}, or the next free port after it")
    parser.add_argument("--no-browser", action="store_true", help="do not open the page in a browser")
    parser.add_argument("--store", type=Path, metavar="PATH",
                        help=f"the working copy that likes are written to (default: {store.working.relative_to(ROOT)}, "
                             f"made from {STORE.relative_to(ROOT)} on the first start)")
    parser.add_argument("--read-only", action="store_true",
                        help="open the published store itself and write nothing: for a Segue many people open")
    parser.add_argument("--no-agents", action="store_true", help="do not serve /mcp")
    parser.add_argument("--host", default="127.0.0.1", metavar="ADDRESS",
                        help="the address to listen on (default: 127.0.0.1, this machine only)")
    args = parser.parse_args()
    if not STORE.exists():
        sys.exit(f"{STORE} is missing. Build it with: uv run python -m segue.load")
    if args.store:
        store.working = args.store.resolve()
    store.read_only = args.read_only
    global agents
    agents = not args.no_agents

    port = choose_port(args.port)
    app = mcp.streamable_http_app(stateless_http=True)
    if not agents:
        app.router.routes[:] = [route for route in app.router.routes if getattr(route, "path", "") != "/mcp"]
    app.routes.append(Mount("/", Page(directory=ROOT / "web", html=True)))
    url = f"http://127.0.0.1:{port}"
    live.address = url
    # Every request to a station or to Hugging Face would be a line in the terminal otherwise.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(f"Segue: {url} (page)" + (f", {url}/mcp (agents)" if agents else "")
          + (", read-only" if store.read_only else ""), flush=True)
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, [url]).start()
    # The embedding model takes a second or two to load, from data/model. That happens in the background
    # from now on; until then descriptions are searched by words. Only a checkout without those files
    # fetches the model (64 MB).
    if not embed.is_here():
        print("data/model is incomplete: fetching the embedding model (64 MB, once) in the background.", flush=True)
    embed.load_in_background()
    # One process and one worker: the store allows a single owner.
    try:
        uvicorn.run(app, host=args.host, port=port, log_level="warning", timeout_graceful_shutdown=2)
    finally:
        store.close()       # every like is on disk already; this leaves the file checkpointed


if __name__ == "__main__":
    main()
