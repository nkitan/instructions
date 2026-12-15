# Features

The **Instructions** system is a comprehensive Retrieval-Augmented Generation (RAG) platform designed to provide accurate, context-aware documentation access for AI agents and developers. Below is a detailed breakdown of its capabilities.

## 🧠 Advanced RAG Engine

### Hybrid Search Architecture
The core search functionality combines multiple techniques to ensure high-accuracy retrieval:
- **Dense Vector Retrieval**: Uses `sentence-transformers` (default `all-MiniLM-L6-v2`) and `lancedb` to perform semantic searches over document chunks.
- **Reranking**: Applies a Cross-Encoder model (`ms-marco-MiniLM-L-6-v2`) to re-score the top candidates from the vector search. This significantly improves precision by deeply analyzing readability and relevance between the query and the documents.
- **File-Level Indexing**: Maintains a separate index of file summaries to quickly identify relevant files before diving into specific chunks.

### Semantic Highlighting
*Powered by `zilliz/semantic-highlight-bilingual-v1`*
- **Intelligent Extraction**: Instead of just returning a wall of text, the system can identify and highlight the specific sentences that answer the user's query.
- **Noise Reduction**: Filters out irrelevant context from retrieved chunks, allowing the consuming agent or user to focus on the exact answer.
- **Configurable Precision**: Users can adjust the relevance threshold to balance between brevity and context.

### On-Demand Indexing
- **Lazy Loading**: Libraries are not indexed until they are first requested. This keeps the startup time fast and storage footprint low.
- **Automatic Downloading**: If documentation for a requested library is missing locally, the system can attempt to download it on-the-fly (if configured).

### Automated Index Tuning
- **Performance Optimization**: Includes an `/admin/auto-tune` endpoint that allows administrators to run sample queries against a library.
- **Parameter Search**: Automatically tests different ANN (Approximate Nearest Neighbor) parameters (like `nlist`, `nprobe`) to find the best balance between search speed and accuracy for a specific dataset.

---

## 📥 Data Ingestion & Management

### extensive Source Support
- **llms.txt Standard**: Native support for consuming documentation exposed via `llms.txt` and `llms-full.txt` files, the emerging standard for AI-friendly documentation.
- **GitHub & Web Scraping**: Capable of ingesting data from raw URLs and repositories.

### Smart Processing
- **Recursive Chunking**: Splits documents intelligently, respecting paragraph boundaries and sentence structures to preserve semantic meaning.
- **Metadata Management**: Tracks library versions, source URLs, and descriptions in a local SQLite database.

### Synchronization
- **FileSystem Sync**: The `/admin/sync_fs` endpoint allows the internal database to resync with the local filesystem (`llm-docs/`), enabling manual updates to files without restarting the server.
- **Full Rebuilds**: The `/admin/resync` endpoint enables complete rebuilding of vector indices if embedding models change or data corruption occurs.

---

## 🚀 Deployment & Infrastructure

### Containerization
- **Podman / Docker**: Fully containerized with `Containerfile` and `podman-compose.yml`.
- **Init Containers**: Dedicated initialization services to handle data fetching and preparation safely before the main server starts.
- **Security**: Designed to run as unprivileged users (UID 10001) with read-only mounts where possible.

### GPU Acceleration
- **Optional GPU Support**: Provides a dedicated `Containerfile.gpu` for running with NVIDIA CUDA support.
- **Performance**: Dramatically speeds up embedding generation and re-ranking for high-throughput environments.

### API Interface
- **FastAPI Backend**: Built on high-performance Python ASGI standards.
- **Health Checks**: Comprehensive `/health` endpoints monitoring DB status, embedding model loading, and GPU availability.
- **Swagger UI**: Interactive documentation available at `/docs`.

---

## 🛠 Model Context Protocol (MCP) Readiness
While currently serving as a standalone HTTP API, the architecture is designed to act as a "Server" in the Model Context Protocol ecosystem, providing "Resources" (documentation) and "Tools" (Search, Highlight) to MCP Clients (AI Agents).
