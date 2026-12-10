"""Show embeddings for "more like this", from a small English model that runs anywhere (ONNX on the CPU).

    uv run python -m segue.embed "something mellow with Brazilian jazz"    # nearest shows in data/wren.rl

The model (BAAI/bge-small-en-v1.5, 384 dimensions, 64 MB) is in the repository, in data/model, and is
loaded from there without the network. If that folder is incomplete it is fetched from Hugging Face
into data/cache/models instead. Vectors are cached by the hash of the text they were made from, so a
rebuild only embeds shows that are new or whose profile changed.

The app loads the model in the background when it starts (`load_in_background`). Until it is `ready`,
the app searches by words alone and does not wait.
"""

import hashlib
import json
import os
import sys
import threading
import time

MODEL = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
# Next to the store, wherever Segue is started from.
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
# The model's files as fastembed fetches them (Qdrant/bge-small-en-v1.5-onnx-Q), kept in the repository.
MODEL_DIR = os.path.join(DATA_DIR, "model")
MODEL_FILES = ("model_optimized.onnx", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "config.json")

_model = None
_lock = threading.Lock()  # the app asks from several threads; the model is loaded once and used by one at a time


def model():
    global _model
    with _lock:
        if _model is None:
            from fastembed import TextEmbedding

            if is_shipped():
                _model = TextEmbedding(MODEL, specific_model_path=MODEL_DIR)
            else:
                _model = TextEmbedding(MODEL, cache_dir=os.path.join(CACHE_DIR, "models"))
        return _model


def is_shipped() -> bool:
    """Whether the model's files are in data/model, as they are in the repository."""
    return all(os.path.isfile(os.path.join(MODEL_DIR, name)) for name in MODEL_FILES)


def is_here() -> bool:
    """Whether the model is on this machine, so that loading it needs no download."""
    folder = os.path.join(CACHE_DIR, "models")
    return is_shipped() or (os.path.isdir(folder) and any(os.scandir(folder)))


_loading: threading.Thread | None = None
_failed_at = 0.0
RETRY_AFTER = 60  # seconds before a failed load (no network, say) is tried again


def ready() -> bool:
    """Whether a text can be turned into a vector without waiting."""
    return _model is not None


def pending() -> bool:
    """Whether the model is being loaded, or fetched, right now."""
    return _loading is not None and _loading.is_alive()


def load_in_background() -> None:
    """Starts loading the model, unless it is loaded, on its way, or failed to load a moment ago."""
    global _loading

    def load():
        global _failed_at
        try:
            model()
        except Exception as error:  # whatever the model or its download raises: searches go on by words
            _failed_at = time.time()
            print(f"No embedding model, searching by words only: {type(error).__name__}: {error}", file=sys.stderr)

    if ready() or pending() or time.time() - _failed_at < RETRY_AFTER:
        return
    _loading = threading.Thread(target=load, daemon=True)
    _loading.start()


def show_text(show: dict) -> str:
    """What a show is embedded from: the curator's summary, its styles and its moods."""
    parts = [show.get("summary") or ""]
    if show.get("styles"):
        parts.append("Styles: " + ", ".join(show["styles"]) + ".")
    if show.get("moods"):
        parts.append("Mood: " + ", ".join(show["moods"]) + ".")
    return " ".join(p for p in parts if p).strip()


def station_text(show: dict) -> str:
    """What a show without the curator's words is embedded from (one fetched straight from its
    station): its title, what the station says about it, and whom it played."""
    names = list(dict.fromkeys(play["credit"] for play in show["plays"]))[:15]
    tags = show.get("stationTags") or []
    parts = [show["title"] + ".", (show.get("description") or "").strip(),
             ("Tags: " + ", ".join(tags) + ".") if tags else "",
             ("Played " + ", ".join(names) + ".") if names else ""]
    return " ".join(part for part in parts if part)


def show_vectors(shows: list[dict], cache_file: str = os.path.join(CACHE_DIR, "show-vectors.json")) -> dict:
    """{show id: [384 floats]} for every show; embeds only what the cache lacks."""
    cache = {}
    if os.path.exists(cache_file):
        stored = json.load(open(cache_file))
        if stored.get("model") == MODEL:
            cache = stored["vectors"]
    wanted, todo = {}, []
    for s in shows:
        text = show_text(s) or station_text(s)
        if not text:
            continue
        digest = hashlib.sha1(text.encode()).hexdigest()
        key = str(s["id"])
        wanted[key] = digest
        if cache.get(key, {}).get("hash") != digest:
            todo.append((key, digest, text))
    if todo:
        started = time.time()
        vectors = model().passage_embed([text for _, _, text in todo])
        for (key, digest, _), v in zip(todo, vectors):
            cache[key] = {"hash": digest, "v": [round(float(x), 6) for x in v]}
        print(f"embedded {len(todo)} shows with {MODEL} in {time.time() - started:.1f}s")
    cache = {k: v for k, v in cache.items() if k in wanted}
    os.makedirs(os.path.dirname(cache_file), exist_ok=True)
    with open(cache_file, "w") as f:
        json.dump({"model": MODEL, "vectors": cache}, f, separators=(",", ":"))
    return {int(k): v["v"] for k, v in cache.items()}


def passage_vector(text: str) -> list[float]:
    """A text that is searched for (a show's description), as a vector."""
    m = model()
    with _lock:
        return [round(float(x), 6) for x in next(iter(m.passage_embed([text])))]


def query_vector(question: str) -> list[float]:
    """A question as a vector (bge adds its query instruction for retrieval)."""
    m = model()
    with _lock:
        return [float(x) for x in next(iter(m.query_embed(question)))]


def main():
    import relate

    question = " ".join(sys.argv[1:]) or "something mellow with Brazilian jazz for a Sunday morning"
    db = relate.connect("data/wren.rl", read_only=True)
    rows = db.execute(
        f"""MATCH (s:Show)
        SEARCH s IN (VECTOR INDEX show_vec FOR vector($v, {DIMENSIONS}, FLOAT32) LIMIT 8) SCORE AS sim
        RETURN s.title AS show, s.station AS station, round(sim, 3) AS sim, s.styles AS styles""",
        {"v": query_vector(question)},
    )
    for r in rows:
        print(f"{r['sim']:.3f}  {r['show']} ({r['station']})  {r['styles'][:70]}")


if __name__ == "__main__":
    main()
