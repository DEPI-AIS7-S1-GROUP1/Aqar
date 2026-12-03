"""RAG search endpoint for testing and benchmarking.

Direct access to RAG search with cache hit header.
Not used by the conversation flow (agent calls RAG through registry).
"""

from fastapi import APIRouter, Query, Response

from app.rag.search import get_last_cache_status, get_rag

router = APIRouter()


@router.get(
    "/search",
    summary="RAG search",
    description="Search knowledge base for relevant chunks. Returns X-Cache header.",
)
def search_rag(
    response: Response,
    query: str = Query(..., description="Search query"),
    k: int = Query(4, ge=1, le=20, description="Number of results"),
    entity_id: str | None = Query(None, description="Filter by entity ID"),
    doc_type: str | None = Query(None, description="Filter by document type"),
) -> dict:
    """Search the RAG knowledge base."""
    rag = get_rag()
    hits = rag.search(query, k=k, entity_id=entity_id, doc_type=doc_type)
    
    # Add cache hit header
    cache_hit = get_last_cache_status()
    response.headers["X-Cache"] = "HIT" if cache_hit else "MISS"
    
    return {
        "query": query,
        "hits": [
            {
                "text": h.text,
                "doc_id": h.doc_id,
                "source_url": h.source_url,
                "score": h.score,
            }
            for h in hits
        ],
    }
