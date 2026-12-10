"""The store, opened once and used from one thread.

A Relate connection only works on the thread that opened it, so every query runs on one worker
thread and the async routes and tools wait for it there.

Segue never writes to the published store, `data/wren.rl`. On the first start it copies that file
to a working copy beside it (`data/wren.local.rl`, not in git) and opens the copy writable: likes are
written there. When the published store is newer than the copy (rebuilt, or pulled), the copy is
made afresh and the likes are carried over by track key. Deleting the copy resets the likes.

A writable connection excludes every other open of the same file. If the working copy is held by
another Segue, this one opens the published store read-only instead and says so: everything works
but likes.

`read_only` asks for exactly that from the start: a Segue that many people open (`segue --read-only`)
makes no working copy and writes nothing, so every visitor sees the store as it was published.
"""

import asyncio
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import relate

# What Segue adds to the graph it was given.
OWN_SCHEMA = ["CREATE CONSTRAINT listener_name IF NOT EXISTS FOR (n:Listener) REQUIRE n.name IS UNIQUE"]

KEPT = "MATCH (l:Listener)-[r:LIKED]->(t:Track) RETURN l.name AS listener, t.key AS track, toString(r.at) AS at, r.via AS via"
CARRY = """UNWIND $likes AS like
MATCH (t:Track {key: like.track})
MERGE (l:Listener {name: like.listener})
MERGE (l)-[r:LIKED]->(t)
  ON CREATE SET r.at = datetime(like.at), r.via = like.via
RETURN count(r) AS kept"""


def working_copy(source: Path) -> Path:
    return source.with_name(source.stem + ".local" + source.suffix)


class Store:
    def __init__(self, source: Path, working: Path | None = None):
        self.source = Path(source)
        self.working = Path(working) if working else working_copy(self.source)
        self.read_only = False      # asked for: the published store, and nothing is written
        self.writable = False
        self.note = ""              # why likes cannot be written, when they cannot
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="store")
        self._db = None

    def _fresh_copy(self) -> list[dict] | None:
        """Makes the working copy if there is none or the published store is newer. Returns the likes
        the old copy held, to write into the new one."""
        if not self.working.exists():
            shutil.copyfile(self.source, self.working)
            return None
        if self.source.stat().st_mtime <= self.working.stat().st_mtime:
            return None
        old = relate.connect(str(self.working), read_only=True)
        try:
            likes = [dict(row) for row in old.execute(KEPT)]
        except relate.Error:        # a copy from before likes existed
            likes = []
        old.close()
        shutil.copyfile(self.source, self.working)
        return likes

    def _open(self):
        if self._db is not None:
            return self._db
        if self.read_only:
            self.note = "started with --read-only"
            self._db = relate.connect(str(self.source), read_only=True)
            return self._db
        try:
            likes = self._fresh_copy()
            db = relate.connect(str(self.working))
            for statement in OWN_SCHEMA:
                db.execute(statement)
            if likes:
                kept = list(db.execute(CARRY, {"likes": likes}))[0]["kept"]
                print(f"The published store is newer than the working copy: made it afresh and kept "
                      f"{kept} of {len(likes)} likes.")
            self.writable = True
        except (relate.Error, OSError) as error:
            self.note = f"{type(error).__name__}: {error}"
            print(f"Cannot open {self.working} for writing ({self.note}). Opening {self.source} "
                  f"read-only: everything works but likes.", file=sys.stderr)
            db = relate.connect(str(self.source), read_only=True)
        self._db = db
        return db

    async def call(self, function, *args, **kwargs):
        """Runs `function(db, *args, **kwargs)` on the store's thread."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._thread, lambda: function(self._open(), *args, **kwargs))

    async def open(self) -> bool:
        """Opens the store now, not at the first question. Says whether likes can be written."""
        await self.call(lambda db: None)
        return self.writable

    def close(self):
        """Closes the store on its own thread, so the working copy is left checkpointed."""
        def shut():
            if self._db is not None:
                self._db.close()
                self._db = None
        self._thread.submit(shut).result()
