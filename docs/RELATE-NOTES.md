# Field notes on Relate 1.5

What building Segue taught us about Relate: what worked at once, what surprised us, and what we did
about it. Every note comes from something that was run; the statement or the number is next to it.
Notes are added as the work goes on, newest findings marked with their date.

Measured with `relate-db` 1.5.0 (Python 3.13) on an Apple M1 Pro. The store, `data/wren.rl`, had 94,684
nodes and 495,605 relationships in one 24 MB file when most of this was measured: 1,306 radio shows,
38,449 plays, 33,333 tracks and 17,405 artists. Since 8 December it has 107,442 nodes and 593,106
relationships in 28 MB (1,554 shows, 46,351 plays, 18,754 artists); the route's median was measured
again on it on 10 December and is still 0.6 ms (300 random pairs, 9.96 ms at the 95th percentile). The loader builds it from JSON in about 20 seconds.

## In short

| | |
| --- | --- |
| Best surprise | Shortest path over typed edges: a route between two of 17,405 artists in **0.6 ms** median. |
| Worst surprise | A path that comes back to a node over the same relationship is left out without a word. A quarter of our routes were not the best ones before we saw it. |
| The rule we now design by | The fast path search takes relationship **types** only. Whatever a route depends on goes into derived edges and their types, not into predicates. |
| What we missed most | A cheapest path (weights), and quantified patterns inside quantified patterns. |

## What worked at once

- **One file, one process, no server.** `relate.connect("data/wren.rl", read_only=True)` and the graph
  is there. The same file is the thing we commit, copy and hand to a judge. For an app that runs on a
  listener's own machine this is the whole reason to choose Relate.
- **Quantified path patterns read like the data.** A show is a line of plays, and an excerpt of 3 to 8
  consecutive plays is `(p:Play)-[:NEXT]->{2,7}(q:Play)`. Nobody needs the query explained.
- **Shortest path is very fast** when it is asked the plain way (see the first surprise below):
  `SHORTEST 1` in 0.14 ms median, `ALL SHORTEST` with a sort in 0.6 ms, one artist to all 17,405 others
  in 85 ms.
- **Deriving edges with one statement.** The route index is a `MATCH … CREATE` over a quantified
  pattern, once per relationship type; the two write 184,832 relationships in about 4 seconds:

  ```cypher
  MATCH (s:Show)-[:HAS]->(p:Play)-[:NEXT]->{2,7}(q:Play), (p)-[:BY]->(x:Artist), (q)-[:BY]->(y:Artist)
  WHERE x <> y AND s.hasTrackTimes AND (s.playableUntil IS NULL OR s.playableUntil > datetime($now))
  CREATE (x)-[:PLAYED_BEFORE {show: p.show, from: p.pos, to: q.pos, len: q.pos - p.pos + 1}]->(y)
  ```

- **List functions on a path's relationships** (`reduce`, `all`, `range`, list comprehensions) all work,
  so ranking the candidate routes stays inside the statement.
- **Full-text and vector search inside `MATCH`.** `SEARCH a IN (FULLTEXT INDEX artist_name FOR $q LIMIT 8)
  SCORE AS score` and `SEARCH s IN (VECTOR INDEX show_vec FOR vector($v, 384, FLOAT32) LIMIT 8)` sit in
  an ordinary pattern, so a graph filter and a search are one statement. The vectors live in the same
  file as the graph.
- **The file moves between systems as it is** (2026-12-09). The store built on macOS on Apple silicon
  is opened read-only on Linux on x86-64, in a container, from the `manylinux` wheel, with its vector
  and full-text indexes: no export, no rebuild. On 2 Skylake vCPUs a route's whole request takes
  125 ms and a search over both indexes 180 to 250 ms.
- **Error messages point at the place.** Syntax errors come with the statement and a caret under the
  token; the thread error (below) says what to do instead.

## What surprised us, and what we did

### 1. A relationship is used once per `MATCH`, and the miss is silent (2026-12-04)

Routes may continue in the same show from the play where the last excerpt ended. Written as one
pattern, that case can never match:

```cypher
MATCH (a:Artist {key: $from})
      <-[:BY]-(p1:Play)-[:NEXT]->{2,7}(q1:Play)-[:BY]->(x1:Artist)
      <-[:BY]-(p2:Play)-[:NEXT]->{2,7}(q2:Play)-[:BY]->(b:Artist {key: $to})
WHERE p2.show <> q1.show OR p2 = q1          // p2 = q1 never happens
```

For `p2 = q1` the path would walk `(q1)-[:BY]->(x1)` and then the same relationship back, and Cypher
uses each relationship once per `MATCH`. That is standard Cypher and Relate is right; but nothing says
so, the statement just returns a longer route. We saw it only when a second implementation disagreed:
on 98 random pairs of well-known artists, 23 routes had one change more than necessary. The same trap
had caught us earlier at a track that two shows both played (`(p)-[:OF]->(t)-[:BY]->(x)<-[:BY]-(t)<-[:OF]-(p2)`
needs the track's `BY` twice).

What we did: one `MATCH` per excerpt, since the rule holds per clause, and a direct
`(:Play)-[:BY]->(:Artist)` relationship so that a change at a shared track does not pass through the
track. After that the two implementations agree on 214 of 214 random pairs.

```cypher
MATCH (a:Artist {key: $from})<-[:BY]-(p1:Play)-[:NEXT]->{2,7}(q1:Play)-[:BY]->(x1:Artist)
MATCH (x1)<-[:BY]-(p2:Play)-[:NEXT]->{2,7}(q2:Play)-[:BY]->(b:Artist {key: $to})
WHERE p2.show <> q1.show OR p2 = q1
```

Lesson for us: build the second implementation early. A wish for Relate: nothing to change in the
semantics, but the documentation of quantified patterns could show this case.

### 2. The fast shortest path is the plain one

`SHORTEST` is fast with both ends bound, one quantified relationship, a lower bound of 1 and **types
only**. Everything else we tried falls back to enumerating paths (the table is below):

| Form | Time |
| --- | --- |
| `SHORTEST 1 (a)-[:T]->{1,12}(b)`, ends bound by key | 0.14 ms median |
| The same with a predicate in the relationship, `-[r:T WHERE r.len <= $cap]->{1,n}` | n=2: 2 ms, n=3: 76 ms, n=4: 3.0 s, n=8: over 20 s |
| A lower bound of 2, `-[:T]-{2,16}` | does not finish (over 15 s) |
| Ends as sets inside the pattern, `(a WHERE a.key IN $s1)` | does not finish (over 15 s) |
| Ends bound in a `MATCH` before, then `SHORTEST 1 (a)-…-(b)` | 1.0 ms for 3 × 3 pairs |
| `shortestPath((a)-[:T*..12]->(b)) WHERE all(r IN relationships(p) WHERE …)` | 64 ms median, 32 of 200 pairs over 10 s |

What we did: put the condition into the relationship type. Whether an excerpt's show can still be
played is not a property the search filters on; it is `PLAYED_BEFORE` against `PLAYED_BEFORE_NO_AUDIO`,
and "playable only" searches one type instead of two. This is the one design rule Relate taught us, and
it shaped the schema.

A wish: say in the documentation which forms take the fast path, or let `EXPLAIN` show it. We found the
boundary by timing. `EXPLAIN` (note 6 says how to read it) prints the same plan for the first three rows
of the table: an index seek and an `Expand` with `strategy: FrontierNfa`, 128 estimated rows each.

### 3. Quantified patterns cannot be nested

A route is "an excerpt, then a change, any number of times": a quantified pattern (the excerpt) inside
a quantified pattern (the route).

```
ProgrammingError: syntax error: parse error: NestedQuantification: quantified path patterns cannot be nested
```

What we did, twice. Along the lines: one statement per number of excerpts, tried in turn (1, 2, 3).
That works up to three excerpts (about 0.1 s) and costs about ten times more for each further one. Then
the index: one derived relationship per excerpt, so the inner pattern becomes a single hop and the route
is one `ALL SHORTEST`:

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

Both searches on the same random pairs (2026-12-04):

| Pairs | Index, median (p90, worst) | Along the lines, median (p90, worst) | Same route | Only the index finds one |
| --- | --- | --- | --- | --- |
| 120 among the 281 artists on 10 or more shows | 0.60 ms (1.5, 5.9) | 113 ms (458, 838) | 117 | 3 (four excerpts) |
| 100 among the 5,840 artists played twice or more | 0.77 ms (4.8, 471) | 25 ms (122, 490) | 21 | 77 (four to ten excerpts) |

So the index is about 200 times faster where both work, and for lesser-known artists it is the only way:
most of their routes need four excerpts or more. The price is 184,832 extra relationships (4 MB) and
that "playable" is as of the build; the app checks the shows of a found route against the clock and
asks the lines when one has run out.

### 4. There is no cheapest path

`ANY CHEAPEST` is a syntax error ("expected a pattern"), and there is no `apoc.algo` or `gds`. We want
"fewest changes, then fewest tracks", which is a weight.

What we did: `ALL SHORTEST` returns every route with the fewest excerpts, and the statement ranks them
(above). That is exact as long as all shortest paths fit.

### 5. `ALL SHORTEST` can be many paths; `SHORTEST k GROUPS` can be too many (2026-12-04)

Between two lesser-known artists eight excerpts apart there were 19,236 shortest paths (229 ms to rank
them). Filtering them afterwards can also leave nothing, when every shortest path breaks our rule about
two excerpts in a row. `SHORTEST 2 GROUPS` (the next length as well) answered three such pairs in 1 to
2 ms each; on a fourth, `SHORTEST k GROUPS` with k of 2 or 3 (we did not note which) stopped with

```
DataError: This statement tried to build a single value of 256 MB. This is a safety limit protecting
against memory exhaustion (not a database limit) — build the value in smaller pieces, or raise it with
--expression-memory-limit.
```

What we did: try `ALL SHORTEST` first, and when it returns nothing or stops, `SHORTEST 200`, the 200
shortest paths of any length. Measured on 150 random pairs: `SHORTEST 100` 1.7 ms median, `SHORTEST 1000`
13 ms, one pair 0.9 s with either. On 340 random pairs the second statement was needed twice. The safety limit is a good thing to have, and the message says what it is.

### 6. Planner lessons

- A lookup by a value taken from a list parameter, `MATCH (s:Show {id: $rides[i][0]})`, did not use the
  index on `Show.id`: 181 ms. Binding the element first (`WITH $rides[i] AS ride … WHERE s.id = ride[0]`):
  0.3 ms.
- An anti-join written as a pattern predicate, `WHERE NOT (:Listener {name: 'demo'})-[:LIKED]->(:Track)-[:BY]->(b)`,
  matched the listener again for every row: 5.8 s. Binding the listener once and testing against a
  collected list: 3 ms.
- An undirected quantified relationship, `-[:T]-{1,12}`, mixes directions within one path. For "a route
  in either direction" run both directions and compare (109 of 200 pairs came out wrong otherwise).
- **A quantified walk starts at its left end, bound or not** (2026-12-04). "The two plays before this
  one" with the known play on the right, `MATCH (first:Play)-[:NEXT]->{0,2}(at)` with `at` bound by the
  line above: 61 ms, which is what trying each of the 38,449 plays as `first` would cost. The same walk
  written from the play that is known, `MATCH (at)<-[:NEXT]-{0,2}(first:Play)`: 0.2 ms, same rows. A
  fixed-length pattern does not care which end is bound; a quantified one does. So for "a stretch
  around this play" (the show looked at beside the route) there are two walks, both written outwards:

  ```cypher
  MATCH (at)<-[:NEXT]-{0,2}(first:Play)
  WITH at, min(first.pos) AS first
  MATCH (at)-[:NEXT]->{0,5}(last:Play)
  RETURN at.pos AS at, first, max(last.pos) AS last
  ```

  A lower bound of zero works, and is what makes the play itself count when it opens or closes its show.
  `PROFILE` on the slow form says the same in numbers: the `Expand` read 38,449 nodes and made 72,980
  hops for 3 rows, and the run came back with a notification, "Estimation miss … estimated rows 10x or
  more above the actual rows", and a remedy text.
- **The plan can be read, which we found on day three** (2026-12-04; an earlier version of these notes
  asked for it). `EXPLAIN` and `PROFILE` return no rows; the plan is on the cursor's summary:

  ```python
  cursor = db.execute("EXPLAIN " + statement, params); list(cursor)
  summary = cursor.consume()        # .plan, .notifications, .parse_ms, .plan_ms, .execute_ms
  summary.plan["root"]              # operator, details, estimated_rows, estimate_provenance, children
  ```

  With `PROFILE` every operator also has `actual`: rows, time, `db_hits`, `hops`, `node_reads`. One
  caution: `PROFILE` of a bare count (note 9) took 5.7 ms where the plain statement takes 0.02, so a
  profiled run is not always the run you would have had.

### 7. The Python package

- **A row is a dict, not a tuple.** `relate.record.Record` subclasses `dict`: iterating it gives the
  column names, `row[0]` is a `KeyError`, and `row.data()` or `dict(row)` is the plain dictionary. Code
  written for DB-API rows (`for value in row`, `row[0]`) prints column names or fails; we carried a
  needless helper for two days before looking at the class. The cursor cannot be indexed
  (`TypeError: 'Cursor' object is not subscriptable`); wrap it in `list(...)`.
- **A connection belongs to the thread that opened it.** From another thread: `ProgrammingError: Relate
  connection used from a thread other than the one that opened it: connections are thread-affine
  (DB-API threadsafety = 1)`. In an async web server that means one worker thread that owns the store,
  and every query sent there (`segue/store.py`, 30 lines).
- **A writable connection excludes everyone else**, read-only opens included, and `relate serve` or the
  CLI on the same file are refused while the app holds it. One process, one worker, no reloader.
  Read-only opens do share: on 2026-12-04 the app held the file read-only while a script in a second
  process opened it read-only too and ran route searches, and both kept answering.
- **The file doubles at the first write, and `relate clone` is the vacuum** (measured again on
  2026-12-04). The compact store is 24.1 MB. After one `MERGE` it is 48.3 MB, already before the
  connection is closed, and it stays there over further writes. `relate clone grown.rl compact.rl`
  gives 24.1 MB again with the written data in it; cloning a store that is already compact gives the
  same size. There is no `vacuum` command and no compaction from the Python package. So Segue keeps
  the published file untouched and writes to a copy of it (`segue/store.py`).
- **Opening takes about 0.7 s**, read-only or writable, for this store. Everything after is fast, so
  the app opens it once.

### 8. Search

- **No phrase queries** in the full-text index: `"spiritual jazz"` is rejected. Terms, `AND`/`NOT`,
  `field:term`, fuzzy `term~1`, wildcards and boosts work. For search-as-you-type we send every word,
  the last one open-ended (`kokor*`), and fall back to `~1` on each word for typos.
- Inside `SEARCH` only the searched variable may appear; graph filters go outside it. Filters on a
  vector search may use only the properties declared with the index.

### 9. What else is in the box (2026-12-04)

Looked at while collecting ideas for more questions to ask the graph. Each line was run once.

- **No graph algorithms library.** `SHOW PROCEDURES` lists 35 procedures (`db.*`, `dbms.*`, `tx.*` and
  two `apoc` compatibility shims); `CALL gds.wcc.stream(…)` is `ProcedureNotFound`. Components and
  clustering have to be asked as path questions or computed outside.
- **Reachability as a path question is cheap.** One artist to every other, grouped by distance, is one
  statement and 86 ms: 16,017 of 17,405 artists are within ten excerpts of Alice Coltrane (19 at one,
  469 at two, 4,725 at three, 8,037 at four), and 1,388 cannot be reached from her at all.

  ```cypher
  MATCH p = SHORTEST 1 (a:Artist {key: $from})-[:PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO]->{1,30}(b:Artist)
  RETURN length(p) AS excerpts, count(*) AS artists ORDER BY excerpts
  ```

- **A node's own vector can be the search argument**, so "more like this show" needs no embedding model
  when it is asked: `SEARCH s IN (VECTOR INDEX show_vec FOR seed.embedding LIMIT 6) SCORE AS score`, with
  the DJ joined on in the same statement, 5.5 ms.
- **Two searches and the graph in one statement.** A vector search and a full-text search each sit in a
  branch of `CALL () { … UNION ALL … }`; each branch turns its hits into ranks, the outer statement adds
  up 1 / (60 + rank) per show (reciprocal rank fusion, so neither score has to be translated into the
  other), filters on what can still be played and walks on to the best-known artists of each show. 37 to
  61 ms for "late-night spiritual jazz" with 40 candidates from each index. The statement is on the page
  under "Start from a feeling" and in `segue/ask.py`.
- **Subqueries work**: `COUNT { … }`, `COLLECT { … }` (with its own `ORDER BY`) and `CALL (h) { … }`.
  `string.join(COLLECT { … ORDER BY h.name }, ' & ')` names a show's hosts in a fixed order inside the
  statement, which is what makes "a pair of hosts counts as one DJ" countable: 37 segues in the store
  were played by two or more DJs, where counting hosts one by one had said 1,091. (With FM4 in the
  store, whose shows name no host, a series stood in as the DJ and the count went to 215; since
  10 December only named DJs count, and it is 34.)
- **The store describes itself**, enough to draw the schema without keeping a copy of it in the code
  (`segue/schema.py`, the page's "The graph's schema"). `CALL db.schema.visualization()` returns one node
  per label and one relationship per type between two labels (140 ms; they are not in the graph, their
  ids are negative); `db.schema.nodeTypeProperties()` and `db.schema.relTypeProperties()` list the
  properties (97 and 216 ms), `SHOW INDEXES` the indexes (0.3 ms). Two things to know when reading them:
  every type reads `STRING NOT NULL`, also for a property that some nodes lack, and it is the
  `mandatory` column that says whether it is always there; and properties come per relationship type,
  not per pair of labels, so `BY` from a play and `BY` from a track show the same ones.
- **A bare count is answered without counting.** `MATCH (n:Play) RETURN count(n)` and
  `MATCH (:Show)-[r:HAS]->(:Play) RETURN count(r)`: 0.02 ms each. With one more column, even a constant
  (`RETURN 'HAS' AS type, count(r)`), the same statement walks what it counts: 10 ms. One grouped pass
  over everything, `MATCH (a)-[r]->(b) RETURN labels(a)[0], type(r), labels(b)[0], count(*)`: 0.73 s.
  So the schema view asks 30 small statements, one per label and per arrow, and is done in 2 ms.
  The shortcut is for a type alone (`()-[r:BY]->()`) and for label, type, label. With one end left
  open, `(:Play)-[r:BY]->()`: 5.5 ms; without a type, `(:Play)-[r]->(:Artist)`: 26 ms. A `UNION ALL` of
  bare counts keeps it (0.02 ms for two).
- `SHOW CONSTRAINTS` lists the 11 uniqueness constraints (every label but `Play`).
  `db.stats.retrieve('GRAPH COUNTS')` exists but holds constraints and indexes, no counts.
- `SHOW FUNCTIONS` lists 194, among them `vector.similarity.cosine`, `point.distance`, `percentileCont`
  and the temporal ones.
- Not tried yet: `relate push` to Neo4j or Aura.

### 10. Writing (2026-12-04)

Segue's first write was a like: `(:Listener)-[:LIKED {at, via}]->(:Track)`. (Since 5 December it can
also add a whole show: note 13.)

- **`MERGE … ON CREATE SET` works as in Neo4j**, and a write is quick: the first like, which also
  makes the listener, 3.7 to 5.4 ms; every later one 1.2 to 1.5 ms; liking again 0.1 to 0.2 ms, and
  nothing changes. Deleting the edge with `DELETE r RETURN t.key` returns the row.

  ```cypher
  MATCH (t:Track {key: $track})
  MERGE (l:Listener {name: $listener})
  MERGE (l)-[r:LIKED]->(t)
    ON CREATE SET r.at = datetime(), r.via = $via
  ```

- **A write is on disk when the statement returns.** `connection.autocommit` is `True` by default.
  We killed the process with `SIGKILL` right after a like came back, before any `commit()` or
  `close()`: the next open (0.72 s) had the like. `commit()`, `rollback()` and `flush()` exist for
  those who want them.
- **The summary says what a write did.** `cursor.consume().counters` is a dict
  (`relationships_created: 1, properties_set: 2`, and so on, zeros included). The page shows it under
  the statement: "1 relationship created, 2 properties set".
- **A constraint on a new label costs 46 ms** (`CREATE CONSTRAINT … IF NOT EXISTS`), and nothing
  when it is there already. Segue adds `Listener.name IS UNIQUE` to its working copy at each start.
- **The schema follows at once.** After the first like, `db.schema.visualization()` has the
  `Listener` label and the `LIKED` type; the schema view shows 13 labels where it showed 12.
- **Two connections to one file do not work in one process either.** While the writable connection
  is open, a second `relate.connect` on the same file fails with `OperationalError: storage locked`,
  read-only too. Reads and writes go through the one connection, on its one thread.

### 11. Knowing what a statement will do before it runs (2026-12-04)

For agents we wanted a tool that runs their own Cypher, but only if it reads. Relate has what that
needs, and no parsing on our side (`segue/query.py`):

- **`EXPLAIN` plans without running, and the summary carries the kind of statement.**
  `cursor.consume().query_type` is `r` for a statement that reads, `rw` for one that writes and `s`
  for one that changes the schema. It looks through subqueries: `MATCH (n:Show) CALL (n) { SET n.x = 1 }`
  is `rw`. `LOAD CSV FROM 'file:///…'` is `rw` as well, so a reads-only rule also keeps an agent
  away from local files. `SHOW INDEXES` and `CALL db.labels()` are `r`. Planning takes 0.05 to 0.2 ms.
- **`EXPLAIN EXPLAIN …` and `EXPLAIN PROFILE …` are syntax errors**, so a statement that comes with
  its own prefix has it taken off before the check.
- **A connection has a time limit for statements.** `connection.statement_timeout = 2.0`; a
  statement over it ends with `OperationalError: query timed out after 2s`, and the connection goes
  on working. A three-way product over all plays, given 0.2 s, was stopped after 0.25 s. This matters
  with one connection: without it, one runaway statement from an agent would hold up the page.
- **Values come back as their own types**: `relate.Node` (`labels`, `properties`),
  `relate.Relationship` (`type`, `properties`), a path (`nodes`, `relationships`), `relate.Vector`
  (`dimension`), Python `datetime` for a zoned date-time. For JSON they need a small converter; a
  384-number vector per show is not something to send an agent.

### 12. The same file for Neo4j's tools (2026-12-04)

`relate serve -d data/wren.rl --read-only --bolt 7688 --http 7475 --mcp 7476 --auth none` served
three surfaces from the one file, while a Segue had the same file open read-only beside it.

- **Bolt.** The official Neo4j Python driver 6.4.1 connected in 3 ms (Bolt 5.4, server agent
  `Relate/1.5.0`). A count per DJ took 0.9 ms, the route's `ALL SHORTEST` 2.8 ms; nodes arrive as
  driver `Node`s with labels and `DateTime` values. A write is refused the way Neo4j refuses it:
  `Neo.ClientError.Statement.SemanticError … WriteOnReadOnlyAccessDatabase`.
- **HTTP.** `POST /db/neo4j/query/v2` with `{"statement": …}` answers `fields` and `values` and a
  `timings` block (`parse_ms`, `plan_ms`, `execute_ms`, `planCache`). `GET /` is the discovery
  document Neo4j Browser looks for; it gives `neo4j_version` as `1.5.0`.
- **MCP.** Relate's own server has two tools, `read_cypher` and `get_schema`. Segue's `cypher` and
  `schema` tools are the same pair from inside the app, next to tools that know about routes.
- By the help text, `--read-only=live` follows a writer's commits but refuses `.rl` files, and
  without `--auth none` a token is generated and browser origins are limited to loopback, Neo4j
  Browser and Neo4j Console. Not tried: Neo4j Browser itself, and `--read-only=live`.

### 13. Adding to a built graph, and taking it out again (2026-12-05)

Segue can fetch a show KEXP aired after the store was built and write it into the working copy while
it runs (`segue/ingest.py`), and take every added show out again. The loader's own statements write
the show; three more bring the derived edges up to date for that show alone.

- **Explicit transactions are `autocommit = False`, then `commit()` or `rollback()`.** Seven
  statements for one show are one transaction. Inside it, later statements see what earlier ones
  wrote (a count went from 94,684 to 94,686 after two `CREATE`s and was 94,684 again after
  `rollback()`).
- **A failed statement fails the transaction.** After an error (`DataError: type error: / needs
  numbers`), every next statement on the connection answers `OperationalError: semantic error:
  transaction failed; rollback required` until `rollback()` is called, as in PostgreSQL. The helper
  that wraps the seven statements rolls back in its `except` and sets `autocommit` back.
- **One show is written in 14 to 28 ms.** A KEXP show of 37 or 38 plays: 61 to 78 nodes, 434 to 456
  relationships, about 1,400 properties, seven statements, one transaction. Fetching it from the
  station takes 1.0 to 1.6 s, so the graph is 2% of the wait.
- **The derived edges for one show are the loader's statement with an anchor.** The route index for a
  new show (195 to 199 excerpts) takes 2.3 ms:

  ```cypher
  MATCH (s:Show {id: $id})-[:HAS]->(p:Play)-[:NEXT]->{2,7}(q:Play), (p)-[:BY]->(x:Artist), (q)-[:BY]->(y:Artist)
  WHERE x <> y
  CREATE (x)-[:PLAYED_BEFORE {show: p.show, from: p.pos, to: q.pos, len: q.pos - p.pos + 1}]->(y)
  ```

- **`MERGE` on a relationship takes `ON CREATE SET` and `ON MATCH SET` together.** One statement
  either makes a segue or counts one more show on a segue other DJs had played (2.4 ms for 36 pairs):

  ```cypher
  MERGE (a)-[r:SEGUED_INTO]->(b)
    ON CREATE SET r.count = 1, r.shows = [$id], r.addedWith = $id
    ON MATCH SET r.count = r.count + 1, r.shows = r.shows + $id
  ```

  `MERGE … ON CREATE SET` also works inside `FOREACH`.
- **A property set to null is not stored.** `CREATE (:X {name: 'a', gone: null, kept: 1})` leaves
  `keys` = `[kept, name]`, and `SET n.kept = null` removes the property. We use it: the loader's
  statements carry two marks (`fetchedAt` on a show, `addedWith` on what a show brought) that are
  null in a full build, so the published store has neither property, and the same statements serve
  both the build and an addition.
- **The schema follows the data both ways.** With one added show, `db.schema.nodeTypeProperties()`
  lists `fetchedAt` and `addedWith`; after the show is taken out, they are gone from it again.
- **Both indexes are current when the write returns.** A vector search with the new show's own
  vector found it first at similarity 1.0, and the full-text index found an artist that had come
  with the show, with no step in between.
- **Labels can be alternatives:** `MATCH (n:Host|Series|Tag|Country|Mood|Style|Genre) WHERE
  n.addedWith IN $ids DETACH DELETE n` (`:Host|Series` counts 186 = 119 + 67).
- **Taking shows out costs more than putting them in:** 64 to 91 ms for one to six shows, nine
  statements, one transaction. Most of it is finding the shared segues to count down.
- **Checked by comparing whole graphs.** `segue/same.py` reads two stores and compares every node by
  its key and every relationship by type, ends and properties. A store with one show added while
  running has the same nodes and relationships as a rebuild that includes the show (ten nodes differ
  in a property that the first writer sets, such as a track's album: `MERGE … ON CREATE` keeps what
  was there). After some twenty additions and removals through the app, the working copy was the
  published graph again, marks included: 94,684 nodes, 495,605 relationships, "The same graph."
- **The file did not grow beyond the first doubling** (note 7): 24.1 MB published, 48.3 MB after
  all of the above.

### 14. A fixed graph with live sessions in it (2026-12-05)

A side trial, not part of Segue: could one store be an agent's fixed knowledge and also take what the
agent observes while it works, session by session? Segue's store stood in for the knowledge (shows
as the texts searched by meaning, artists as the things of the domain). The first round had only
the CLI's help to go on; the points on parts, shared part files and `--wal-dir` came after reading
the documentation's storage pages (store layouts, storage formats, WAL and checkpoints) and trying
what they describe.

- **A store is a `.rl` bundle, a directory, or `:memory:`.** `relate clone data/wren.rl ./base` (1.7 s)
  gives the directory form: `manifest.json`, `nodes/*.parquet`, `relationships/*.parquet`,
  `.relate/schema/schema.cypher` and `wal/`.
- **The graph is held in memory.** Opening loads it: 0.7 s and 375 MB at the peak for the 24 MB
  store, bundle and directory alike. Every process that opens it has its own copy.
- **One graph per store.** `SHOW DATABASES` lists `neo4j` and `system`. `CREATE DATABASE` and
  `CREATE COMPOSITE DATABASE` answer `UnsupportedAdministrationCommand`, and `USE session` answers
  `Graph not found`. Two stores can be open in one process (the base read-only, a `:memory:` one
  beside it), but a statement reads one of them; the join is the application's.
- **`--load` into `:memory:` is read-only.** A `CREATE` after it fails with
  `WriteOnReadOnlyAccessDatabase`. With `--database PATH` the source is cloned to the path first.
- **A checkpoint rewrites the parts whose ids changed, and the part size is a setting.** The target
  is 256 MiB unless `RELATE_SHARD_TARGET_BYTES` says otherwise; it is read at every checkpoint. At
  the default the 24 MB store is one node part and one relationship part, so one added node wrote
  the 15.6 MB node part anew on close (the relationship part stayed; so it went with `--wal-dir`
  elsewhere and `--checkpoint-interval-secs 0` too, because a clean close always checkpoints).
  Cloned with a 1 MiB target the same graph is 45 node parts and 60 relationship parts. 300
  observations then replaced the last part of each kind and added four node parts: 2.0 MB written,
  21.6 MB left alone. New nodes take the ids after the base's, and a relationship from a new node
  to a fixed one leaves the fixed node's part alone. One later checkpoint without the variable
  wrote everything back into two parts (22.2 MB), so every writer needs it.
- **A session can be a directory that shares the base's part files.** A part is named by a hash of
  its content, and the documentation says a checkpoint writes new files and renames them, the
  manifest last. So a session's directory is hard links to the base's parts and copies of
  `manifest.json`, the lock files, `.relate/` and `wal/`: made in 36 ms, opened in 0.7 s like the
  base. After two such sessions, one of them opened again and continued, the base's files had the
  hashes they started with. What the session's directory holds by itself after 350 observations is
  2.33 MB; copied away (44 ms) and put together again from the part list in its manifest (36 ms),
  it opened with the 350 events. Before the first checkpoint the session's own bytes are its log:
  a writer killed after 200 commits left a 2.9 MB log and no new part, and the next read-only open
  replayed it (200 events, 0.8 s). The documentation does not describe stores that share part
  files; this rests on a part never being changed in place. Where the filesystem clones files
  (`cp -c` on APFS: 9 ms for the bundle) a cloned directory does not need that. Each session's
  process still loads the whole graph.
- **`--wal-dir` moves the log; it does not branch the store.** With one writer open on a directory,
  a second writer with its own WAL folder was refused (`storage locked: …/.relate.writer`). After a
  writer with its own WAL folder had closed, the directory's manifest was another one, and a reader
  given a different WAL folder saw the node that writer had made.
- **A directory store can be read beside its writer; a bundle cannot.** While one process wrote an
  event every 250 ms, a second one opened the directory with `read_only=True` and saw the state at
  its open (10 events, and 10 again later). `relate serve --read-only=live` followed the writer: 22,
  28 and 34 events in three questions 1.5 s apart.
- **One vector index can span the fixed and the live part**, with a declared property as the filter.
  Both kinds of node share a label; the index is `FOR (n:Searchable) ON n.embedding WITH [n.scope]`:

  ```cypher
  MATCH (n:Searchable)
  SEARCH n IN (VECTOR INDEX mem_vec FOR vector($v, 384, FLOAT32)
               WHERE n.scope IN ['static', $session] LIMIT 6) SCORE AS score
  ```

  4 ms over 1,306 shows and 420 observations of two sessions; a session never sees the other's.
  With the full-text branch and a walk on into the fixed graph it is one statement of 22 ms.
- **Writing an observation takes 3 ms** (median; 3.9 ms at the 95th percentile): an event with its
  vector, `NEXT` from the event before, the thing it is about, that thing's edge to a fixed node,
  and the scene edge, each observation its own transaction. Everything a session writes carries the
  label `Live` and `scope: <session>`. Saving one session by those two (314 nodes, 913
  relationships, fixed ends named by key) took 102 ms, taking it out 43 ms
  (`MATCH (n:Live {scope: $s}) DETACH DELETE n`), bringing it back from the saved file 192 ms.
  That was in the bundle; on the directory store the same observation took 1.4 ms.

### 15. Many shortest paths in one statement (2026-12-08)

The question was which artists the routes between far-apart artists run through. The procedures page
lists no graph algorithms (no betweenness, no centrality), so it was asked in Cypher, on the store of
8 December (18,754 artists, 225,177 derived edges), through Segue's read-only `cypher` tool.

- **A path selector takes both ends from earlier in the statement.** The patterns page shows it with
  literal ends only. This ran, and gave the same answer twice:

  ```cypher
  MATCH (h:Host)<-[:HOSTED_BY]-(:Show)-[:HAS]->(:Play)-[:BY]->(a:Artist)
  WITH h, a, count(*) AS plays ORDER BY plays DESC, a.key
  WITH h, collect(a)[0] AS a                       // each DJ's most-played artist
  WITH collect(DISTINCT a) AS s
  UNWIND s AS a UNWIND s AS b
  WITH a, b WHERE a <> b
  MATCH p = ANY SHORTEST (a)-[:PLAYED_BEFORE|PLAYED_BEFORE_NO_AUDIO]->{1,12}(b)
  UNWIND nodes(p)[1..-1] AS via
  RETURN via.name AS artist, count(*) AS routes, count(DISTINCT a) AS starts, count(DISTINCT b) AS goals
  ORDER BY routes DESC LIMIT 12
  ```

  11,990 pairs in 1.46 s, about 0.12 ms a path: the single route's speed (note 2) holds when the
  ends come from `UNWIND`. 11,237 of the pairs had a path within 12 edges; most were 3 or 4 apart,
  the farthest 11.
- **`rand()` draws a sample.** `MATCH (a:Artist) WITH a, rand() AS r ORDER BY r LIMIT 100` and the
  same search over 50 by 50 of them took 0.35 s. The sample is too small to rank by: one far-off
  artist in it puts its whole way in at the top, and two runs agree on a few names only.
- **`ALL SHORTEST` over many pairs does not fit.** The 2,500 sampled pairs with `ALL SHORTEST` were
  stopped by our two-second limit on one run, and on the next by Relate: "This statement tried to
  build a single value of 256 MB. This is a safety limit protecting against memory exhaustion (not a
  database limit)", with `--expression-memory-limit` named as the way to raise it. So the count is
  over one shortest path a pair, whichever Relate picks, and not over all of them.

The statement is in the page now, under "Ask the graph" as "Artists that connect the DJs", with
each artist's farthest pair collected in the same statement. That version takes about 1.7 s on the
same store (1.70 and 1.78 s in two starts); it is asked once and kept until shows are added or taken out. It goes through all shows:
kept to `PLAYED_BEFORE` it counted paths through shows that have left a station's archive since the
store was built, since what still plays is a date on the show and not in the edge's type.

## What we would ask for

1. A cheapest path (`ANY CHEAPEST` or a weight function), so that "fewest changes, then shortest" is
   one search and not a search plus a sort.
2. Predicates on the relationship inside the fast shortest path, or a documented list of the forms
   that take it.
3. Nested quantified patterns, even with tight bounds. They would have made the derived edges
   unnecessary for short routes.
4. `EXPLAIN` that tells the fast shortest path from the slow one. The plan is there to read (note 6),
   but it is the same for a form that takes 0.14 ms and for one that does not finish.
5. Compaction from the package, or a file that does not double at the first small write. Today the
   way back to 24 MB is `relate clone`, which needs the CLI (note 7).
6. A fixed graph that many sessions share in memory: a second graph that a statement can read
   together with the first, or `--load` into a `:memory:` store that takes writes. On disk sessions
   can share a base's part files already, by links we make ourselves; a documented way to start a
   store from another store's parts would make that half official. In memory every open store is a
   whole copy (note 14).
7. Betweenness, or any centrality, as a procedure. One shortest path a pair over a chosen set of
   ends is an approximation we can write ourselves (note 15); the real one we cannot.
