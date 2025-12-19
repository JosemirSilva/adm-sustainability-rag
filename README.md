# Azure-Native RAG for ADM Sustainability Report

Senior-grade Retrieval-Augmented Generation (RAG) stack on Azure using native services: **Azure Document Intelligence** for high-fidelity extraction, **Azure AI Search** for hybrid + vector retrieval with semantic ranking, and **Azure OpenAI (GPT-4o)** for grounded responses.

The runtime is designed for **Azure Container Apps (ACA)** with a focus on security-by-design and serverless scalability.

---

## 📂 Repository Layout
- `scripts/` – Python services and jobs (extraction, search/retrieval).
- `docs/` – Architecture blueprint and Mermaid diagrams (see [APPROACH.md](docs/APPROACH.md)).
- `data/` – Sample structured outputs (JSON). *Note: Raw PDFs are excluded via .gitignore.*
- `iac/` – (Placeholder) Bicep/Terraform for infrastructure (VNet, Private Endpoints, ACA).
- `pipelines/` – Azure DevOps YAML pipeline definitions.

## 🛠️ Components
- **Extraction:** `scripts/extract_layout.py` uses the `prebuilt-layout` model to preserve table structures and document hierarchy.
- **RAG Engine:** `scripts/search_retrieval.py` handles indexing, hybrid search (Vector + BM25), and Semantic Re-ranking.
- **Architecture:** `docs/APPROACH.md` contains the full technical justification, security model, and CI/CD flow.

## ⚙️ Prerequisites
- Python 3.10+
- Azure Subscription with:
  - Azure Document Intelligence
  - Azure AI Search (Basic tier or higher for Semantic Ranker)
  - Azure OpenAI (Models: `gpt-4o` and `text-embedding-3-small`)
- `Azure CLI` authenticated (the solution uses `DefaultAzureCredential`).

## 🔐 Environment Variables
Create a `.env` file in the root directory:
```bash
# Azure AI Search
SEARCH_ENDPOINT=https://<your-search-service>.search.windows.net
SEARCH_INDEX=adm-sustainability-index

# Azure OpenAI
AZURE_OPENAI_ENDPOINT=https://<your-openai-resource>.openai.azure.com
AZURE_OPENAI_EMBEDDING_DEPLOYMENT=text-embedding-3-small
AZURE_OPENAI_CHAT_DEPLOYMENT=gpt-4o

# Document Intelligence
DOCUMENTINTELLIGENCE_ENDPOINT=https://<your-doc-intel>.cognitiveservices.azure.com

## Quickstart
1) Install deps: `python -m venv .venv && source .venv/bin/activate` (Linux/macOS) or `.venv\\Scripts\\activate` (Windows) then `pip install -r requirements.txt`.
2) Extract layout to JSON: `python scripts/extract_layout.py --source 2022-adm-sustainability-report.pdf --output data/output_sample.json`.
3) Create index: `python scripts/search_retrieval.py create-index`.
4) Ingest sample JSON: `python scripts/search_retrieval.py ingest --json data/output_sample.json`.
5) Query: `python scripts/search_retrieval.py query --q "What are ADM’s Scope 1 and 2 targets?" --top 5`.

## Architecture Document
See [docs/APPROACH.md](docs/APPROACH.md) for deployment blueprint, security model, CI/CD, and diagrams.

## Notes
- Use Managed Identity; do not store keys. If running locally, ensure `az login` or `Azure CLI`/`VS Code` identity is available.
- Keep PDFs and other sensitive artifacts out of the repo; use Blob Storage for ingestion.
