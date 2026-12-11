# Segue

**Get from one artist to another through radio DJs' sets, and listen to the way there.**

A radio DJ's set is a line of tracks in an order somebody chose. Two sets cross wherever both DJs
played the same artist. Segue keeps 1,554 archived shows from four stations as one
[Relate](https://github.com/relatedb/relate) graph and finds the route between any two artists: a few tracks of one
show, a change where another show played the same artist, a few tracks of that one, until you arrive.
It draws the route as a map, plays it from the stations' own archives, shows the Cypher behind
everything on screen, and gives the same functions to an agent over MCP. The store is a snapshot, and
radio goes on: a show KEXP aired this morning can be fetched and written into the graph while Segue
runs, and the page draws where it joins what was there.

![A route from Alice Coltrane to Little Simz through three radio shows, playing](docs/img/route.png)

**How to read it.** Every band is one radio show, with its sign on the left: the picture, the show,
who made it, where and when it aired. Time runs to the right, in the order the show went out. The
thick part of a line is the stretch the route takes, the thin part the rest of the show. Where two
shows played the same artist, the route steps down from one band to the next: that artist is named
on both lines, and a small plate between them says who both played. The page says the same in four
yellow notes the first time it opens.

## Use case

**Who it is for.** People who find music through DJs, not through "listeners also played". A
recommender gives a list with no order and no author. A DJ's show has both, but station archives are
split by station and gone after two weeks, so nobody can walk from one show into another.

**Which relationships matter.** The order is the data. A show is a chain of plays joined by `NEXT`, an excerpt is a
walk of 3 to 8 plays along it, and a route is a shortest path over those walks. "What did DJs play
straight after this artist", "which shows cross here", "how far is everyone from here" and "where do my
likes lead" are all patterns over the same few labels. None of them is a table lookup.

**The principle.** The machine finds, people sequence. Segue never orders tracks itself: every
stretch you hear is in the order a DJ played it on air.

## How it uses Relate

- **Mode:** single file. `data/wren.rl`, 28 MB, opened embedded in the app's own process. There is
  no server to start.
- **Why this mode:** Segue runs on a listener's own machine, so the database has to come with a
  clone: one file to commit, to copy and to hand over. The published file is never written to. On
  its first start Segue copies it and writes likes and newly aired shows into the copy, so starting
  afresh is deleting one file. The same file, built on a Mac, opens unchanged on Linux for the
  public copy, and `relate serve` opens it to Neo4j's drivers. In memory was out, because likes and
  added shows have to survive a restart. The directory form is used only while the store is built;
  `relate clone` then compacts it into the file.
- **What the graph models:** radio shows as lines of plays in the order they went out:
  `(:Show)-[:HAS]->(:Play)-[:NEXT]->(:Play)`, each play `OF` a track and `BY` an artist, each show
  hosted by its DJs on a station. Two shows cross where both played the same artist. A route between
  two artists is one shortest path over derived `PLAYED_BEFORE` edges, one edge per excerpt of a
  show. Likes, and shows added while Segue runs, are written into the same graph. The labels are in
  [The graph](#the-graph), the statements with their times in [Relate in detail](#relate-in-detail).

## Setup and run

You need [`uv`](https://docs.astral.sh/uv/) and a network connection. `uv` fetches Python 3.13 and
the packages by itself. The clone fetches about 80 MB, most of it the store and the model.

```bash
git clone https://github.com/JulianEberius/segue.git
cd segue
uv run segue
```

The page opens at `http://127.0.0.1:8765` with a route on it. Press play. The store, `data/wren.rl`
(28 MB), and the small embedding model that turns a text into a vector, `data/model` (64 MB), come
with the repository, so there is nothing to build, load or fetch. The network is needed for the
packages on the first start, and for the audio and the pictures, which stay with the stations.
Segue needs no key, no account and no paid service to run: the search by meaning uses the model in
the repository, on your machine.

**To look before cloning:** a [two-minute video](https://youtu.be/AWH0abZ98iA) shows it, and
[segue.wherethingsare.at](https://segue.wherethingsare.at) is the same
app with the same store, opened read-only for everyone. Routes, the Cypher, the schema, the search
and the player work there. Likes, adding a show and the agents' tools need a copy of your own,
because they write into the graph or show on the page.

## Where the data lives

- [`data/wren.rl`](data/wren.rl) is the persistent store: one Relate file with 107,442 nodes and
  593,106 relationships. It is committed, and nothing writes to it while Segue runs.
- `data/wren.local.rl` is the working copy Segue makes of it on the first start, for likes and
  added shows. It is not in the repository; delete it to start afresh.

To look into the store without the page:

```bash
uv run python -m segue.query "MATCH (s:Show) RETURN s.station AS station, count(*) AS shows ORDER BY shows DESC"
```

```bash
uv run relate serve -d data/wren.rl --read-only --bolt 7687 --http 7474 --auth none
```

## Six things to try

1. **Play a route.** Pick "Alice Coltrane → Little Simz" in the sidebar and press play. Each
   excerpt comes from its station's own file and fades into the next where the route changes show.
   On the map a ring travels the route as it plays, from stop to stop and down the link where the
   show changes. The covers at the right are the liner notes in their shelf: a click pulls them
   out.
2. **Ask the graph where you are.** Wherever the violet mark of three joined nodes stands, a click
   asks the graph about that thing. Click a stop on the map, then "Played next" or "How far from
   here". The statement that answered is in the Cypher panel under the map, with its time. Two
   questions are about the whole graph and stand in the sidebar: "Segues DJs agree on", and
   "Artists that connect the DJs", which finds a shortest path for every pair of the DJs' most-played
   artists, some twelve thousand in one statement, and counts who they pass.
3. **Look around from the route.** The small "+3" under a stop counts the other shows that played
   that artist. Click it and one of them gets a band of its own under the route; the arrows on its
   sign step through the others. The switch above the map colours the shows by genre.
4. **Start from a feeling.** Type "late-night spiritual jazz" into the search or into From. Shows are
   found by meaning (a vector index) and by words (full text) in one statement.
5. **Like a track.** Press the heart on a track, in the liner notes or in the player. The like is
   written into the graph, the `MERGE` that wrote it shows in the Cypher panel, and "Where your likes
   lead" under "You like" in the sidebar follows the new edges. Then open "The graph's schema": it
   has a `Listener` now.
6. **Add a show that aired after the store was built.** "New on air at KEXP" in the sidebar lists
   what the station has aired since. "Add the next show" asks KEXP for its plays, writes them in one
   transaction and draws the result in three parts: what the station said, what is new with this
   show (green), and where the new meets what was in the graph (violet). The buttons under the
   title are routes that end in the new show; they play. "Take the added shows out again" leaves
   the graph as it was, so the same show can be added as often as you like.

| | |
| --- | --- |
| ![The page as it first opens, with its four notes](docs/img/first.png) | ![A like written into the graph, its statement, and where the likes lead](docs/img/likes.png) |
| ![A show that crosses the route, in a band of its own under it; shows coloured by genre](docs/img/beside.png) | ![Shows found by a description](docs/img/feeling.png) |
| ![The schema as the store describes itself](docs/img/schema.png) | ![The same page in the dark](docs/img/dark.png) |

![A show KEXP aired after the store was built, as it came into the graph: the station's rows, what is new, and what it is joined to](docs/img/onair.png)

## Relate in detail

All of the following is in the page with its statement and its time; the numbers are from an Apple
M1 Pro.

**A route is one shortest path.** The loader stores every excerpt a show offers as one edge between
two artists (`PLAYED_BEFORE`, 225,178 of them, derived with a single `MATCH … CREATE` over a
quantified pattern). A route is then `ALL SHORTEST` over those edges, ranked inside the statement.
Median 0.6 ms between two of 18,754 artists (300 random pairs, 10 December).

```cypher
MATCH p = ALL SHORTEST (a:Artist {key: $from})-[:PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO]->{1,12}(b:Artist {key: $to})
WITH relationships(p) AS rs
WHERE all(i IN range(1, size(rs) - 1) WHERE rs[i].show <> rs[i - 1].show OR rs[i].from = rs[i - 1].to)
WITH rs, reduce(c = 0, i IN range(1, size(rs) - 1) |
                c + CASE WHEN rs[i].show <> rs[i - 1].show THEN 1 ELSE 0 END) AS changes
RETURN [r IN rs | [r.show, r.from, r.to]] AS excerpts, changes,
       reduce(t = 0, r IN rs | t + r.len) - (size(rs) - 1 - changes) AS tracks
ORDER BY size(excerpts), changes, tracks LIMIT 1
```

The page can run the same search without the derived edges, along the plays themselves, and says how
the two compare ("along the lines" in the Cypher panel).

**The pattern is the data.** What DJs played straight after an artist is two plays joined by `NEXT`:

```cypher
MATCH (a:Artist {key: $artist})<-[:BY]-(p:Play)-[:NEXT]->(q:Play)-[:BY]->(b:Artist)
```

and a look along a crossing show is a quantified walk, `(at)-[:NEXT]->{0,5}(last:Play)`.

**Graph, vector and full-text search in one statement.** "Start from a feeling" searches a vector
index and a full-text index in two branches of one `CALL`, merges the two lists by rank, and walks
on from each show to the artists it played:

```cypher
CALL () {
  MATCH (s:Show)
  SEARCH s IN (VECTOR INDEX show_vec FOR vector($vector, 384, FLOAT32) LIMIT 40) SCORE AS score
  WITH s ORDER BY score DESC
  WITH collect(s) AS hits
  UNWIND range(0, size(hits) - 1) AS rank
  RETURN hits[rank] AS s, rank, 'meaning' AS how
  UNION ALL
  MATCH (s:Show)
  SEARCH s IN (FULLTEXT INDEX show_text FOR $words LIMIT 40) SCORE AS score
  …
}
WITH s, sum(1.0 / (60 + rank)) AS points, collect(how) AS foundBy
WITH s, points, foundBy ORDER BY points DESC LIMIT 8
MATCH (s)-[:HAS]->(:Play)-[:BY]->(x:Artist)
…
```

"More like this show" uses a show's own stored vector as the search argument, so it needs no model.

**Writes.** A like is one statement, on disk when it returns (1 to 5 ms):

```cypher
MATCH (t:Track {key: $track})
MERGE (l:Listener {name: $listener})
MERGE (l)-[r:LIKED]->(t)
  ON CREATE SET r.at = datetime(), r.via = $via
```

Segue never writes to the published `data/wren.rl`. It copies it to `data/wren.local.rl` on the first
start and writes there; `via` says who wrote the like, the page or an agent by name.

**A new show is one transaction.** Adding a KEXP show runs the loader's own statements for that one
show, then three more that bring the derived edges up to date for it alone: the line of plays, the
segues, and the route index, which is the loader's statement with an anchor on the show:

```cypher
MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:NEXT]->{2,7}(q:Play), (p)-[:BY]->(x:Artist), (q)-[:BY]->(y:Artist)
WHERE x <> y
CREATE (x)-[:PLAYED_BEFORE {show: p.show, from: p.pos, to: q.pos, len: q.pos - p.pos + 1}]->(y)
```

Seven statements, 14 to 28 ms for a show of 38 plays (the station takes over a second to answer), and
both indexes find the show when the write returns. Two marks say what came with a show (`fetchedAt`
on the show, `addedWith` on what it brought), so taking it out is exact. Both claims are checked by
comparing whole graphs ([`segue/same.py`](segue/same.py)): a show added this way gives the nodes and
relationships a rebuild with that show gives, and after taking it out the working copy is the
published graph again.

**The store describes itself.** The schema view is drawn from `db.schema.visualization()`,
`db.schema.nodeTypeProperties()`, `db.schema.relTypeProperties()`, `SHOW INDEXES` and counts that
Relate answers from its statistics. Nothing in it is written by hand.

**Safe Cypher for agents.** An agent may send its own statement. Before it runs, `EXPLAIN` plans it,
and the summary's `query_type` says whether it would only read (`r`) or write (`rw`, which includes
`LOAD CSV`) or change the schema (`s`). Only `r` runs, under the connection's `statement_timeout`
(2 s). It is in [`segue/query.py`](segue/query.py).

**The same file with Neo4j's tools.** With the `relate` CLI the store can be served to anything
that speaks Bolt. Checked with the official Neo4j Python driver 6.4 (Bolt 5.4):

```bash
relate serve -d data/wren.rl --read-only --bolt 7687 --http 7474 --auth none
```

What we learned about Relate on the way, with every statement and number, is in
[docs/RELATE-NOTES.md](docs/RELATE-NOTES.md): what worked at once, what surprised us and what we did
about it, and a wish list.

## For agents

While Segue runs, its functions are MCP tools at `http://127.0.0.1:8765/mcp` (streamable HTTP). The
repository has a `.mcp.json`, so Claude Code started in this folder offers the server by itself.
Otherwise:

```bash
claude mcp add --transport http segue http://127.0.0.1:8765/mcp
```

| Tool | What it does |
| --- | --- |
| `find`, `route`, `surprise` | Look up artists, DJs and shows; the route between two artists, with a link to it on the page; a random pair |
| `shows_that_fit`, `shows_like` | Shows by a description, or like another show |
| `played_next`, `how_far` | What DJs played after an artist; how far every other artist is |
| `like_track`, `unlike_track`, `liked_tracks`, `from_likes` | Write a like into the graph, read the likes, follow them |
| `new_shows`, `add_show`, `remove_added_shows` | What KEXP has aired since the store was built; fetch one show and write it into the graph; take the added shows out again |
| `schema`, `cypher` | The graph's schema, and one read-only statement of the agent's own |

An agent asks the graph and writes to it. It does not steer the page: the page may be open in four
browsers or in none, and an earlier version, in which `play` started the player, started it in all
four. A route comes with a `link` instead, which the agent hands to the person, who opens it and
presses play. The agent and the page share the graph: a like the agent writes turns the heart on in
every open page ("noted by claude-code"), and a show it adds is in the page's counts and routes at
once. Every call shows at the foot of the sidebar, and a call that found a route leads to it on a
click.

Tested on 8 December 2026 with Claude Code 2.1 in headless mode, allowed nothing but these tools.
Asked for a route and its link, what DJs played after an artist, to note a track as liked, where the
likes lead, and the shows per station in Cypher of its own, it called `route`, `played_next`,
`schema`, `like_track`, `cypher` and `from_likes` and answered in 16 seconds. The page that was open
meanwhile stayed on its own route and kept playing.

## The graph

```
(:Station)<-[:ON]-(:Series)<-[:EPISODE_OF]-(:Show)-[:HOSTED_BY]->(:Host)
(:Show)-[:HAS]->(:Play)-[:NEXT]->(:Play)        a show's line, in air order
(:Play)-[:OF]->(:Track)-[:BY]->(:Artist)        (:Play)-[:BY]->(:Artist)
(:Show)-[:FEELS]->(:Mood)   -[:HAS_STYLE]->(:Style)   -[:IN_GENRE {share}]->(:Genre)
(:Artist)-[:FROM]->(:Country)   -[:TAGGED]->(:Tag)
(:Artist)-[:PLAYED_BEFORE]->(:Artist)           derived: one edge per excerpt
(:Listener)-[:LIKED {at, via}]->(:Track)        written while Segue runs
(:Show {fetchedAt})   {addedWith: <show id>}    marks on a show added while Segue runs, and on what it brought
```

107,442 nodes and 593,106 relationships: 1,554 shows, 120 DJs, 46,351 plays, 36,366 tracks, 18,754
artists, from Bandcamp Radio, radioeins, KEXP and FM4. Eleven uniqueness constraints, four full-text
indexes and one vector index (384 dimensions, filterable by station and energy).

Where the data comes from, whose it is and under which terms:
[The data and its terms](#the-data-and-its-terms). The store holds no audio and no pictures, only their addresses at the stations.

## Requirements and limits

- **Tested on** macOS 27 on Apple silicon, in Chromium, Safari and Firefox, and on Linux x86-64,
  where the public copy runs in a container. Not tried on Windows. The packages have wheels for all
  three systems.
- **Sound depends on the stations.** Segue plays from their archives and keeps no audio. Bandcamp
  Radio shows stay; KEXP's leave after two weeks (the last of this snapshot on 19 December 2026)
  and FM4's after a month (4 January). "Playable only" keeps a route to shows that still play and
  is on when the page opens; switched off, a route may run through a show that has no sound left,
  which is drawn as a hollow line.
  Every show says until when it plays.
- **A browser wants one click** on the page before it lets it play sound.
- **One Segue at a time writes.** The working copy has one owner. A second Segue started beside it
  opens the published store read-only and runs without likes.
- **A Segue for everyone writes nothing.** `uv run segue --read-only` opens the published store
  itself, for a page many people open; `--no-agents` leaves out `/mcp` and `--host` names the
  address to listen on. The public copy runs this way behind a proxy.
- **New shows come from KEXP only,** the one station of the four with an open API for its playlists.
  An added show has the station's own words and its plays. It has no summary, moods, styles or genre
  mix, which the curator writes with a language model and MusicBrainz, so it is found by its name,
  its artists and its vector, and "more like this" answers by meaning alone. KEXP's archive lags the
  broadcast by about three hours; a show still on air is listed and cannot be added yet.
- **Added shows live in the working copy,** like the likes, and stay until they are taken out. A like
  on a track that only an added show brought goes with the show.
- **Rebuilding the store** needs the curator's records, which are not in the repository
  ([The data and its terms](#the-data-and-its-terms)).

## Built with

- [Relate](https://github.com/relatedb/relate) 1.5.0, embedded through the `relate-db` Python package: the graph,
  path search, full-text and vector indexes, the schema procedures, and the writes. The `relate` CLI
  for `relate clone` (compacting the store) and `relate serve`.
- The [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) with Starlette and
  uvicorn: one process serves the page, the JSON routes and the MCP tools.
- [fastembed](https://github.com/qdrant/fastembed) with BAAI/bge-small-en-v1.5 for the vectors, on
  this machine.
- The page is plain HTML, CSS and JavaScript modules with no framework and no build step. The map
  and the schema are SVG drawn by hand in code.

**AI tools.** The code and the documentation were written with Claude Code (Anthropic), directed and
reviewed by the author. The demo video was filmed and cut by scripts written the same
way. The show summaries, moods and styles in the store were written by a language
model (Claude Haiku 5.5) from each show's tracklist.

**Earlier work.** The show records come from the curator of Wren, the author's own radio-archive
player for macOS. Segue uses its output as data.
All code in this repository was written for this hackathon; `segue/names.py` ports the curator's
rule for artist keys (and leaves it in one place: a name with a comma of its own, such as Earth, Wind
& Fire, stays whole), and `segue/kexp.py` ports Wren's reading of KEXP's API, so that a show fetched
here gets the id and the times the curator would give it.

## More

Each module also runs on its own, for example:

```bash
uv run python -m segue.route "Alice Coltrane" "Little Simz"
```

```bash
uv run python -m segue.ask feel "late-night spiritual jazz"
```

```bash
uv run python -m segue.query "MATCH (h:Host)<-[:HOSTED_BY]-(s:Show) RETURN h.name, count(s) AS shows ORDER BY shows DESC LIMIT 5"
```

```bash
uv run python -m segue.kexp
```

The last one lists what KEXP has aired since the store's latest show. `uv run python -m segue.same
A.rl B.rl` says whether two stores hold the same graph.

## The data and its terms

`data/wren.rl` is a snapshot of 2 December 2026, with the KEXP and FM4 shows the two stations still
kept on 6 December. The code is under the MIT licence. **The data is not covered by that licence.**
It is facts about broadcasts, collected from the stations' public pages, together with some text and
tags that belong to others.

| What | Where it comes from | Terms |
| --- | --- | --- |
| Shows, hosts, air dates, tracklists with track times | The public programme pages and playlist APIs of [Bandcamp Radio](https://bandcamp.com/radio) (995 shows, 2013 to 2026), [radioeins](https://www.radioeins.de) (150), [KEXP](https://www.kexp.org) (142) and [FM4](https://fm4.orf.at) (267) | Facts about what was broadcast, credited to the stations. KEXP's site terms allow personal, non-commercial use |
| Show descriptions (`Show.description`, on 1,351 shows) | The stations' own words about their shows | They belong to the stations. Kept so that a show can be found by what its station says about it |
| Addresses of audio, pictures and pages (`locator`, `imageURL`, `webURL`, `artworkURL`) | The stations and Bandcamp | Links only. Segue plays and shows them from their own servers, and only for as long as a station keeps a show |
| Summaries, moods, styles, energy (`Show.summary`, `Mood`, `Style`) | Written by a language model (Claude Haiku 5.5) from each show's tracklist and description, by the curator of Wren, the author's radio-archive player. For the 248 shows fetched later, by `segue/refresh.py` with the same prompt and model | The author's own |
| Show vectors (`Show.embedding`, 384 numbers) | Computed from those texts with BAAI/bge-small-en-v1.5 (MIT licence; the model is in [`data/model`](data/model/README.md)) | The author's own |
| Artist ids and countries (`Artist.mbid`, `Country`) | [MusicBrainz](https://musicbrainz.org), matched by name | MusicBrainz core data, CC0 |
| Artist tags and the genre mix worked out from them (`Tag`, `Genre`, `IN_GENRE`) | MusicBrainz tags | MusicBrainz supplementary data, [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/) |
| `SEGUED_INTO`, `PLAYED_BEFORE`, `PLAYED_BEFORE_NO_AUDIO` | Derived from the plays by `segue/load.py` | Follow the plays |

In short: use the store to run and judge Segue, and for other non-commercial work with credit to the
stations and to MusicBrainz. Because the tags are share-alike and non-commercial, treat the store as
a whole as CC BY-NC-SA 3.0, except the stations' descriptions and addresses, which stay theirs. If
you are from one of the stations and want your shows taken out, open an issue.

**Rebuilding and refreshing.** `segue/load.py` builds the store from the curator's records, one JSON
file per show and one for the artists. Those records are the working state of Wren's curator and are
not in the repository; the store is what Segue needs, and it is complete. `segue/refresh.py` asks
KEXP and FM4 for every finished show they still have and writes the missing ones in the curator's
shape, with their artists looked up at MusicBrainz and a summary, moods, styles and energy from the
curator's model. That one step uses a paid service: OpenRouter, model `anthropic/claude-haiku-5.5`,
about $0.0007 a show, with a key of your own in `OPENROUTER_API_KEY` or in a file `openrouter.key`.
Without a key the new shows come without those four. Nothing else in Segue uses a paid service.

## Licence

The code is under the MIT licence ([LICENSE](LICENSE)). The data in `data/wren.rl` is not covered by
it; see [The data and its terms](#the-data-and-its-terms). The embedding model in `data/model` is others' work, also
under the MIT licence ([data/model/README.md](data/model/README.md)).
