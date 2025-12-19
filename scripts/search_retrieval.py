"""Azure-native search & retrieval over ADM sustainability report.

Features:
- Builds an Azure AI Search index with hybrid + vector search and semantic ranking.
- Chunks extracted JSON (from extract_layout.py) into search documents.
- Generates embeddings with Azure OpenAI (text-embedding-3-small).
- Runs hybrid search (text + vector) with semantic reranking and sends top context to GPT-4o.
- Auth via DefaultAzureCredential for both Search and Azure OpenAI.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import Any, Dict, Iterable, List, Sequence

from azure.core.credentials import AzureKeyCredential  # type: ignore
from azure.identity import DefaultAzureCredential
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    HnswAlgorithmConfiguration,
    SearchField,
    SearchFieldDataType,
    SearchIndex,
    SearchableField,
    SemanticConfiguration,
    SemanticField,
    SemanticPrioritizedFields,
    SemanticSettings,
    SimpleField,
    VectorSearch,
    VectorSearchProfile,
)
from azure.search.documents.models import VectorizedQuery
from openai import AzureOpenAI

# Configure logging for container environments
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
LOGGER = logging.getLogger("search-retrieval")

# Environment variables expected (Azure Container Apps friendly)
ENV_VARS = {
    "SEARCH_ENDPOINT": "SEARCH_ENDPOINT",
    "SEARCH_INDEX": "SEARCH_INDEX",
    "OPENAI_ENDPOINT": "AZURE_OPENAI_ENDPOINT",
    "OPENAI_EMBEDDING_DEPLOYMENT": "AZURE_OPENAI_EMBEDDING_DEPLOYMENT",
    "OPENAI_CHAT_DEPLOYMENT": "AZURE_OPENAI_CHAT_DEPLOYMENT",
}

# Embedding model dimensions for text-embedding-3-small
EMBEDDING_DIMENSIONS = 1536
OPENAI_SCOPE = "https://cognitiveservices.azure.com/.default"
OPENAI_API_VERSION = "2024-06-01"


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise EnvironmentError(f"Missing environment variable: {name}")
    return value


def build_search_index(client: SearchIndexClient, index_name: str) -> None:
    """Create (or replace) an Azure AI Search index with vector + semantic settings."""
    LOGGER.info("(Re)creating index %s", index_name)

    fields: List[SearchField] = [
        SimpleField(
            name="id", type=SearchFieldDataType.String, key=True, filterable=True
        ),
        SimpleField(
            name="page_number",
            type=SearchFieldDataType.Int32,
            filterable=True,
            sortable=True,
        ),
        SimpleField(
            name="chunk_id",
            type=SearchFieldDataType.String,
            filterable=True,
            sortable=False,
        ),
        SearchableField(
            name="title",
            type=SearchFieldDataType.String,
            sortable=False,
            filterable=False,
            analyzer_name="en.lucene",
        ),
        SearchableField(
            name="content",
            type=SearchFieldDataType.String,
            sortable=False,
            filterable=False,
            analyzer_name="en.lucene",
        ),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            searchable=True,
            filterable=False,
            sortable=False,
            facetable=False,
            vector_search_dimensions=EMBEDDING_DIMENSIONS,
            vector_search_profile_name="vector-profile",
        ),
    ]

    vector_search = VectorSearch(
        algorithms=[HnswAlgorithmConfiguration(name="hnsw-config")],
        profiles=[
            VectorSearchProfile(
                name="vector-profile", algorithm_configuration_name="hnsw-config"
            )
        ],
    )

    semantic_settings = SemanticSettings(
        configurations=[
            SemanticConfiguration(
                name="default",
                prioritized_fields=SemanticPrioritizedFields(
                    title_field=SemanticField(field_name="title"),
                    content_fields=[SemanticField(field_name="content")],
                ),
            )
        ]
    )

    index = SearchIndex(
        name=index_name,
        fields=fields,
        vector_search=vector_search,
        semantic_settings=semantic_settings,
    )

    client.create_or_update_index(index)
    LOGGER.info("Index %s created/updated", index_name)


def load_extracted_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fp:
        return json.load(fp)


def chunk_page(page: Dict[str, Any], max_chars: int = 1200) -> List[Dict[str, str]]:
    """Simple heuristic chunking: concatenate paragraphs and lines, then split by char length."""
    text_parts: List[str] = []
    for para in page.get("paragraphs", []):
        content = para.get("content", "")
        if content:
            text_parts.append(content)
    # Fallback to lines if no paragraphs
    if not text_parts:
        text_parts.extend(page.get("lines", []))

    full_text = "\n".join(text_parts)
    chunks: List[Dict[str, str]] = []
    start = 0
    idx = 0
    while start < len(full_text):
        end = min(start + max_chars, len(full_text))
        chunk_text = full_text[start:end]
        chunks.append(
            {"chunk_id": f"p{page['page_number']}_c{idx}", "text": chunk_text}
        )
        start = end
        idx += 1
    return chunks


def build_documents(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Convert extracted JSON into search documents with chunking."""
    docs: List[Dict[str, Any]] = []
    pages = payload.get("pages", [])
    for page in pages:
        page_number = page.get("page_number")
        title_candidates = [
            p.get("content")
            for p in page.get("paragraphs", [])
            if p.get("role") in {"title", "sectionHeading"}
        ]
        page_title = title_candidates[0] if title_candidates else f"Page {page_number}"
        for chunk in chunk_page(page):
            docs.append(
                {
                    "id": f"{page_number}-{chunk['chunk_id']}",
                    "page_number": page_number,
                    "chunk_id": chunk["chunk_id"],
                    "title": page_title,
                    "content": chunk["text"],
                }
            )
    return docs


def get_azure_openai_client(credential: DefaultAzureCredential) -> AzureOpenAI:
    token = credential.get_token(OPENAI_SCOPE).token
    return AzureOpenAI(
        azure_endpoint=_env(ENV_VARS["OPENAI_ENDPOINT"]),
        api_version=OPENAI_API_VERSION,
        azure_ad_token=token,
    )


def generate_embedding(client: AzureOpenAI, text: str) -> List[float]:
    response = client.embeddings.create(
        model=_env(ENV_VARS["OPENAI_EMBEDDING_DEPLOYMENT"]),
        input=text,
    )
    return response.data[0].embedding


def upload_documents(
    search_client: SearchClient,
    docs: Sequence[Dict[str, Any]],
    aoai_client: AzureOpenAI,
) -> None:
    """Generate embeddings and push documents to Azure AI Search."""
    enriched: List[Dict[str, Any]] = []
    for doc in docs:
        embedding = generate_embedding(aoai_client, doc["content"])
        enriched.append({**doc, "content_vector": embedding})
    LOGGER.info("Uploading %d documents", len(enriched))
    search_client.upload_documents(documents=enriched)


def hybrid_search(
    search_client: SearchClient, query: str, aoai_client: AzureOpenAI, top_k: int = 5
) -> List[Dict[str, Any]]:
    """Run hybrid (text + vector) search with semantic reranking."""
    vector = generate_embedding(aoai_client, query)
    vector_query = VectorizedQuery(
        vector=vector,
        k_nearest_neighbors=top_k * 2,
        fields="content_vector",
        weight=2.0,
    )

    results = search_client.search(
        search_text=query,
        vector_queries=[vector_query],
        query_type="semantic",
        semantic_configuration_name="default",
        top=top_k,
        select=["id", "page_number", "title", "content"],
    )
    hits: List[Dict[str, Any]] = []
    for item in results:
        hits.append(
            {
                "id": item["id"],
                "page_number": item["page_number"],
                "title": item.get("title"),
                "content": item.get("content"),
                "score": getattr(item, "@search.score", None),
            }
        )
    return hits


def generate_answer(
    aoai_client: AzureOpenAI, query: str, contexts: Iterable[Dict[str, Any]]
) -> str:
    """Send retrieved context to GPT-4o for grounded answer generation."""
    context_text = "\n\n".join(
        f"Page {c['page_number']} - {c.get('title', '')}:\n{c.get('content', '')}"
        for c in contexts
    )
    messages = [
        {
            "role": "system",
            "content": "You are an assistant that answers using only the provided ADM sustainability report context.",
        },
        {
            "role": "user",
            "content": f"Question: {query}\n\nContext:\n{context_text}\n\nAnswer concisely.",
        },
    ]
    response = aoai_client.chat.completions.create(
        model=_env(ENV_VARS["OPENAI_CHAT_DEPLOYMENT"]),
        messages=messages,
        max_tokens=400,
        temperature=0.2,
    )
    return response.choices[0].message.content  # type: ignore[arg-type]


def build_clients(
    credential: DefaultAzureCredential, index_name: str
) -> Dict[str, Any]:
    search_endpoint = _env(ENV_VARS["SEARCH_ENDPOINT"])
    index_client = SearchIndexClient(endpoint=search_endpoint, credential=credential)
    search_client = SearchClient(
        endpoint=search_endpoint, index_name=index_name, credential=credential
    )
    return {"index_client": index_client, "search_client": search_client}


def cli(argv: List[str]) -> None:
    parser = argparse.ArgumentParser(
        description="Azure-native hybrid + vector search over ADM report"
    )
    parser.add_argument(
        "command",
        choices=["create-index", "ingest", "query"],
        help="Operation to execute",
    )
    parser.add_argument(
        "--json", dest="json_path", help="Path to extracted JSON (output_sample.json)"
    )
    parser.add_argument("--q", dest="query", help="Query text for search")
    parser.add_argument(
        "--top", dest="top", type=int, default=5, help="Number of results"
    )
    args = parser.parse_args(argv)

    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    index_name = _env(ENV_VARS["SEARCH_INDEX"])
    clients = build_clients(credential, index_name)

    if args.command == "create-index":
        build_search_index(clients["index_client"], index_name)
        return

    aoai_client = get_azure_openai_client(credential)

    if args.command == "ingest":
        if not args.json_path:
            raise SystemExit("--json is required for ingest")
        payload = load_extracted_json(args.json_path)
        docs = build_documents(payload)
        upload_documents(clients["search_client"], docs, aoai_client)
        return

    if args.command == "query":
        if not args.query:
            raise SystemExit("--q is required for query")
        hits = hybrid_search(
            clients["search_client"], args.query, aoai_client, top_k=args.top
        )
        answer = generate_answer(aoai_client, args.query, hits)
        LOGGER.info("Answer:\n%s", answer)
        return


if __name__ == "__main__":
    cli(sys.argv[1:])
