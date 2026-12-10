"""Artist and track keys, ported from Wren so the graph uses the curator's own artist keys.

`artist_key` matches `Profile.artistKey` in Wren's curator (MusicBrainz.primaryName, then
TrackMatcher.normalized): "Angie Stone feat. Snoop Dogg" is the artist "angie stone".

It leaves Wren's rule in one place, since 2026-12-08. Wren cuts a credit at its first comma, which
is right for "A, B" and wrong for a name that has a comma: it made "Earth" of Earth, Wind & Fire,
"Tyler" of Tyler, the Creator and "10" of 10,000 Maniacs. Here a comma between digits, a comma
before "Jr." and the commas of the names in `WHOLE` do not cut. For those artists the curator's
MusicBrainz cache, which is keyed the old way, has nothing, and segue/refresh.py does not ask again
for artists of the curator's own records: `data/raw/artists-segue.json` holds what was looked up
for them by hand on that day.
"""

import re
import unicodedata

_PRIMARY_SPLIT = re.compile(r"\s*(?:,|\s(?:x|feat\.?|ft\.?|featuring|with|vs\.?)\s)\s*", re.IGNORECASE)
_BRACKETS = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
_VERSION = re.compile(r"\s+-\s+[^-]*\b(remaster(ed)?|edit|version|live|mono|stereo|demo|single)\b.*$")
_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring)\s+.*$")
_APOSTROPHES = re.compile(r"['’‘`´]")

# Names with a comma of their own, as found in the records up to 2026-12-08 (669 credits have a
# comma; in all the others it separates artists). Lower case; matched without regard to case.
WHOLE = (
    "ahmed, with love.", "aj, the one", "ak'chamel, the giver of illness", "astronauts, etc.",
    "bronze, silver & brass", "c,watts", "quiet, the kids are sleeping!", "crosby, stills & nash", "crosby, stills, nash & young", "earth, wind & fire", "earth, wind and fire",
    "gimli, son of glóin", "ja, panik", "johnson, hawkins, tatum & durr", "k, le maestro", "mandy, indiana",
    "me, charles", "merci, mercy", "ot to, not to", "pepper, onion, ginger & salt", "quickly, quickly",
    "sarah, the illstrumentalist", "the army, the navy", "the band of enlightenment, reason & love",
    "the last artful, dodgr", "the reds, pinks & purples", "tyler, the creator",
)
_WHOLE = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(name).replace(r",\ ", r",\s*") for name in sorted(WHOLE, key=len, reverse=True)) + ")",
                    re.IGNORECASE)
_NO_CUT = re.compile(r"(?<=\d),(?=\d{3}(?!\d))|,(?=\s*(?:jr|sr)\.?(?:\W|$))", re.IGNORECASE)
_HELD, _SPACE = "\ue000", "\ue001"     # stand in for a name's own comma and spaces while the credit is cut
_DANGLING = re.compile(r"\s+(?:feat|ft|featuring)\.?$", re.IGNORECASE)     # "Major Lazer feat, DJ Snake" is Major Lazer

# Credits that name no artist; they would glue unrelated shows together.
NOT_AN_ARTIST = {"", "various artists", "various", "unknown", "unknown artist", "va"}


def normalized(text: str) -> str:
    """Lowercased, accents folded, bracketed notes, version notes and featured artists dropped,
    apostrophes removed, everything but letters and digits turned into single spaces."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = unicodedata.normalize("NFKC", text).lower()
    text = _BRACKETS.sub("", text)
    text = _VERSION.sub("", text)
    text = _FEAT.sub("", text)
    text = text.replace("&", " and ")
    text = _APOSTROPHES.sub("", text)
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def primary_name(credit: str) -> str:
    """The first artist of a credit: "A feat. B", "A, B" and "A x B" are A, and a name with a comma
    of its own stays whole."""
    trimmed = credit.strip()
    held = _WHOLE.sub(lambda found: found.group().replace(",", _HELD).replace(" ", _SPACE), trimmed)
    held = _NO_CUT.sub(_HELD, held)
    first = _DANGLING.sub("", _PRIMARY_SPLIT.split(held, maxsplit=1)[0]).replace(_HELD, ",").replace(_SPACE, " ")
    return first or trimmed


def artist_key(credit: str) -> str:
    return normalized(primary_name(credit))


def track_key(credit: str, title: str) -> str:
    return f"{artist_key(credit)}|{normalized(title)}"
