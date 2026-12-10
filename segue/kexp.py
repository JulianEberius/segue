"""What KEXP (Seattle) has aired, from the station's own API, as records in the curator's shape.

    uv run python -m segue.kexp                  # the shows since the store's latest KEXP show
    uv run python -m segue.kexp 68474            # one show's record, by KEXP's number for it

Ported from the KEXP source of Wren, the author's radio-archive player, whose curator made the
records the store was built from. Three addresses, no key:

    api.kexp.org/v2/shows/?start_time_after=       the shows, newest first
    api.kexp.org/v2/plays/?show_ids=               what a show played, with air times
    api.kexp.org/get_streaming_url/?timestamp=     the archive file that covers a moment, and how
                                                   many seconds into the file that moment is

A show's id is the one Wren gives it, so a show added here and the same show in a later rebuild
from the curator's records are one show. What the curator adds with a language model (summary,
moods, styles, energy) and from MusicBrainz (country, tags, the genre mix) is not here: a record
from this module has the station's own words and the plays.
"""

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone

import httpx

from .stream import AGENT

API = "https://api.kexp.org"
# The archive lags the broadcast: a show can be replayed about three hours after it started.
LAG = timedelta(hours=3)
# A list of shows is asked for again after this long.
KEEP_SECONDS = 120
FEWEST_PLAYS = 3

_listings: dict[str, tuple[float, list[dict]]] = {}


def stable_id(source: str, key: str) -> int:
    """Wren's `StableID.make`: a 62-bit FNV-1a hash of the key within its source."""
    value = 0xCBF29CE484222325
    for byte in f"{source}\x1f{key}".encode():
        value = ((value ^ byte) * 0x100000001B3) % (1 << 64)
    return (value & 0x3FFFFFFFFFFFFFFF) | 0x4000000000000000


def show_id(number: int | str) -> int:
    return stable_id("kexp", f"show/{number}")


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def utc(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": AGENT}, timeout=20, follow_redirects=True)


def card(show: dict) -> dict:
    """A show of the station's list, as the page and agents are told about it."""
    hosts = show.get("host_names") or []
    programme = show.get("program_name") or "KEXP"
    return {
        "number": show["id"],
        "id": show_id(show["id"]),
        "airedAt": utc(moment(show["start_time"])),
        "title": f"{programme} with {' & '.join(hosts)}" if hosts else programme,
        "programme": programme,
        "hosts": hosts,
        "tags": [tag.strip() for tag in (show.get("program_tags") or "").split(",") if tag.strip()],
        "tagline": (show.get("tagline") or "").strip() or None,
        "imageURL": show.get("image_uri") or show.get("program_image_uri") or None,
    }


async def listing(http: httpx.AsyncClient, since: str, fresh: bool = False) -> list[dict]:
    """The shows that started at `since` or later, oldest first, each with when it ended (the start
    of the next one; None for the one on air)."""
    import time

    kept = _listings.get(since)
    if kept and not fresh and time.time() - kept[0] < KEEP_SECONDS:
        return kept[1]
    found, url, params = [], f"{API}/v2/shows/", {"start_time_after": since, "limit": 200}
    while url and len(found) < 1000:
        answer = await http.get(url, params=params)
        answer.raise_for_status()
        page = answer.json()
        found.extend(page.get("results") or [])
        url, params = page.get("next"), None
    cards = sorted((card(show) for show in found), key=lambda c: (c["airedAt"], c["number"]))
    for one in cards:
        later = [other["airedAt"] for other in cards if other["airedAt"] > one["airedAt"]]
        one["endedAt"] = later[0] if later else None
    _listings[since] = (time.time(), cards)
    return cards


def state(one: dict, now: datetime) -> str:
    """Where a listed show stands: still "on air", "too recent" for the archive, or "new"."""
    if one["endedAt"] is None:
        return "on air"
    if now - moment(one["airedAt"]) < LAG:
        return "too recent"
    return "new"


def _file_start(url: str | None) -> datetime | None:
    """Archive files are named by their start in Seattle's time: 20261202065008-4-1950-….mp3. Two of
    them are only ever subtracted from one another here, so the zone does not matter (but a file
    that spans a clock change would come out an hour off)."""
    stamp = (url or "").rsplit("/", 1)[-1][:14]
    return datetime.strptime(stamp, "%Y%m%d%H%M%S") if len(stamp) == 14 and stamp.isdigit() else None


async def show(http: httpx.AsyncClient, number: int | str) -> dict:
    """One show: `record` in the curator's shape (what segue.load.show_record takes), and `scrape`,
    what the station answered and what became of each row."""
    answer = await http.get(f"{API}/v2/shows/{int(number)}/")
    if answer.status_code == 404:
        raise LookupError(f"KEXP has no show {number}")
    answer.raise_for_status()
    listed = answer.json()
    about, start = card(listed), moment(listed["start_time"])

    answer = await http.get(f"{API}/get_streaming_url/", params={"bitrate": 128, "timestamp": utc(start), "location": 1})
    answer.raise_for_status()
    archive = answer.json()
    file, offset = archive.get("sg-url"), float(archive.get("sg-offset") or 0)

    answer = await http.get(f"{API}/v2/plays/", params={"show_ids": int(number), "limit": 300})
    answer.raise_for_status()
    played = sorted(answer.json().get("results") or [], key=lambda play: play["airdate"])

    rows, tracks = [], []
    for play in played:
        at = moment(play["airdate"])
        row = {"at": utc(at), "type": play.get("play_type"), "artist": play.get("artist"), "title": play.get("song"),
               "album": play.get("album"), "labels": play.get("labels") or [], "released": play.get("release_date"),
               "kept": False, "why": None, "timecode": None}
        rows.append(row)
        if play.get("play_type") != "trackplay":
            row["why"] = "an air break, not a track"
            continue
        if not play.get("song") or not play.get("artist"):
            row["why"] = "no artist or no title"
            continue
        ids = play.get("artist_ids") or []
        tracks.append({"artist": play["artist"], "title": play["song"], "album": play.get("album") or None,
                       "timecode": int((at - start).total_seconds() + offset), "duration": 0,
                       "artworkURL": play.get("image_uri") or play.get("thumbnail_uri") or None,
                       "mbid": ids[0] if len(ids) == 1 else None, "_row": row})
    tracks.sort(key=lambda track: track["timecode"])
    # The next file's name tells when this one ends. Files and shows do not line up exactly: a show
    # that runs past the end of its file loses its last minutes, and the songs in them.
    first, following = _file_start(file), _file_start(archive.get("sg-url-next"))
    length = (following - first).total_seconds() if first and following else None
    if not length or length <= offset:
        length = tracks[-1]["timecode"] + 420 if tracks else offset + 7200
    kept = []
    for track in tracks:
        row = track.pop("_row")
        if file and not (offset <= track["timecode"] < length - 5):
            row["why"] = "outside the show's archive file"
            continue
        if not file:
            track["timecode"] = 0
        # the time is what tells the page which play a row became
        row["kept"], row["timecode"] = True, track["timecode"]
        kept.append(track)

    record = {
        "source": "kexp", "showID": about["id"], "locator": str(listed["id"]),
        "title": about["title"], "programme": f"KEXP · {about['programme']}", "series": about["programme"],
        "hosts": about["hosts"], "airedAt": about["airedAt"], "description": about["tagline"],
        "imageURL": about["imageURL"], "webURL": "https://www.kexp.org/archive/",
        "streamStart": int(offset) if file else None, "streamDuration": int(length) if file else None,
        "tracks": kept,
        "stationTags": about["tags"],
    }
    return {"record": record, "scrape": {
        "asked": [f"{API}/v2/shows/{int(number)}/", f"{API}/get_streaming_url/?timestamp={utc(start)}",
                  f"{API}/v2/plays/?show_ids={int(number)}"],
        "show": {key: listed.get(key) for key in ("id", "program_name", "program_tags", "host_names", "tagline", "start_time")},
        "archive": {"file": file, "offset": offset, "next": archive.get("sg-url-next")},
        "rows": rows,
    }}


def main():
    import relate

    async def run():
        async with client() as http:
            if len(sys.argv) > 1:
                return (await show(http, sys.argv[1]))["record"]
            db = relate.connect("data/wren.rl", read_only=True)
            since = list(db.execute("MATCH (s:Show {station: 'kexp'}) RETURN toString(max(s.airedAt)) AS at"))[0]["at"]
            now = datetime.now(timezone.utc)
            # the station's list starts with the store's latest show itself
            return [dict(one, state=state(one, now)) for one in await listing(http, since) if one["airedAt"] > since]

    print(json.dumps(asyncio.run(run()), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
