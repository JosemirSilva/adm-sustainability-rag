# Deployment Architecture Approach (Azure-Native, Serverless-first)

## 1. Architecture Overview (Azure Container Apps)
Azure Container Apps (ACA) was selected to run the extraction and search services because it delivers a serverless execution model with per-second billing, automatic HTTPS, and built-in KEDA-based autoscaling on events (HTTP, queue, custom metrics). Compared to VMs, ACA removes host patching/OS management and shrinks idle cost; compared to AKS, it avoids cluster control-plane overhead and simplifies ops while still providing scale-to-zero and fine-grained revision control. ACA also integrates natively with Managed Identities, private networking (VNet), and Dapr/KEDA without additional control-plane burden.

## 2. Data Pipeline (Data Flow)
Flow: PDF arrives in Blob Storage (ingest container) -> Event Grid subscription triggers an ACA Job (extraction) -> the job pulls the PDF, invokes Azure Document Intelligence (prebuilt-layout), parses the response, chunks and embeds content via Azure OpenAI, and indexes into Azure AI Search (hybrid + semantic). The indexed content is then available to the ACA App (search/retrieval) for RAG queries.

## 3. Security and Governance
- Identity: All components (ACA App/Job) use System-Assigned Managed Identity to call Azure Document Intelligence, Azure AI Search, and Azure OpenAI; no static keys are embedded or required.
- Network isolation: Services are placed behind Private Endpoints for Search, OpenAI, and Blob; ACA connects via VNet integration/subnet delegation to keep traffic private. Outbound control can be enforced with NSGs and, if needed, Firewall.
- Secrets: Only endpoints are in environment variables; credentials come from Managed Identity. No keys in code or images. CI/CD uses OIDC federation to acquire tokens for ACR push and ARM deployments.
- Governance: RBAC on resource group and services; activity logs and diagnostic settings to Log Analytics; policy to enforce private endpoints and disable public network access on data planes.

## 4. CI/CD Integration (Azure DevOps)
- Build: Azure DevOps pipeline builds the container image, runs tests/lint, and pushes to Azure Container Registry (ACR) using workload identity federation (no stored secrets). Service connections are restricted by scope and RBAC.
- Deploy: Release stage (or multi-stage YAML) runs `az containerapp update` / `az containerapp job update` or applies Bicep to roll out the new image. Revisions support traffic splitting for gradual rollout; health probes and autoscale rules are baked into the template. Infra (Blob, Event Grid subscription, Search index) is provisioned in an IaC stage before app deployment.

## 5. Technology Choices (Azure-native RAG)
- Azure Document Intelligence (prebuilt-layout) for high-fidelity PDF parsing with OCR, tables, and layout metadata.
- Azure AI Search with vector + semantic ranker for hybrid retrieval, ensuring corporate-grade relevance and latency under governance boundaries.
- Azure OpenAI (text-embedding-3-small for embeddings, GPT-4o for generation) to keep data in-tenant with enterprise compliance and deterministic capacity management.
- ACA provides the execution layer; Blob + Event Grid orchestrate ingestion; all components authenticate via Managed Identity and can be isolated with Private Endpoints for security-by-design.

## 6. Monitoring and Scalability
- Observability: Azure Monitor and Application Insights are enabled on ACA (apps and jobs) to track latency and errors per RAG stage (embedding, search, generation). Logs and metrics flow to Log Analytics with alerts on p95 latency and failure rates.
- ACA Job scale-out: Extraction runs as ACA Jobs triggered by Event Grid; jobs can fan out to thousands of parallel executions on demand, with concurrency limits and backoff policies to protect downstream services.

---

## Diagrams (Mermaid)

### 1) Infrastructure Topology (VNet, Managed Identity)
![Infrastructure Topology](../diagrams/1.infrastructure.png)

```mermaid
flowchart TD
    User([User / Client]) -- HTTPS/Public --> FrontEnd[Azure Front Door / App Gateway]
    
    subgraph VNet [Azure Virtual Network]
        direction TB
        subgraph ComputeSubnet [Subnet: Integration]
            ACA[Azure Container Apps]
        end
        
        subgraph PrivateLinkSubnet [Subnet: Private Endpoints]
            PESearch[(Private Endpoint: AI Search)]
            PEOpenAI[(Private Endpoint: OpenAI)]
            PEBlob[(Private Endpoint: Storage)]
        end
    end

    FrontEnd --> ACA
    ACA -.->|Managed Identity| PESearch
    ACA -.->|Managed Identity| PEOpenAI
    ACA -.->|Managed Identity| PEBlob

    AIS[Azure AI Search] --- PESearch
    AOAI[Azure OpenAI] --- PEOpenAI
    Storage[Azure Blob Storage] --- PEBlob

    classDef azure fill:#0078d4,stroke:#005a9e,stroke-width:1,color:#fff
    classDef network fill:#f5f5f5,stroke:#333,stroke-dasharray: 5 5
    class ACA,AIS,AOAI,Storage,PESearch,PEOpenAI,PEBlob azure
    class VNet,ComputeSubnet,PrivateLinkSubnet network
```

### 2) Data Ingestion Pipeline
![Data Ingestion Pipeline](../diagrams/2.ingestion_pipeline.png)

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant Storage as Azure Blob Storage
    participant EG as Event Grid
    participant Job as ACA Job (Extraction)
    participant MI as Managed Identity / Entra ID
    participant ADI as Document Intelligence
    participant AOAI as Azure OpenAI
    participant Search as Azure AI Search

    U->>Storage: Upload PDF (sustainability-report.pdf)
    Storage-->>EG: Blob Created Event
    EG-->>Job: Trigger Job Run
    
    activate Job
    Job->>MI: Request OAuth Token
    MI-->>Job: Bearer Token
    
    Job->>Storage: Fetch PDF Content
    Job->>ADI: POST Analyze Document (prebuilt-layout)
    ADI-->>Job: Extracted Tables, Paragraphs & Layout
    
    loop for each chunk
        Job->>AOAI: POST Embeddings (text-embedding-3-small)
        AOAI-->>Job: Vector Vector [1536]
    end
    
    Job->>Search: PUSH Documents (Hybrid Index)
    deactivate Job
    
    Note over Job, Search: Process complete with 0 stored keys
```

### 3) Search Flow (Hybrid RAG)
![Search Flow](../diagrams/3.search_flow.png)

```mermaid
flowchart TD
    User([User Query]) --> API[ACA Search API]
    
    subgraph RAG_Process [RAG Orchestration]
        direction TB
        API --> Embed[Azure OpenAI: text-embedding-3-small]
        Embed -->|Vector| Search
        API -->|Keyword/Text| Search
        
        subgraph AISearch [Azure AI Search]
            Search{Hybrid Search} --> L1[L1: Vector + BM25]
            L1 --> L2[L2: Semantic Ranker]
            L2 --> Context[Top K Relevant Chunks]
        end
        
        Context --> LLM[Azure OpenAI: GPT-4o]
        LLM -->|Grounded Response| API
    end
    
    API --> FinalAns([Final Answer + Citations])

    classDef azure fill:#0078d4,stroke:#005a9e,stroke-width:1,color:#fff
    classDef process fill:#f5f5f5,stroke:#333,stroke-dasharray: 2 2
    class API,Embed,Search,L1,L2,LLM azure
    class RAG_Process,AISearch process
```