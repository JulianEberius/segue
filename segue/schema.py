"""The graph's schema, as the store itself describes it: every label, every relationship type
between two labels, their properties, their indexes and how many there are of each. The page draws
it as a diagram and shows the statements it came from.

    uv run python -m segue.schema        # the schema as JSON

Labels and how they are joined come from `db.schema.visualization()`, properties from
`db.schema.nodeTypeProperties()` and `db.schema.relTypeProperties()`, indexes from `SHOW INDEXES`.

The counts are one small statement per label and per arrow. Relate 1.5 answers a statement that
returns nothing but the count of one label, or of one type between two labels, in under 0.1 ms
without walking them (EXPLAIN gives the exact number as a "measured" estimate). The obvious single
pass, `MATCH (a)-[r]->(b) RETURN labels(a)[0], type(r), labels(b)[0], count(*)`, walks every
relationship (0.7 s for the half million here), and it is only right while every node has one label.
"""

import json
import re

from .ask import timed

# The shortcut edges the loader derives from the plays (segue/load.py). Nothing in the store tells
# them from the edges that came with the data, so this one list is kept by hand.
DERIVED = {"SEGUED_INTO", "PLAYED_BEFORE", "PLAYED_BEFORE_NO_AUDIO"}
# What Segue itself writes while it runs (segue/likes.py). The label and the type are in the schema
# from the first like on.
WRITTEN = {"LIKED"}

# The two LOOKUP indexes are over all labels and over all types. They say nothing about this
# graph, so the statement leaves them out.
INDEXES = """SHOW INDEXES YIELD name, type, entityType, labelsOrTypes, properties, owningConstraint
WHERE type <> 'LOOKUP'"""

_schema: dict | None = None


def name(text: str) -> str:
    """A label or type as Cypher writes it: in backticks where it is not one plain word."""
    return text if re.fullmatch(r"[A-Za-z_]\w*", text) else "`" + text.replace("`", "``") + "`"


def note(properties: dict, row: dict) -> None:
    """Takes one row of the two procedures that list properties. A row without a property name
    says that the label or type has none. Every type reads "STRING NOT NULL": the procedures
    describe the values that are there, and whether a property is always there is `mandatory`."""
    if row["propertyName"] is None:
        return
    seen = properties.setdefault(row["propertyName"], {"name": row["propertyName"], "types": [], "mandatory": True})
    seen["types"] = sorted({*seen["types"], *(kind.replace(" NOT NULL", "") for kind in row["propertyTypes"])})
    seen["mandatory"] = seen["mandatory"] and bool(row["mandatory"])


def read(db) -> dict:
    statements = []

    def ask(what: str, cypher: str) -> list[dict]:
        found, ms = timed(db, cypher, {})
        statements.append({"what": what, "cypher": cypher, "ms": ms})
        return found

    # One node per label and one relationship per type between two labels. None of them is in
    # the graph: their ids are negative, and a relationship names its two ends by those ids.
    drawn = ask("labels and how they are joined", "CALL db.schema.visualization()")[0]
    label_of = {node.id: node.labels[0] for node in drawn["nodes"]}
    labels = sorted(label_of.values())
    arrows = sorted({(label_of[r.start_node], r.type, label_of[r.end_node]) for r in drawn["relationships"]})

    of_label: dict[str, dict] = {}
    for row in ask("the properties of each label, with their types", "CALL db.schema.nodeTypeProperties()"):
        for label in row["nodeLabels"]:
            note(of_label.setdefault(label, {}), row)
    # Properties are listed per type, not per pair of labels: a type between several pairs
    # (BY, from a play and from a track) shows the same ones on each of its arrows.
    of_type: dict[str, dict] = {}
    for row in ask("the properties of each relationship type", "CALL db.schema.relTypeProperties()"):
        note(of_type.setdefault(row["relType"].strip("[]:`"), {}), row)

    indexes: dict[tuple, list] = {}
    for row in ask("the indexes, without the two over all labels and all types", INDEXES):
        for owner in row["labelsOrTypes"] or []:
            indexes.setdefault((row["entityType"], owner), []).append(
                {"name": row["name"], "type": row["type"], "properties": row["properties"] or [],
                 "unique": row["owningConstraint"] is not None})

    # The counts. Each statement returns the count and nothing else: with one more column, even
    # a constant, Relate walks what it counts (14 ms for one arrow instead of 0.1).
    nodes = []
    for label in labels:
        count = ask(f"how many {label} nodes there are", f"MATCH (n:{name(label)}) RETURN count(n) AS count")[0]["count"]
        nodes.append({"label": label, "count": count, "properties": list(of_label.get(label, {}).values()),
                      "indexes": indexes.get(("NODE", label), [])})
    relationships = []
    for start, kind, end in arrows:
        count = ask(f"how many {kind} relationships go from {start} to {end}",
                    f"MATCH (:{name(start)})-[r:{name(kind)}]->(:{name(end)}) RETURN count(r) AS count")[0]["count"]
        if count:
            relationships.append({"type": kind, "from": start, "to": end, "count": count,
                                  "properties": list(of_type.get(kind, {}).values()),
                                  "indexes": indexes.get(("RELATIONSHIP", kind), []), "derived": kind in DERIVED, "written": kind in WRITTEN})

    return {"nodes": nodes, "relationships": relationships, "statements": statements,
            "cypher": "\n".join(f"{s['cypher']}\n;" for s in statements),
            "ms": round(sum(s["ms"] for s in statements), 2)}


def schema(db) -> dict:
    """The schema with its counts, and the statements that gave it. Asked once, and again after a
    like: nothing else changes the store while the app runs."""
    global _schema
    if _schema is None:
        _schema = read(db)
    return _schema


def forget() -> None:
    """The store has been written to: the next look at the schema asks it again."""
    global _schema
    _schema = None


def main():
    import relate

    db = relate.connect("data/wren.rl", read_only=True)
    print(json.dumps(schema(db), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
