"""Where a show's audio is, at its station.

Segue plays nothing itself and keeps no audio: the page points an audio element at the station's own
file. This module only looks up where that file is, in the way each station's archive wants it.
Bandcamp's lookup cannot be done from a page (no CORS), so all of them are done here: one code path,
one cache, one polite client.

    uv run python -m segue.stream 686        # a show id
"""

import asyncio
import html
import json
import re
import sys
import time

import httpx

from .route import PLAYABLE, rows

AGENT = "Segue/0.1 (plays radio archives from the stations' own servers)"

# KEXP's archive audio runs behind the times in its playlist: 17 to 33 s on five songs, so a jump
# lands 15 s later than the playlist says, before the song and not inside it.
LEAD = {"kexp": 15}

# Bandcamp's file addresses are signed for 24 hours; the others carry no token and are kept until they fail.
KEEP_SECONDS = {"bandcamp": 12 * 3600}

# Bandcamp's link to a show's file is a redirect that can take 10 to 20 s to answer.
SLOW_REDIRECT_SECONDS = 45

_found: dict[int, tuple[float, dict]] = {}
_asking: dict[int, asyncio.Task] = {}  # lookups under way, so a show is asked for once at a time


class Gone(Exception):
    """The station no longer has the show's audio, or never published it in a form we can use."""


def show_info(db, show: int, now: str) -> dict | None:
    """What the lookup needs to know about a show, from the store."""
    found = rows(db, f"""
        MATCH (s:Show {{id: $id}})
        RETURN s.id AS id, s.station AS station, s.locator AS locator, toString(s.airedAt) AS airedAt,
               s.title AS title, s.hasTrackTimes AS hasTrackTimes, {PLAYABLE.format(k="")} AS playable""",
                 {"id": show, "now": now})
    return found[0] if found else None


async def _kexp(client: httpx.AsyncClient, show: dict) -> str:
    answer = await client.get("https://api.kexp.org/get_streaming_url/",
                              params={"bitrate": 128, "timestamp": show["airedAt"], "location": 1})
    answer.raise_for_status()
    url = answer.json().get("sg-url")
    if not url:
        raise Gone("KEXP keeps a show for two weeks, and this one is older")
    return url


async def _fm4(client: httpx.AsyncClient, show: dict) -> str:
    answer = await client.get(f"https://audioapi.orf.at/fm4/api/json/4.0/broadcast/{show['locator']}")
    if answer.status_code in (404, 410):
        raise Gone("FM4 no longer has this broadcast")
    answer.raise_for_status()
    streams = answer.json().get("streams") or []
    if not streams:
        raise Gone("FM4 lists no recording for this broadcast")
    return f"https://loopstream01.apa.at/?channel=fm4&id={streams[0]['loopStreamId']}"


async def _bandcamp(client: httpx.AsyncClient, show: dict) -> str:
    answer = await client.get(f"https://bandcamp.com{show['locator']}")
    if answer.status_code == 404:
        raise Gone("Bandcamp no longer has this show")
    answer.raise_for_status()
    blob = re.search(r'data-blob="([^"]+)"', answer.text)
    try:
        link = json.loads(html.unescape(blob.group(1)))["appData"]["show"]["compiledTrack"]["streamUrl"]
    except (AttributeError, KeyError, TypeError, ValueError):
        # A redesign, or the page that asks scripts to prove they are a browser.
        raise Gone("Bandcamp's page for this show could not be read") from None
    # The link redirects to the file on Bandcamp's CDN, and the redirect is the slow part: 10 to 20 s
    # on 2026-12-04, where the CDN took 0.05 s. A browser pays that at the start and at every jump
    # in the file, so the wait is taken once, here, and the page gets the file's own address.
    answer = await client.get(link, follow_redirects=False, timeout=SLOW_REDIRECT_SECONDS)
    if answer.status_code == 404:
        raise Gone("Bandcamp no longer has this show's file")
    file = answer.headers.get("location")
    if not answer.is_redirect or not file:
        answer.raise_for_status()
        raise Gone("Bandcamp's link to this show's file led nowhere")
    return file


RECIPES = {"kexp": _kexp, "fm4": _fm4, "bandcamp": _bandcamp}


async def resolve(show: dict | None, fresh: bool = False) -> dict:
    """The address of a show's audio file, for the page to play, or why there is none.
    `fresh` asks the station again; the page does that once when a link has stopped working."""
    if show is None:
        return {"playable": False, "reason": "no such show"}
    out = {"show": str(show["id"]), "station": show["station"], "lead": LEAD.get(show["station"], 0)}
    if not show["hasTrackTimes"]:
        return dict(out, playable=False, reason="the station published no track times for this show")
    kept = _found.get(show["id"])
    if kept and not fresh and time.time() - kept[0] < KEEP_SECONDS.get(show["station"], 24 * 3600):
        return kept[1]
    recipe = RECIPES.get(show["station"])
    if recipe is None:
        return dict(out, playable=False, reason=f"no way known to play {show['station']}")
    asking = _asking.get(show["id"])
    if asking is None:  # otherwise someone is asking the station already, and its answer serves both
        asking = _asking[show["id"]] = asyncio.ensure_future(_ask(recipe, show, out))
        asking.add_done_callback(lambda _: _asking.pop(show["id"], None))
    return await asyncio.shield(asking)


async def _ask(recipe, show: dict, out: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers={"User-Agent": AGENT}) as client:
            answer = dict(out, playable=True, url=await recipe(client, show))
    except Gone as gone:
        answer = dict(out, playable=False, reason=str(gone))
    except httpx.HTTPError as error:
        # Not kept: the station may answer the next time.
        return dict(out, playable=False, reason=f"the station did not answer ({type(error).__name__})")
    _found[show["id"]] = (time.time(), answer)
    return answer


def main():
    from datetime import datetime, timezone

    import relate

    db = relate.connect("data/wren.rl", read_only=True)
    info = show_info(db, int(sys.argv[1]), datetime.now(timezone.utc).isoformat())
    print(json.dumps(asyncio.run(resolve(info)), indent=2))


if __name__ == "__main__":
    main()
