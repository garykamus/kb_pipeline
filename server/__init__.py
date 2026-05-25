"""KB MCP server package — Stage 7 retrieval layer."""
from server.search import (
    SearchHit, expand_query, fetch_doc, list_docs, search_docs,
)

__all__ = ["SearchHit", "expand_query", "fetch_doc", "list_docs", "search_docs"]
