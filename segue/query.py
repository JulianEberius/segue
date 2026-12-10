"""One read-only statement of Cypher, for an agent that wants to ask the graph in its own words.

    uv run python -m segue.query "MATCH (h:Host)<-[:HOSTED_BY]-(s:Show) RETURN h.name, count(s) AS shows ORDER BY shows DESC LIMIT 5"

Relate says what a statement would do before it runs: `EXPLAIN` plans it without running it, and the
summary's `query_type` is `r` for a statement that only reads (`rw` for one that writes, `LOAD CSV`
included, and `s` for one that changes the schema). Only `r` is run, under a time limit that the
connection enforces, and the rows are cut to a number an agent can read.
"""

import json
import re
import sys
import time
from datetime import date, datetime, time as clock

import relate

SECONDS = 2.0     # the store answers one question at a time: a statement may hold it this long
MOST_ROWS = 200
LONG = 400        # characters of a text, entries of a list

_PREFIX = re.compile(r"^\s*(EXPLAIN|PROFILE)\b", re.IGNORECASE)


def plain(value):
    """A value from a row as JSON can carry it: nodes and relationships as their properties, vectors
    as a note of their size, long texts and lists cut."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= LONG else value[:LONG] + "…"
    if isinstance(value, (datetime, date, clock)):
        return value.isoformat()
    if isinstance(value, relate.Node):
        return {"labels": list(value.labels), **plain(dict(value.properties))}
    if isinstance(value, relate.Relationship):
        return {"type": value.type, **plain(dict(value.properties))}
    if isinstance(value, relate.Vector):
        return f"a vector of {value.dimension} numbers"
    if hasattr(value, "nodes") and hasattr(value, "relationships"):     # a path
        return {"nodes": [plain(n) for n in value.nodes], "relationships": [plain(r) for r in value.relationships]}
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        if len(value) > 32 and all(isinstance(item, (int, float)) for item in value):
            return f"a list of {len(value)} numbers"
        return [plain(item) for item in value[:LONG]]
    return str(value)


def read(db, statement: str, params: dict | None = None, limit: int = 50) -> dict:
    """Runs a statement if it only reads. Returns its rows, or the reason it was not run."""
    statement = statement.strip().rstrip(";").strip()
    params = params or {}
    limit = max(1, min(int(limit), MOST_ROWS))
    if not statement:
        return {"ok": False, "reason": "no statement"}
    try:
        planned = db.execute("EXPLAIN " + _PREFIX.sub("", statement, count=1), params)
        list(planned)
        kind = planned.consume().query_type
    except relate.Error as error:
        return {"ok": False, "reason": str(error)}
    if kind != "r":
        what = {"rw": "it writes to the graph", "w": "it writes to the graph", "s": "it changes the schema"}.get(kind, f"its type is {kind}")
        return {"ok": False, "reason": f"Only statements that read are run here, and {what}."}
    db.statement_timeout = SECONDS
    started = time.perf_counter()
    try:
        cursor = db.execute(statement, params)
        found, more = [], False
        for row in cursor:
            if len(found) == limit:
                more = True
                break
            found.append(plain(dict(row)))
        summary = cursor.consume() if not more else None
    except relate.Error as error:
        return {"ok": False, "reason": str(error)}
    finally:
        db.statement_timeout = None
    out = {"ok": True, "rows": found, "ms": round((time.perf_counter() - started) * 1000, 2)}
    if more:
        out["note"] = f"Cut at {limit} rows; there are more. Add a LIMIT, or ask for up to {MOST_ROWS}."
    if summary is not None and _PREFIX.match(statement) and summary.plan:
        out["plan"] = summary.plan
    return out


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    db = relate.connect("data/wren.rl", read_only=True)
    print(json.dumps(read(db, sys.argv[1]), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
