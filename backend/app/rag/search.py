"""The Rag service: ``search(query, k, entity_id)`` -> list[RagHit].

This is the ``Rag`` interface from the Sprint 2 contract pack (Appendix C). Member 4's
``answer`` node calls it through the registry; the conversation API never calls it directly.

``get_rag()`` picks the implementation:
* USE_REAL_RAG=1 -> pgvector (DATABASE_URL) + Gemini (GEMINI_API_KEY). Run ingest_docs first.
* otherwise      -> in-memory index built from data/docs with the offline HashEmbedder.
  Same answers shape, no key and no database needed (dev, tests, demo fallback).
"""

from __future__ import annotations

import os

# Thread-local storage for cache hit status
import threading
from functools import lru_cache
from pathlib import Path

from app.core.cache import get_cache, record_hit, record_miss
from app.core.switches import use_real
from app.rag.docs import chunk_doc, load_docs
from app.rag.embeddings import Embedder, GeminiEmbedder, HashEmbedder
from app.rag.models import RagHit
from app.rag.store import InMemoryStore, PgVectorStore, VectorStore

_context = threading.local()


def get_last_cache_status() -> bool:
    """Get cache hit status from last search() call in this thread."""
    return getattr(_context, "cache_hit", False)


def _set_cache_status(hit: bool) -> None:
    """Store cache hit status for this thread."""
    _context.cache_hit = hit

DOCS_ROOT = Path(
    os.getenv("RAG_DOCS_DIR") or Path(__file__).resolve().parents[3] / "data" / "docs"
)


class Rag:
    def __init__(self, store: VectorStore, embedder: Embedder, *, min_score: float = 0.0):
        self.store = store
        self.embedder = embedder
        self.min_score = min_score

    def search(
        self,
        query: str,
        k: int = 4,
        entity_id: str | None = None,
        doc_type: str | None = None,
    ) -> list[RagHit]:
        """Top-``k`` chunks for ``query``. ``entity_id`` limits to one area/developer.

        Hits under ``min_score`` are dropped, so "nothing relevant" comes back as an empty
        list and the agent can say it does not know instead of guessing.
        
        Cache hit status is stored in thread-local context, accessible via get_last_cache_status().
        """
        q = (query or "").strip()
        if not q:
            _set_cache_status(False)
            return []
        
        # Try cache first
        cache = get_cache()
        data_version = self.store.get_data_version()
        query_params = {
            "query": q,
            "k": k,
            "entity_id": entity_id,
            "doc_type": doc_type,
        }
        
        cached = cache.get(data_version, query_params)
        if cached is not None:
            record_hit()
            _set_cache_status(True)
            # Reconstruct RagHit objects from cached dicts
            return [RagHit(**hit) for hit in cached]
        
        # Cache miss: compute result
        record_miss()
        _set_cache_status(False)
        vector = self.embedder.embed([q])[0]
        hits = self.store.search(vector, max(1, k), entity_id=entity_id, doc_type=doc_type)
        filtered = [h for h in hits if h.score >= self.min_score]
        
        # Store in cache
        cache.set(data_version, query_params, [h.model_dump() for h in filtered])
        
        return filtered


def sources_for(hits: list[RagHit]) -> list[dict[str, str]]:
    """The chips for a chat reply: one ``{title, url}`` per distinct source, best hit first.

    The agent puts this list in ``ChatMessage.sources`` next to the answer it wrote from ``hits``.
    Two chips never share a URL (ignoring "#section", a trailing "/" and letter case) or a
    title (ignoring spaces and case): two pages of one profile showed the same chip twice.
    """
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[dict[str, str]] = []
    for h in hits:
        title = h.source_title or h.title or h.source_url
        url_key, title_key = _url_key(h.source_url), _title_key(title)
        if url_key in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(url_key)
        seen_titles.add(title_key)
        out.append({"title": title, "url": h.source_url})
    return out


def _url_key(url: str) -> str:
    return (url or "").split("#", 1)[0].strip().rstrip("/").casefold()


def _title_key(title: str) -> str:
    return " ".join((title or "").split()).casefold()


def build_memory_index(root: Path = DOCS_ROOT, embedder: Embedder | None = None,
                       *, include_drafts: bool = False) -> InMemoryStore:
    embedder = embedder or HashEmbedder()
    docs, _ = load_docs(root, include_drafts=include_drafts)
    chunks = [c for d in docs for c in chunk_doc(d)]
    vectors = embedder.embed([c.embed_input() for c in chunks]) if chunks else []
    for c, v in zip(chunks, vectors, strict=True):
        c.embedding = v
    store = InMemoryStore()
    store.upsert(chunks, embedder.name)
    return store


@lru_cache(maxsize=1)
def get_rag() -> Rag:
    min_score = float(os.getenv("RAG_MIN_SCORE") or 0.0)  # empty in .env = keep all hits
    if use_real("USE_REAL_RAG"):
        return Rag(PgVectorStore(), GeminiEmbedder(), min_score=min_score)
    embedder = HashEmbedder()
    return Rag(build_memory_index(DOCS_ROOT, embedder), embedder, min_score=min_score)
