"""Turning what was said into vectors, without ever making anyone wait.

Embedding is not on the path of a reply. A turn is written to the conversation
store immediately; some seconds later a background worker picks up whatever has
not been embedded yet and does it in one batch.

Batching matters more than it looks. Measured here, a single text costs about
4.2 seconds and twenty cost 2.5 — almost all of it is per-request overhead, so
embedding one turn at a time would burn thirty times the work for the same
result. The worker therefore waits, gathers, and goes once.
"""

from __future__ import annotations

import asyncio
import threading

import httpx

from . import conversations
from .settings import settings

MODEL = "nomic-embed-text"
DIMS = 768

# nomic was trained with task prefixes and is measurably worse without them.
# Stored turns are documents; a question asked of the pool is a query.
DOC_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "

BATCH = 24
IDLE_SECONDS = 20.0

# Long enough to finish a batch, short enough that the embedder does not squat
# on video memory the reasoning model needs.
KEEP_ALIVE = "30s"

_worker: asyncio.Task | None = None
_lock = threading.Lock()


def host() -> str:
    from .llm.ollama_provider import fast_host

    return fast_host(settings.get("llm.ollama.host") or "http://127.0.0.1:11434")


async def embed(texts: list[str], *, as_query: bool = False) -> list[list[float]]:
    """Embed a batch. Returns [] rather than raising — this is never critical."""
    if not texts:
        return []
    prefix = QUERY_PREFIX if as_query else DOC_PREFIX
    payload = {
        "model": MODEL,
        "input": [prefix + t for t in texts],
        "keep_alive": KEEP_ALIVE,
    }
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            response = await client.post(f"{host()}/api/embed", json=payload)
            if response.status_code != 200:
                print(f"[embeddings] {MODEL} returned {response.status_code}")
                return []
            return response.json().get("embeddings", [])
    except Exception as exc:
        print(f"[embeddings] could not embed: {exc}")
        return []


async def available() -> bool:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{host()}/api/tags")
            names = {m.get("name", "") for m in response.json().get("models", [])}
        return any(n.startswith(MODEL) for n in names)
    except Exception:
        return False


async def drain(limit: int = 200) -> int:
    """Embed everything outstanding. Returns how many were done."""
    pending = await asyncio.to_thread(conversations.store.pending_vectors, limit)
    if not pending:
        return 0

    done = 0
    for start in range(0, len(pending), BATCH):
        chunk = pending[start:start + BATCH]
        vectors = await embed([text for _, text in chunk])
        if len(vectors) != len(chunk):
            break
        for (turn_id, _), vector in zip(chunk, vectors):
            await asyncio.to_thread(conversations.store.store_vector, turn_id, MODEL, vector)
            done += 1
    if done:
        print(f"[embeddings] embedded {done} turn(s)")
    return done


async def _loop() -> None:
    while True:
        await asyncio.sleep(IDLE_SECONDS)
        if not settings.get("insight.enabled", True):
            continue
        try:
            await drain()
        except Exception as exc:
            print(f"[embeddings] worker error: {exc}")


def start() -> None:
    """Run the background worker for the life of the process."""
    global _worker
    with _lock:
        if _worker is None or _worker.done():
            _worker = asyncio.create_task(_loop())


async def search(query: str, limit: int = 8) -> list[dict]:
    """The turns most like a question, by cosine similarity."""
    import numpy as np

    meta, matrix = await asyncio.to_thread(conversations.store.vectors)
    if not meta:
        return []

    vectors = await embed([query], as_query=True)
    if not vectors:
        return []

    q = np.asarray(vectors[0], dtype=np.float32)
    q /= (np.linalg.norm(q) or 1.0)
    norms = np.linalg.norm(matrix, axis=1)
    norms[norms == 0] = 1.0
    scores = (matrix @ q) / norms

    order = np.argsort(-scores)[:limit]
    return [{**meta[i], "score": float(scores[i])} for i in order]


async def themes(count: int = 8, minimum: int = 3) -> list[dict]:
    """Group everything asked into themes, without being told what to look for.

    Plain k-means over the pool. Nothing is labelled in advance: the label of a
    theme is simply the question closest to its centre, which is usually a
    recognisable example of the thing.
    """
    import numpy as np

    meta, matrix = await asyncio.to_thread(conversations.store.vectors)
    if len(meta) < minimum * 2:
        return []

    x = matrix / (np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-9)
    k = max(2, min(count, len(meta) // minimum))

    # k-means++ style seeding, then a fixed number of passes. Deterministic
    # seeding keeps the themes stable between refreshes.
    rng = np.random.default_rng(0)
    centres = [x[rng.integers(len(x))]]
    for _ in range(k - 1):
        d = np.min(1 - np.stack([x @ c for c in centres], axis=1), axis=1)
        total = d.sum()
        probs = d / total if total > 0 else None
        centres.append(x[rng.choice(len(x), p=probs)])
    centres = np.stack(centres)

    labels = np.zeros(len(x), dtype=int)
    for _ in range(25):
        labels = np.argmax(x @ centres.T, axis=1)
        moved = False
        for i in range(k):
            members = x[labels == i]
            if len(members) == 0:
                continue
            centre = members.mean(axis=0)
            centre /= (np.linalg.norm(centre) or 1.0)
            if not np.allclose(centre, centres[i]):
                centres[i] = centre
                moved = True
        if not moved:
            break

    out = []
    for i in range(k):
        idx = np.where(labels == i)[0]
        if len(idx) < minimum:
            continue
        similarity = x[idx] @ centres[i]
        centre_idx = idx[int(np.argmax(similarity))]
        out.append({
            "label": meta[centre_idx]["text"][:70],
            "count": int(len(idx)),
            "examples": [meta[j]["text"][:90] for j in idx[np.argsort(-similarity)[:3]]],
            "last_at": max(meta[j]["at"] for j in idx),
        })
    return sorted(out, key=lambda t: -t["count"])
