"""Document Intelligence extraction script.

This script uses Azure Document Intelligence (prebuilt-layout model) to parse a PDF
and emit a hierarchical JSON (Page -> Sections -> Tables/Text). It is designed to
run inside Azure Container Apps with authentication via DefaultAzureCredential.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeDocumentRequest
from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential

# Logging suitable for container environments
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
LOGGER = logging.getLogger("doc-intelligence-extractor")

DEFAULT_ENDPOINT_ENV_VARS: List[str] = [
    "DOCUMENTINTELLIGENCE_ENDPOINT",
    "AZURE_DOCUMENTINTELLIGENCE_ENDPOINT",
    "FORM_RECOGNIZER_ENDPOINT",
]


def resolve_endpoint() -> str:
    """Resolve the service endpoint from allowed environment variables."""
    for env_var in DEFAULT_ENDPOINT_ENV_VARS:
        endpoint = os.environ.get(env_var)
        if endpoint:
            return endpoint
    raise EnvironmentError(
        "No endpoint configured. Set one of: " + ", ".join(DEFAULT_ENDPOINT_ENV_VARS)
    )


def build_client(endpoint: str) -> DocumentIntelligenceClient:
    """Instantiate a DocumentIntelligenceClient using DefaultAzureCredential."""
    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    return DocumentIntelligenceClient(endpoint=endpoint, credential=credential)


def _table_to_dict(table: Any) -> Dict[str, Any]:
    """Convert a DocumentTable into a JSON-serializable dict."""
    cells: List[Dict[str, Any]] = []
    for cell in getattr(table, "cells", []) or []:
        cells.append(
            {
                "row_index": cell.row_index,
                "column_index": cell.column_index,
                "row_span": cell.row_span,
                "column_span": cell.column_span,
                "content": cell.content,
                "kind": cell.kind,
                "bounding_regions": [
                    {
                        "page_number": region.page_number,
                        "polygon": region.polygon,
                    }
                    for region in getattr(cell, "bounding_regions", []) or []
                ],
            }
        )
    return {
        "row_count": table.row_count,
        "column_count": table.column_count,
        "cells": cells,
        "spans": [span.to_dict() for span in getattr(table, "spans", []) or []],
        "bounding_regions": [
            {
                "page_number": region.page_number,
                "polygon": region.polygon,
            }
            for region in getattr(table, "bounding_regions", []) or []
        ],
    }


def _paragraphs_for_page(result: Any, page_number: int) -> List[Dict[str, Any]]:
    """Filter paragraphs by page number."""
    paragraphs: List[Dict[str, Any]] = []
    for paragraph in getattr(result, "paragraphs", []) or []:
        regions = getattr(paragraph, "bounding_regions", []) or []
        if any(region.page_number == page_number for region in regions):
            paragraphs.append(
                {
                    "role": paragraph.role,
                    "content": paragraph.content,
                    "bounding_regions": [
                        {
                            "page_number": region.page_number,
                            "polygon": region.polygon,
                        }
                        for region in regions
                    ],
                }
            )
    return paragraphs


def _tables_for_page(result: Any, page_number: int) -> List[Dict[str, Any]]:
    """Filter tables by page number."""
    tables: List[Dict[str, Any]] = []
    for table in getattr(result, "tables", []) or []:
        regions = getattr(table, "bounding_regions", []) or []
        if any(region.page_number == page_number for region in regions):
            tables.append(_table_to_dict(table))
    return tables


def build_page_payload(result: Any, page: Any) -> Dict[str, Any]:
    """Compose a page-level payload with text, tables, and inline metadata."""
    return {
        "page_number": page.page_number,
        "dimensions": {
            "width": page.width,
            "height": page.height,
            "unit": page.unit,
        },
        "angle": page.angle,
        "lines": [line.content for line in getattr(page, "lines", []) or []],
        "paragraphs": _paragraphs_for_page(result, page.page_number),
        "tables": _tables_for_page(result, page.page_number),
        "selection_marks": [
            {
                "state": mark.state,
                "polygon": mark.polygon,
            }
            for mark in getattr(page, "selection_marks", []) or []
        ],
        "barcodes": [
            {
                "kind": barcode.kind,
                "value": barcode.value,
                "polygon": barcode.polygon,
            }
            for barcode in getattr(page, "barcodes", []) or []
        ],
        "formulas": [
            {
                "value": formula.value,
                "polygon": formula.polygon,
            }
            for formula in getattr(page, "formulas", []) or []
        ],
        # Placeholder for image-related content; prebuilt-layout does not extract pixels
        # but keeps location data when available via bounding regions.
        "images": [
            {
                "spans": [span.to_dict() for span in getattr(image, "spans", []) or []],
                "polygon": getattr(image, "polygon", None),
            }
            for image in getattr(page, "images", []) or []
        ],
    }


def analyze_document(
    file_path: str, client: DocumentIntelligenceClient
) -> Dict[str, Any]:
    """Run layout extraction and return structured JSON-ready data."""
    with open(file_path, "rb") as doc_file:
        content = doc_file.read()

    poller = client.begin_analyze_document(
        model_id="prebuilt-layout",
        analyze_request=AnalyzeDocumentRequest(bytes_source=content),
    )
    result = poller.result()

    payload: Dict[str, Any] = {
        "document_name": os.path.basename(file_path),
        "analyzed_at_utc": datetime.now(timezone.utc).isoformat(),
        "pages": [],
    }

    for page in getattr(result, "pages", []) or []:
        payload["pages"].append(build_page_payload(result, page))

    return payload


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract layout and tables from a document using Azure Document Intelligence",
    )
    parser.add_argument(
        "--source",
        required=True,
        help="Path to the PDF document to analyze",
    )
    parser.add_argument(
        "--output",
        required=False,
        help="Optional path to save the resulting JSON. Prints to stdout when omitted.",
    )
    return parser.parse_args(argv)


def main(argv: List[str]) -> None:
    args = parse_args(argv)
    endpoint = resolve_endpoint()

    LOGGER.info("Starting analysis for %s", args.source)
    try:
        client = build_client(endpoint)
        payload = analyze_document(args.source, client)
    except (AzureError, EnvironmentError, OSError) as exc:
        LOGGER.exception("Failed to analyze document: %s", exc)
        raise SystemExit(1) from exc

    output_json = json.dumps(payload, ensure_ascii=False, indent=2)

    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as fp:
                fp.write(output_json)
            LOGGER.info("JSON output written to %s", args.output)
        except OSError as exc:
            LOGGER.exception("Unable to write output file: %s", exc)
            raise SystemExit(1) from exc
    else:
        print(output_json)


if __name__ == "__main__":
    main(sys.argv[1:])
