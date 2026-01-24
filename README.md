# Instructions

Instructions is a documentation system designed to provide an AI agent with a reliable, locally-hosted "source of truth" for various technical libraries. It ensures that the AI's responses are based on up-to-date and accurate information by using a Retrieval-Augmented Generation (RAG) pipeline.

## Architecture

The project consists of two main components:

1.  **Documentation Synchronization Pipeline (`fetch_docs.py`):** A Python script that fetches documentation from various sources (websites and GitHub repositories) as configured in `libraries.json`. The content is processed and stored locally in the `llm-docs/` directory.

2.  **RAG Server (`mcp_server/`):** A FastAPI web server that provides a semantic search API over the downloaded documentation. It uses `sentence-transformers` to generate embeddings for the text and `lancedb` as a vector store for efficient searching. The server builds the vector store for a library on-demand when it's first queried.

## Getting Started

Follow these steps to set up and run the instructions system.

### Prerequisites

- Python 3.13+
- `uv`: This project uses `uv` for Python environment and package management. Ensure it is installed on your system.

### 1. Clone the Repository

```bash
git clone <repository-url>
cd instructions
```

### 2. Synchronize Documentation

Before running the server, you need to download the documentation for the libraries defined in `libraries.json`.

```bash
# This script reads libraries.json and populates the llm-docs/ directory
uv run fetch_docs.py
```

### 3. Install Server Dependencies

The RAG server has its own set of Python dependencies.

```bash
# Navigate to the server directory
cd mcp_server

# Install dependencies using uv
uv pip install -r requirements.txt
```

### 4. Run the RAG Server

The server must be run from the project's root directory (`instructions`) for the Python module paths to resolve correctly.

```bash
# Return to the project root directory
cd ..

# Run the server using uvicorn
uvicorn mcp_server.main:app --reload --host 0.0.0.0 --port 8000
```

The API will be available at `http://0.0.0.0:8000`. You can access the interactive API documentation (Swagger UI) at `http://0.0.0.0:8000/docs`.

## How to Query

You can test the search functionality by sending a `POST` request to the `/search` endpoint.

**Example `curl` command:**

```bash
curl -X POST "http://0.0.0.0:8000/search" \
-H "Content-Type: application/json" \
-d '{
  "library_name": "nextjs",
  "search_term": "how to handle client side rendering"
}'
```

## Development Conventions

- **Tooling:** The project standardizes on `uv` for all Python-related tasks (execution, package management).
- **Modular Code:** The application is split into logical components:
    - `fetch_docs.py`: Handles all data ingestion.
    - `mcp_server/`: Contains the API and RAG logic.
        - `main.py`: Defines API routes and the server.
        - `rag.py`: Encapsulates all logic for document processing, embedding, and searching.
- **Type Safety:** The Python code uses type hints for clarity and robustness.
- **On-Demand Indexing:** The RAG server creates a library's vector store only when it's first queried, making it efficient to start and manage.

## Acknowledgments

Special thanks to the following sources for providing public lists of llms.txt documentation endpoints:

- [llms-txt-hub](https://github.com/thedaviddias/llms-txt-hub)
- [llmstxt.site](https://llmstxt.site/)
- [directory.llmstxt.cloud](https://directory.llmstxt.cloud/)

These resources make it possible to discover and aggregate LLM-friendly documentation across the web.
