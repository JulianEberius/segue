"""Brings the records up to date with what KEXP and FM4 still keep, so that the store can be rebuilt
with shows that play on the day it is used.

    uv run python -m segue.refresh              # all three steps below
    uv run python -m segue.refresh fetch        # only ask the stations
    uv run python -m segue.refresh artists      # only ask MusicBrainz about new artists (slow, resumable)
    uv run python -m segue.refresh derive       # only work out tags, countries and the genre mix
    uv run python -m segue.refresh profiles     # only ask the model for summaries, moods, styles, energy
    uv run python -m segue.load                 # then rebuild data/wren.rl

KEXP keeps a show's audio for 14 days and FM4 for 30, so the shows of the 2 December
snapshot run out while the store is in use. This asks both stations for every finished show they
still have, and writes the ones the records lack into `data/raw/profiles/`, in the curator's shape and
under the curator's ids (segue/kexp.py, segue/fm4.py). Records the curator made are never touched.

What the curator adds from MusicBrainz is added here the same way (a port of Wren's `MusicBrainz` and
`Profile.genreMix`): each new artist is looked up once, at one request every 1.5 seconds, and kept in
`data/raw/artists-segue.json` next to the curator's `artists.json`. What the curator adds with a
language model (summary, moods, styles, energy) is asked for with the curator's own prompt and model,
through OpenRouter, when there is a key (OPENROUTER_API_KEY, or the file `openrouter.key`); without
one a record has none. Every record from here says `"fetchedBy": "segue.refresh"`.
"""

import asyncio
import glob
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import httpx

from . import fm4, kexp
from .names import NOT_AN_ARTIST, artist_key, normalized, primary_name

RAW = "data/raw"
BY = "segue.refresh"
KEXP_KEPT_DAYS = 14
# As Wren's stations do: fewer listed songs than this is not a music show.
FEWEST_TRACKS = 5
MUSICBRAINZ = "https://musicbrainz.org/ws/2/artist/"
PACE_SECONDS = 1.5

# Wren's `Genre`, in its order (ties go to the earlier one), with the words that suggest each.
CUES = {
    "eclectic": ["eclectic", "freeform", "variety", "mixed", "various"],
    "electronic": ["electronic", "electronica", "techno", "house", "trance", "dance", "edm", "drum and bass", "dnb",
                   "jungle", "idm", "synth", "dubstep", "breakbeat", "garage", "club", "disco"],
    "ambient": ["ambient", "chill", "chillout", "downtempo", "lounge", "drone", "sleep", "relax", "lofi", "lo-fi",
                "new age", "meditation"],
    "hipHop": ["hip hop", "hip-hop", "hiphop", "rap", "trap", "beats", "grime"],
    "indie": ["indie", "rock", "alternative", "punk", "shoegaze", "post-punk", "garage rock", "grunge", "emo",
              "new wave", "psychedelic"],
    "metal": ["metal", "hardcore", "doom", "thrash", "grindcore", "sludge"],
    "jazz": ["jazz", "bebop", "swing", "fusion", "bossa"],
    "soul": ["soul", "funk", "r&b", "rnb", "motown", "gospel", "blues"],
    "global": ["world", "global", "africa", "afro", "latin", "salsa", "cumbia", "arabic", "indian", "bollywood",
               "celtic", "balkan", "brazil", "reggaeton", "k-pop", "j-pop"],
    "pop": ["pop", "top 40", "hits", "charts", "80s", "90s", "oldies"],
    "folk": ["folk", "americana", "country", "bluegrass", "singer-songwriter", "acoustic", "roots"],
    "reggae": ["reggae", "dub", "ska", "dancehall"],
    "classical": ["classical", "opera", "baroque", "orchestral", "symphony", "piano", "choral", "early music"],
    "experimental": ["experimental", "avant", "noise", "industrial", "sound art", "improv", "glitch"],
    "soundtracks": ["soundtrack", "score", "film", "game", "video game", "chiptune", "anime", "covers"],
    "talk": ["talk", "news", "spoken", "comedy", "podcast", "sport", "public radio", "information"],
}

# FM4's regular programmes (Wren's ORFSource); anything else is guessed from its title.
FM4_GENRES = [
    ("heartbeat", ["indie"]), ("best indie", ["indie"]), ("best rock", ["indie", "metal"]), ("house of pain", ["metal"]),
    ("soundpark", ["indie", "pop"]), ("pop shop", ["pop"]), ("charts", ["pop"]), ("hotlist", ["pop"]), ("hiphop", ["hipHop"]),
    ("tribe vibes", ["hipHop"]), ("ponyhof", ["hipHop", "pop"]), ("sunny side up", ["soul"]), ("swound sound", ["electronic"]),
    ("la boum", ["electronic"]), ("unlimited", ["electronic"]), ("digital konfusion", ["electronic", "hipHop"]),
    ("liquid radio", ["ambient"]), ("sleepless", ["eclectic"]), ("zimmerservice", ["eclectic"]), ("im sumpf", ["experimental"]),
    ("graue lagune", ["experimental"]), ("worldwide", ["jazz", "global"]), ("morning show", ["indie", "talk"]),
    ("homebase", ["indie", "talk"]),
]


def guess(text: str, limit: int = 2) -> list[str]:
    """The genres a text hints at, best match first; longer cues count more."""
    padded = " " + "".join(c if c.isalnum() or c in "&-" else " " for c in text.lower()) + " "
    scores = [(genre, sum(len(cue) for cue in cues if f" {cue} " in padded)) for genre, cues in CUES.items()]
    return [genre for genre, score in sorted((s for s in scores if s[1] > 0), key=lambda s: -s[1])[:limit]]


def station_genres(record: dict) -> list[str]:
    """What the station says a show is, where its tracks' tags cannot tell."""
    if record["source"] == "fm4":
        title = record["title"].lower()
        for name, genres in FM4_GENRES:
            if name in title:
                return genres
        return guess(record["title"]) or ["indie"]
    return guess(" , ".join(record.get("stationTags") or []))


def genre_mix(tracks: list[dict], fallback: list[str]) -> list[dict]:
    """Each track counts once: fully for the genre its artist's tags fit best, or 0.7 and 0.3 when
    they suggest two (`allTags`: all eight the cache has; a record's track carries six). With fewer than a quarter of the tracks tagged, the station's genres stand in."""
    weights, tagged = {}, 0
    for track in tracks:
        found = guess(" , ".join(track.get("allTags") or track.get("tags") or []))
        if not found:
            continue
        tagged += 1
        for genre, weight in zip(found, (0.7, 0.3) if len(found) > 1 else (1,)):
            weights[genre] = weights.get(genre, 0) + weight
    if not tracks or tagged < len(tracks) / 4:
        return [{"genre": genre, "share": 1 / len(fallback)} for genre in fallback]
    total = sum(weights.values())
    mix = [{"genre": genre, "share": int(weight / total * 100 + 0.5) / 100} for genre, weight in weights.items()]
    return sorted((g for g in mix if g["share"] >= 0.05), key=lambda g: (-g["share"], g["genre"]))


# Names, as Wren's TrackMatcher compares them.

_CREDITS = re.compile(r"\s*(?:,|&|\+|/|\s(?:x|and|with|vs\.?|feat\.?|ft\.?|featuring)\s)\s*")


def _credits(text: str) -> list[str]:
    folded = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()
    return [n for n in (normalized(part) for part in _CREDITS.split(folded)) if n]


def same_artist(wanted: str, found: str) -> bool:
    credited, listed = wanted, found
    wanted, found = normalized(wanted), normalized(found)
    if not wanted or not found:
        return False
    if wanted.removeprefix("the ") == found.removeprefix("the "):
        return True
    fillers = {"the", "and", "of"}
    a, b = set(wanted.split()) - fillers, set(found.split()) - fillers
    if (len(a) >= 2 and a <= b) or (len(b) >= 2 and b <= a):
        return True
    theirs = set(_credits(listed))
    return any(c in theirs and (len(c) >= 5 or " " in c) for c in _credits(credited))


def _facts(artist: dict) -> dict:
    tags = sorted(artist.get("tags") or [], key=lambda tag: -(tag.get("count") or 0))[:8]
    facts = {"mbid": artist["id"], "name": artist["name"], "tags": [tag["name"] for tag in tags]}
    if artist.get("country"):
        facts["country"] = artist["country"]
    return facts


class MusicBrainz:
    """One request every 1.5 seconds. A 503 means too fast, or that the search is shedding load
    (it did for minutes at a time on 2026-12-06), and is waited out."""

    def __init__(self, http: httpx.AsyncClient):
        self.http, self.next = http, 0.0

    async def _get(self, url: str, params: dict) -> httpx.Response:
        for pause in (0, 3, 10, 30, 60, 120):
            await asyncio.sleep(pause + max(0.0, self.next - time.monotonic()))
            self.next = time.monotonic() + PACE_SECONDS
            answer = await self.http.get(url, params=params)
            if answer.status_code != 503:
                break
        return answer

    async def by_id(self, mbid: str) -> dict | None:
        """An artist the station named by its MusicBrainz id."""
        answer = await self._get(f"{MUSICBRAINZ}{mbid}", {"inc": "tags", "fmt": "json"})
        if answer.status_code in (400, 404):
            return None
        answer.raise_for_status()
        return _facts(answer.json())

    async def by_name(self, credit: str) -> dict | None:
        """The artist credited first, or None without a confident match (Wren's rule: score of 90
        or more, and the same name)."""
        name = primary_name(credit)
        if not name:
            return None
        quoted = name.replace("\\", "\\\\").replace('"', '\\"')
        answer = await self._get(MUSICBRAINZ, {"query": f'artist:"{quoted}"', "fmt": "json", "limit": 5})
        answer.raise_for_status()
        for artist in answer.json().get("artists") or []:
            if (artist.get("score") or 0) >= 90 and same_artist(name, artist["name"]):
                return _facts(artist)
        return None


# The records.

def path_of(raw: str, id: int) -> str:
    return os.path.join(raw, "profiles", f"show-{id}.json")


def mine(raw: str) -> list[tuple[str, dict]]:
    """The records this module wrote, with their paths."""
    out = []
    for path in sorted(glob.glob(os.path.join(raw, "profiles", "show-*.json"))):
        record = json.load(open(path))
        if record.get("fetchedBy") == BY:
            out.append((path, record))
    return out


def write(path: str, data) -> None:
    with open(path + ".part", "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False, sort_keys=True)
    os.replace(path + ".part", path)


def read_facts(raw: str) -> tuple[dict, dict]:
    """The curator's artist cache, and this module's."""
    own = os.path.join(raw, "artists-segue.json")
    return json.load(open(os.path.join(raw, "artists.json"))), json.load(open(own)) if os.path.exists(own) else {}


async def fetch(raw: str, now: datetime | None = None) -> dict:
    """Writes a record for every finished show KEXP and FM4 still have and the records lack."""
    now = now or datetime.now(timezone.utc)
    at = kexp.utc(now)
    counts = {"kexp": {"listed": 0, "there": 0, "written": 0, "not a music show": 0},
              "fm4": {"listed": 0, "there": 0, "written": 0, "not a music show": 0}}
    gate = asyncio.Semaphore(fm4.AT_ONCE)

    def keep(record: dict | None, station: str) -> None:
        if record is None or len(record["tracks"]) < FEWEST_TRACKS:
            counts[station]["not a music show"] += 1
            return
        write(path_of(raw, record["showID"]), dict(record, fetchedBy=BY, fetchedAt=at))
        counts[station]["written"] += 1

    async with kexp.client() as http:
        async def one_fm4(entry):
            async with gate:
                keep(await fm4.show(http, entry["locator"]), "fm4")

        async def one_kexp(one):
            async with gate:
                keep((await kexp.show(http, one["number"]))["record"], "kexp")

        work = []
        for entry in await fm4.listing(http, now=now):
            counts["fm4"]["listed"] += 1
            if os.path.exists(path_of(raw, fm4.show_id(entry["locator"]))):
                counts["fm4"]["there"] += 1
            else:
                work.append(one_fm4(entry))
        since = kexp.utc(now - timedelta(days=KEXP_KEPT_DAYS))
        for one in await kexp.listing(http, since, fresh=True):
            if kexp.state(one, now) != "new":
                continue
            counts["kexp"]["listed"] += 1
            if os.path.exists(path_of(raw, one["id"])):
                counts["kexp"]["there"] += 1
            else:
                work.append(one_kexp(one))
        await asyncio.gather(*work)
    return counts


async def artists(raw: str) -> dict:
    """Asks MusicBrainz about every artist of the new records that neither cache knows. An artist it
    does not know is kept too, without facts, so that it is asked about once."""
    curators, own = read_facts(raw)
    wanted = {}
    for _, record in mine(raw):
        for track in record["tracks"]:
            key = artist_key(track["artist"])
            if key in NOT_AN_ARTIST or key in curators or key in own:
                continue
            had = wanted.get(key)
            if had is None or (track.get("mbid") and not had.get("mbid")):
                wanted[key] = track
    counts = {"asked": 0, "known": 0, "unknown": 0, "failed": 0, "left": len(wanted)}
    path = os.path.join(raw, "artists-segue.json")
    async with kexp.client() as http:
        brainz = MusicBrainz(http)
        try:
            for key, track in wanted.items():
                try:
                    facts = await brainz.by_id(track["mbid"]) if track.get("mbid") else None
                    facts = facts or await brainz.by_name(track["artist"])
                except httpx.HTTPError:
                    counts["failed"] += 1    # not kept: the next run asks again
                    continue
                own[key] = dict({"facts": facts} if facts else {}, fetchedAt=kexp.utc(datetime.now(timezone.utc)))
                counts["asked"] += 1
                counts["known" if facts else "unknown"] += 1
                counts["left"] -= 1
                if counts["asked"] % 25 == 0:
                    write(path, own)
                    print(f"  {counts['asked']} of {len(wanted)} artists asked about", file=sys.stderr, flush=True)
        finally:
            write(path, own)
    return counts


def derive(raw: str) -> dict:
    """Each track's tags and country from the caches, and from them the show's genre mix, as the
    curator's `fillDerived` and `genreMix` do."""
    curators, own = read_facts(raw)
    counts = {"records": 0, "tracks": 0, "tracks with tags": 0}
    for path, record in mine(raw):
        for track in record["tracks"]:
            key = artist_key(track["artist"])
            facts = ((curators.get(key) or {}).get("facts")) or ((own.get(key) or {}).get("facts")) or {}
            track["tags"], track["allTags"] = (facts.get("tags") or [])[:6], facts.get("tags") or []
            if facts.get("country"):
                track["country"] = facts["country"]
            counts["tracks"] += 1
            counts["tracks with tags"] += bool(track["tags"])
        record["stationGenres"] = station_genres(record)
        record["genreMix"] = genre_mix(record["tracks"], record["stationGenres"])
        for track in record["tracks"]:
            del track["allTags"]
        write(path, record)
        counts["records"] += 1
    return counts


# The curator's words about a show (a port of Wren's `Profile.prompt` and `Profile.apply`).

MODEL = "anthropic/claude-haiku-5.5"
KEY_FILE = "openrouter.key"
GENRE_TITLES = {"eclectic": "Eclectic", "electronic": "Electronic", "ambient": "Ambient & Chill", "hipHop": "Hip Hop",
                "indie": "Indie & Rock", "metal": "Metal", "jazz": "Jazz", "soul": "Soul & Funk", "global": "Global",
                "pop": "Pop", "folk": "Folk & Americana", "reggae": "Reggae & Dub", "classical": "Classical",
                "experimental": "Experimental", "soundtracks": "Soundtracks & Games", "talk": "Talk & News"}
SYSTEM = ("You describe archived radio shows for a listening app. Use only the facts you are given: the "
          "show's own title and text, its tracklist, and the tags and countries listed for each artist. "
          "Don't add facts about artists from memory. Write plainly, in English, without hype or marketing words.")
ASK = """Answer with:
- moods: up to 4 words for how the music feels ("warm", "hypnotic", "raw", "wistful"); not the time of day, not "eclectic" or "varied".
- energy, using the whole scale: 1 quiet or ambient, 2 mellow, 3 mid-tempo, 4 upbeat or danceable, 5 loud, fast or intense.
- up to 6 style labels, more specific than the genres ("bossa nova", "post-punk", "deep house").
- up to 5 notable artists, copied exactly as written in the tracklist.
- a description of two sentences for someone deciding what to listen to. Start with what makes this show distinct (a thread through it, a scene, a place, an era, the host's angle), not with "The show" or a list of genres. Name two or three artists from the tracklist. Don't repeat the station's description, and leave out dates (the app shows when it aired)."""
SCHEMA = {"type": "object", "additionalProperties": False,
          "required": ["moods", "energy", "styles", "notableArtists", "description"],
          "properties": {"moods": {"type": "array", "items": {"type": "string"}}, "energy": {"type": "integer"},
                         "styles": {"type": "array", "items": {"type": "string"}},
                         "notableArtists": {"type": "array", "items": {"type": "string"}},
                         "description": {"type": "string"}}}


def prompt(record: dict) -> str:
    """The facts for the model: the show, its genre mix, and the tracklist with each artist's tags."""
    lines = [f"Show: {record['title'].strip()} ({record['programme']}), aired {record['airedAt'][:10]}"]
    if record["source"] == "fm4" and record.get("hosts"):
        lines.append(f"Host: with {record['hosts'][0]}")
    text = (record.get("description") or "").strip()
    if text:
        lines.append(f"The station's description: {text[:700]}")
    if record.get("genreMix"):
        lines.append("Genre mix (from the artists' tags): " + ", ".join(
            f"{GENRE_TITLES.get(g['genre'], g['genre'])} {round(g['share'] * 100)}%" for g in record["genreMix"]))
    lines += ["", "Tracklist:"]
    for number, track in enumerate(record["tracks"][:80], 1):
        line = f"{number}. {track['artist']} – {track['title']}"
        if track.get("album"):
            line += f" ({track['album']})"
        facts = []
        if track.get("tags"):
            facts.append("tags: " + ", ".join(track["tags"][:5]))
        if track.get("country"):
            facts.append(f"country: {track['country']}")
        if facts:
            line += " [" + "; ".join(facts) + "]"
        lines.append(line)
    return "\n".join(lines + ["", ASK])


def apply(writeup: dict, record: dict) -> None:
    """The model's answer into the record, trimmed to the limits asked for; notable artists that are
    not in the tracklist are dropped."""
    def clean(values, limit):
        return [v.strip() for v in values if v.strip()][:limit]

    credits = [track["artist"] for track in record["tracks"]]
    record["moods"] = [m.lower() for m in clean(writeup["moods"], 4)]
    record["styles"] = [s.lower() for s in clean(writeup["styles"], 6)]
    record["energy"] = min(max(int(writeup["energy"]), 1), 5)
    record["notableArtists"] = [n for n in clean(writeup["notableArtists"], 5) if any(same_artist(c, n) for c in credits)]
    record["summary"] = writeup["description"].strip()
    record["model"] = MODEL


async def profiles(raw: str) -> dict:
    """Asks the curator's model, through OpenRouter, for the words about every new record that has
    none. The key comes from OPENROUTER_API_KEY or from the file `openrouter.key` (not in git)."""
    key = os.environ.get("OPENROUTER_API_KEY") or (open(KEY_FILE).read().strip() if os.path.exists(KEY_FILE) else "")
    if not key:
        return {"skipped": "no OPENROUTER_API_KEY and no openrouter.key"}
    todo = [(path, record) for path, record in mine(raw) if not record.get("summary")]
    counts = {"written": 0, "failed": 0, "dollars": 0.0, "why": []}
    gate = asyncio.Semaphore(4)

    async with httpx.AsyncClient(timeout=120, headers={"Authorization": f"Bearer {key}"}) as http:
        async def one(path, record):
            body = {"model": MODEL,
                    "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt(record)}],
                    "response_format": {"type": "json_schema",
                                        "json_schema": {"name": "show_writeup", "strict": True, "schema": SCHEMA}},
                    "provider": {"require_parameters": True}, "usage": {"include": True}}
            async with gate:
                try:
                    answer = await http.post("https://openrouter.ai/api/v1/chat/completions", json=body)
                    answer.raise_for_status()
                    said = answer.json()
                    content = said["choices"][0]["message"]["content"].strip()
                    content = re.sub(r"\s*```$", "", re.sub(r"^```(json)?\s*", "", content))
                    apply(json.loads(content), record)
                except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
                    counts["failed"] += 1
                    if len(counts["why"]) < 3:
                        counts["why"].append(f"{type(error).__name__}: {str(error)[:200]}")
                    return
            write(path, record)
            counts["written"] += 1
            counts["dollars"] += (said.get("usage") or {}).get("cost") or 0

        await asyncio.gather(*(one(path, record) for path, record in todo))
    counts["dollars"] = round(counts["dollars"], 4)
    return counts


def main():
    step = sys.argv[1] if len(sys.argv) > 1 else "all"
    if step not in ("all", "fetch", "artists", "derive", "profiles"):
        sys.exit(__doc__)
    out = {}
    if step in ("all", "fetch"):
        out["fetch"] = asyncio.run(fetch(RAW))
    if step in ("all", "artists"):
        out["artists"] = asyncio.run(artists(RAW))
    if step in ("all", "derive"):
        out["derive"] = derive(RAW)
    if step in ("all", "profiles"):
        out["profiles"] = asyncio.run(profiles(RAW))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
