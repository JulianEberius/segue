"""Finding a start or a goal by name: artists, DJs and shows, through the store's full-text indexes.

    uv run python -m segue.search "kokoroco"
"""

import json
import re
import sys

from .route import rows


def terms(text: str) -> list[str]:
    """Words of the query, without the characters that mean something to the full-text syntax."""
    return re.findall(r"\w+", text.lower())


def queries(text: str) -> list[str]:
    """What to ask the index, most exact first: the words as typed with the last one open-ended
    ("alice col" finds Alice Coltrane), then every word allowed one typo ("kokoroco")."""
    words = terms(text)
    if not words:
        return []
    return [" AND ".join(words[:-1] + [words[-1] + "*"]), " AND ".join(w + "~1" for w in words)]


def first_hits(db, statement: str, text: str) -> list[dict]:
    for query in queries(text):
        hits = rows(db, statement, {"q": query})
        if hits:
            return hits
    return []


def find(db, text: str, limit: int = 8) -> dict:
    """Artists, DJs and shows matching the text. Artists come with the number of shows that played
    them: the more shows, the more routes start or end there."""
    limit = max(1, min(int(limit), 25))
    artists = first_hits(db, f"""
        MATCH (a:Artist)
        SEARCH a IN (FULLTEXT INDEX artist_name FOR $q LIMIT {limit * 3}) SCORE AS score
        OPTIONAL MATCH (a)<-[:BY]-(p:Play)
        RETURN a.key AS key, a.name AS name, count(DISTINCT p.show) AS shows, score
        ORDER BY shows DESC, score DESC LIMIT {limit}""", text)
    djs = first_hits(db, f"""
        MATCH (h:Host)
        SEARCH h IN (FULLTEXT INDEX host_name FOR $q LIMIT {limit}) SCORE AS score
        OPTIONAL MATCH (h)<-[:HOSTED_BY]-(s:Show)
        OPTIONAL MATCH (h)-[:HOSTS_ON]->(st:Station)
        RETURN h.key AS key, h.name AS name, st.name AS station, count(s) AS shows, score
        ORDER BY score DESC, shows DESC""", text)
    shows = first_hits(db, f"""
        MATCH (s:Show)
        SEARCH s IN (FULLTEXT INDEX show_text FOR $q LIMIT {limit}) SCORE AS score
        OPTIONAL MATCH (st:Station {{id: s.station}})
        RETURN toString(s.id) AS id, s.title AS title, coalesce(st.name, s.station) AS station,
               toString(s.airedAt) AS airedAt, s.imageURL AS imageURL, score
        ORDER BY score DESC""", text)
    return {"query": text, "artists": artists, "djs": djs, "shows": shows}


def main():
    import relate

    db = relate.connect("data/wren.rl", read_only=True)
    print(json.dumps(find(db, " ".join(sys.argv[1:]) or "kokoroco"), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
