"""What an open page is told while the app runs.

An agent's call goes to every open page as a server-sent event, and the page shows who called and
what. It does nothing else with it: a page may be open in several browsers, or in none the person
is looking at, so an agent does not steer it. What the graph holds is another matter: when likes or
shows are written, every page is told, and reads them again. All of it is kept in memory, for as
long as the process runs.
"""

import asyncio
import json
import time
from urllib.parse import urlencode

pages: set[asyncio.Queue] = set()  # one queue per open page
last_call: dict | None = None      # the latest call by an agent
address = ""                       # where the page is served, for the links an agent is given


def caller(ctx) -> str:
    """A label for the agent that called, from what its client says about itself. Not an identity."""
    params = getattr(ctx.session, "client_params", None)
    info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
    if info is not None and getattr(info, "name", ""):
        return info.name
    agent = (ctx.headers or {}).get("user-agent", "")
    return agent.split("/")[0].split(" ")[0] or "an agent"


def text_of(tool: str, *args, **options) -> str:
    """The call as one would write it: route("alice coltrane", "little simz", playable_only=True)."""
    parts = [json.dumps(a, ensure_ascii=False) for a in args]
    parts += [f"{name}={value!r}" for name, value in options.items() if value]
    return f"{tool}({', '.join(parts)})"


def link(journey: dict) -> str:
    """The page's address for a journey ({from, to, playable}, artist keys): what an agent hands the
    person who wants to see a route or hear it. The page keeps to shows that still play unless the
    address says otherwise, as web/app.js reads it."""
    query = urlencode({"from": journey["from"], "to": journey["to"], **({} if journey["playable"] else {"playable": "0"})})
    return f"{address}/#{query}"


def called(tool: str, text: str, by: str, journey: dict | None = None) -> dict:
    """Notes an agent's call and tells every open page, which shows it. `journey` is a route the
    call found ({from, to, playable}, artist keys): the page offers it on a click."""
    global last_call
    last_call = {"type": "call", "tool": tool, "text": text, "by": by, "at": int(time.time() * 1000), "journey": journey}
    for queue in pages:
        queue.put_nowait(last_call)
    return last_call


def tell(event: dict) -> None:
    """Tells every open page something that is not a call: that the likes have changed."""
    for queue in pages:
        queue.put_nowait(event)


async def events():
    """One page's stream: first what the last call was, then every call as it comes."""
    queue: asyncio.Queue = asyncio.Queue()
    pages.add(queue)
    try:
        yield {"data": json.dumps({"type": "hello", "call": last_call})}
        while True:
            yield {"data": json.dumps(await queue.get())}
    finally:
        pages.discard(queue)

