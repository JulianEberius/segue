"""What FM4 (Vienna) has aired, from ORF's own API, as records in the curator's shape.

    uv run python -m segue.fm4                   # the broadcasts FM4 still has, oldest first
    uv run python -m segue.fm4 4SL/20261125      # one broadcast's record, by its locator

Ported from the ORF source of Wren, the author's radio-archive player, whose curator made the
records the store was built from. Two addresses, no key:

    audioapi.orf.at/fm4/api/json/4.0/broadcasts/<day>               a day's broadcasts
    audioapi.orf.at/fm4/api/json/4.0/broadcast/<programme>/<day>    one broadcast: its songs with
                                                                    air times, and its recording

The week's list (`current/broadcasts`) shows 8 days, but a day can be asked for by its date for 30
days back: on 2026-12-06 the 6th of November answered and its recording played, the 5th said 410.

A show's id is the one Wren gives it, so a show fetched here and the same show in the curator's
records are one show. What the curator adds with a language model (summary, moods, styles, energy)
is not here. Only broadcasts with one recording and at least five listed songs are shows: talk
programmes and unlisted DJ mixes are left out, as in Wren.
"""

import asyncio
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone

import httpx

from .kexp import client, stable_id, utc

API = "https://audioapi.orf.at/fm4/api/json/4.0"
KEPT_DAYS = 30
FEWEST_TRACKS = 5
# The archive is a public service: a few requests at a time.
AT_ONCE = 4

_TAG = re.compile(r"<[^>]+>")
_BREAK = re.compile(r"<\s*(br\s*/?|/p|/div|/li)\s*>", re.IGNORECASE)


def show_id(locator: str) -> int:
    return stable_id("fm4", locator)


def plain(text: str | None) -> str:
    """Text without its HTML, as Wren's HTMLText.plain makes it."""
    text = _TAG.sub("", _BREAK.sub("\n", text or ""))
    lines = [" ".join(line.split()) for line in html.unescape(text).split("\n")]
    return "\n".join(line for line in lines if line)


def _picture(images: list | None, width: int) -> str | None:
    """The smallest version at least `width` wide, or the largest there is."""
    versions = sorted(((images or [{}])[0].get("versions") or []), key=lambda v: v.get("width") or 0)
    wide = [v for v in versions if (v.get("width") or 0) >= width]
    return (wide[0] if wide else versions[-1])["path"] if versions else None


def _moment(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


async def day(http: httpx.AsyncClient, date: str) -> list[dict]:
    """The finished, replayable broadcasts of a day (YYYYMMDD), as {locator, title, airedAt}."""
    answer = await http.get(f"{API}/broadcasts/{date}")
    if answer.status_code in (404, 410):
        return []
    answer.raise_for_status()
    out = []
    for entry in answer.json():
        if entry.get("state") != "C" or entry.get("isOnDemand") is False:
            continue
        out.append({"locator": "/".join(entry["href"].rstrip("/").split("/")[-2:]),
                    "title": (entry.get("title") or "FM4").strip(),
                    "airedAt": utc(_moment(entry.get("niceTime") or entry["start"]))})
    return out


async def listing(http: httpx.AsyncClient, days: int = KEPT_DAYS, now: datetime | None = None) -> list[dict]:
    """The broadcasts of the last `days` days that FM4 still has, oldest first. The list does not
    say which of them have a tracklist."""
    today = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=1)))  # Vienna, near enough
    dates = [(today - timedelta(days=back)).strftime("%Y%m%d") for back in range(days, -1, -1)]
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(date):
        async with gate:
            return await day(http, date)

    found = [entry for entries in await asyncio.gather(*(one(date) for date in dates)) for entry in entries]
    return sorted(found, key=lambda entry: (entry["airedAt"], entry["locator"]))


def record(broadcast: dict, locator: str) -> dict | None:
    """A broadcast as a record in the curator's shape, or None if it is not a music show with one
    recording."""
    streams = broadcast.get("streams") or []
    if len(streams) != 1 or not streams[0].get("loopStreamId"):
        return None
    recording = streams[0]
    tracks = []
    for item in broadcast.get("items") or []:
        title = (item.get("title") or "").strip()
        if item.get("type") != "M" or item.get("start") is None or not title:
            continue
        start = item["start"]
        tracks.append({"artist": (item.get("interpreter") or "").strip(), "title": title,
                       "timecode": int(max(0, (start - recording["start"]) / 1000)),
                       "duration": int(max(0, ((item.get("end") or start) - start) / 1000)),
                       "artworkURL": _picture(item.get("images"), 600)})
    if len(tracks) < FEWEST_TRACKS:
        return None
    title = (broadcast.get("title") or "FM4").strip()
    text = "\n\n".join(part for part in (plain(broadcast.get("subtitle")), plain(broadcast.get("description"))) if part)
    host = plain(broadcast.get("moderator"))
    return {
        "source": "fm4", "showID": show_id(locator), "locator": locator,
        "title": title, "programme": "FM4", "series": title, "hosts": [host] if host else [],
        "airedAt": utc(_moment(broadcast.get("niceTime") or broadcast["start"])),
        "description": text or None,
        "imageURL": _picture(broadcast.get("images"), 875), "webURL": broadcast.get("url") or "https://fm4.orf.at",
        "streamStart": 0, "streamDuration": int((recording["end"] - recording["start"]) / 1000),
        "tracks": tracks,
    }


async def show(http: httpx.AsyncClient, locator: str) -> dict | None:
    """One broadcast's record; None if FM4 no longer has it or it is not a music show."""
    answer = await http.get(f"{API}/broadcast/{locator}")
    if answer.status_code in (404, 410):
        return None
    answer.raise_for_status()
    return record(answer.json(), locator)


def main():
    async def run():
        async with client() as http:
            if len(sys.argv) > 1:
                return await show(http, sys.argv[1])
            return await listing(http)

    print(json.dumps(asyncio.run(run()), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
