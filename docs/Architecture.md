# Architecture

This document outlines the technical architecture of the Podlab documentation system, including the documentation synchronization pipeline and the AI-facing RAG server.

```mermaid
graph TD
    subgraph "Documentation Sync (scripts/fetch_docs.py)"
        A[libraries.json] --> B{DocFetcher};
        B --> C[Source: llms.txt];
        B --> D[Source: GitHub];
        C --> E[Download & Parse];
        D --> F[Sparse Clone];
        E --> G([llm-docs/...]);
        F --> G;
    end

    subgraph "RAG Service (mcp_server)"
        H[LLM] -- "library, search_term" --> I{MCP Server};
        I -- "Loads Docs" --> G;
        I -- "Creates/Queries" --> J[Vector Store];
        J -- "Semantic Hits" --> I;
        I -- "Returns Results" --> H;
    end

    style A fill:#f9f,stroke:#333,stroke-width:2px
    style G fill:#ccf,stroke:#333,stroke-width:2px
    style J fill:#cfc,stroke:#333,stroke-width:2px
    style H fill:#fcf,stroke:#333,stroke-width:2px
```

## Components

### 1. Documentation Sync (`scripts/fetch_docs.py`)

- **Purpose:** To crawl and synchronize documentation from various sources into a structured local directory (`llm-docs`).
- **Trigger:** Manually executed via `uv run scripts/fetch_docs.py`.
- **Configuration:** `libraries.json` defines the list of libraries and their source URLs (both `llms.txt` manifests and direct GitHub repositories).
- **Process:**
    1.  **Load Config:** Reads `libraries.json` to get the list of libraries.
    2.  **Fetch Sources:**
        - For `llms_txt` sources, it downloads the manifest and all `.md` or `.txt` files linked within it.
        - For `github_folder` sources, it performs a `git sparse-checkout` to efficiently pull only the specified folders.
    3.  **Store:** All content is saved into `llm-docs/{library_name}/`.

### 2. MCP RAG Server (`mcp_server/`)

- **Purpose:** To provide a semantic search API over the synchronized documentation, enabling an LLM to query specific libraries.
- **Technology:** Built with **FastAPI**.
- **Process:**
    1.  **API Request:** The server receives a request containing a `library_name` and a `search_term`.
    2.  **Vector Store:** It uses a vector database (LanceDB) to manage embeddings. On the first query for a library, it will:
        - Scan the `llm-docs/{library_name}` directory.
        - Chunk the text documents.
        - Generate vector embeddings for each chunk using a sentence-transformer model.
        - Store the chunks and their embeddings in a dedicated table for that library.
    3.  **Search:** The `search_term` is converted into a vector, and a similarity search is performed against the library's vector table.
    4.  **Response:** The server returns the most relevant text chunks (semantic hits) as the API response.
