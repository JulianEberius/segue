"""Says whether two stores hold the same graph: every node by its key, every relationship by its
type, its two ends and its properties.

    uv run python -m segue.same data/wren.rl other.rl [--any-moment] [--with-marks] [--no-likes]

It is how the claim is checked that a show added while Segue runs (segue/ingest.py) is the show a
rebuild would have made, and that taking it out again leaves the graph as it was.

`--any-moment` reads PLAYED_BEFORE_NO_AUDIO as PLAYED_BEFORE: which of the two an excerpt gets
depends on the moment the store was built. Without `--with-marks`, what an addition leaves to be
told apart by (`fetchedAt`, `addedWith`) is not compared. `--no-likes` leaves out the listener and
the likes, which only a working copy has. Vectors are compared by whether they are there.
"""

import argparse
import sys
from collections import Counter

import relate

# What names a node of each label.
KEYS = {"Station": ("id",), "Series": ("key",), "Host": ("key",), "Show": ("id",), "Track": ("key",),
        "Artist": ("key",), "Tag": ("name",), "Country": ("code",), "Genre": ("name",), "Mood": ("name",),
        "Style": ("name",), "Play": ("show", "pos"), "Listener": ("name",)}
MARKS = {"fetchedAt", "addedWith"}


def plain(value):
    if isinstance(value, relate.Vector):
        return "a vector"
    if isinstance(value, list):
        return tuple(sorted(plain(item) for item in value))     # SEGUED_INTO.shows is a set of shows
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def graph(path: str, any_moment: bool = False, with_marks: bool = False, no_likes: bool = False):
    """({node: properties}, Counter of relationships) of the store at `path`."""
    db = relate.connect(path, read_only=True)
    keep = (lambda name: True) if with_marks else (lambda name: name not in MARKS)
    names, nodes = {}, {}
    for row in db.execute("MATCH (n) RETURN elementId(n) AS id, n"):
        label = sorted(row["n"].labels)[0]
        properties = dict(row["n"].properties)
        name = (label, *(properties.get(key) for key in KEYS.get(label, ())))
        names[row["id"]] = name
        if no_likes and label == "Listener":
            continue
        if name in nodes:
            raise SystemExit(f"{path}: two nodes are {name}")
        nodes[name] = frozenset((key, plain(value)) for key, value in properties.items() if keep(key))
    relationships = Counter()
    for row in db.execute("MATCH (a)-[r]->(b) RETURN elementId(a) AS a, type(r) AS type, properties(r) AS p, elementId(b) AS b"):
        kind = "PLAYED_BEFORE" if any_moment and row["type"] == "PLAYED_BEFORE_NO_AUDIO" else row["type"]
        if no_likes and kind == "LIKED":
            continue
        relationships[(kind, names[row["a"]], names[row["b"]],
                       frozenset((key, plain(value)) for key, value in row["p"].items() if keep(key)))] += 1
    db.close()
    return nodes, relationships


def differences(a, b) -> list[str]:
    (nodes_a, rels_a), (nodes_b, rels_b) = a, b
    said = []

    def tell(what: str, items: list, kind):
        if not items:
            return
        by = Counter(kind(item) for item in items)
        said.append(f"{len(items)} {what}: " + ", ".join(f"{n} {k}" for k, n in by.most_common()))
        said.extend(f"    {item}" for item in items[:3])

    tell("nodes only in the first", [n for n in nodes_a if n not in nodes_b], lambda n: n[0])
    tell("nodes only in the second", [n for n in nodes_b if n not in nodes_a], lambda n: n[0])
    tell("nodes with other properties", [(n, sorted(nodes_a[n] ^ nodes_b[n], key=str)) for n in nodes_a
                                         if n in nodes_b and nodes_a[n] != nodes_b[n]], lambda item: item[0][0])
    tell("relationships only in the first", list((rels_a - rels_b).elements()), lambda r: r[0])
    tell("relationships only in the second", list((rels_b - rels_a).elements()), lambda r: r[0])
    return said


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("first")
    parser.add_argument("second")
    parser.add_argument("--any-moment", action="store_true")
    parser.add_argument("--with-marks", action="store_true")
    parser.add_argument("--no-likes", action="store_true")
    args = parser.parse_args()
    options = (args.any_moment, args.with_marks, args.no_likes)
    a, b = graph(args.first, *options), graph(args.second, *options)
    said = differences(a, b)
    for (nodes, rels), path in ((a, args.first), (b, args.second)):
        print(f"{path}: {len(nodes):,} nodes, {sum(rels.values()):,} relationships")
    if said:
        print("\n".join(said))
        sys.exit(1)
    print("The same graph.")


if __name__ == "__main__":
    main()
