# MCP Server API Documentation

## Overview

This MCP (Model Context Protocol) server provides comprehensive RAG (Retrieval-Augmented Generation) capabilities over documentation libraries, skills repositories, and coding agent guidelines. It's designed specifically for LLMs to access structured documentation through semantic search.

## Architecture

### Data Sources

The server provides access to three main data sources:

1. **llm-docs**: Library documentation in txt, html, md, or rst formats
   - Contains `llms.txt` files following the llms.txt specification
   - Indexed using semantic embeddings for fast retrieval
   
2. **skills-docs**: Platform-specific skill creation guidelines
   - Instructions for creating skills for different AI coding agents
   - Platforms: claude-code, antigravity, copilot, gemini-cli
   
3. **skills-repos**: Repository of actual skill implementations
   - Searchable database of skills from various sources
   - Semantic search with reranking

### Key Features

- **Semantic Search**: Vector-based search using sentence transformers
- **Semantic Highlighting**: Uses zilliz/semantic-highlight-bilingual-v1 to identify most relevant sentences
- **WAF-like Security**: Exception rules for request validation and filtering
- **Hybrid Retrieval**: File-level + chunk-level search with reranking
- **MCP Optimized**: Endpoints designed for LLM agent consumption

## MCP Endpoints

### 1. Get llms.txt File

Retrieve the llms.txt file for a specific library.

```http
GET /mcp/llms-txt/{library_name}
```

**Parameters:**
- `library_name` (path): The library identifier (e.g., "nextjs", "fastapi")

**Response:**
- `Content-Type: text/plain`
- Raw llms.txt content

**Example:**
```bash
curl http://localhost:8000/mcp/llms-txt/fastapi
```

### 2. Search Documentation

Semantic search across library documentation with optional highlighting.

```http
POST /mcp/search-docs
```

**Request Body:**
```json
{
  "library_name": "nextjs",
  "query": "How to implement server-side rendering?",
  "limit": 5,
  "highlight": true
}
```

**Response:**
```json
[
  {
    "source": "nextjs/app-router.md",
    "content": "Server-side rendering in Next.js...",
    "score": 0.92,
    "highlighted": [
      "Server components render on the server.",
      "Use getServerSideProps for SSR."
    ],
    "highlight_scores": [0.95, 0.88]
  }
]
```

**Fields:**
- `library_name`: Library to search (required)
- `query`: Natural language search query (required)
- `limit`: Max results to return (default: 5, max: 20)
- `highlight`: Enable semantic highlighting (default: true)

### 3. Get Skill Documentation

Retrieve platform-specific skill creation guidelines.

```http
POST /mcp/skill-doc
```

**Request Body:**
```json
{
  "platform": "claude-code"
}
```

**Response:**
- `Content-Type: text/plain`
- Full markdown documentation for creating skills on that platform

**Supported Platforms:**
- `claude-code`: Claude Code Editor skills
- `antigravity`: Google Antigravity skills
- `copilot`: GitHub Copilot skills
- `gemini-cli`: Gemini CLI skills

### 4. Search Skills Repository

Search for existing skills across all repositories.

```http
POST /mcp/search-skills
```

**Request Body:**
```json
{
  "query": "API testing with authentication",
  "platform": "claude-code",
  "limit": 10
}
```

**Response:**
```json
[
  {
    "name": "api-auth-tester",
    "description": "Test APIs with various auth methods",
    "platform": "claude-code",
    "file_path": "/path/to/SKILL.md",
    "score": 0.89,
    "content_preview": "This skill helps test APIs...",
    "folder_path": "/path/to/skill",
    "has_scripts": true,
    "has_examples": true
  }
]
```

## Standard Endpoints

### Search Library Documentation

The original search endpoint with WAF validation.

```http
POST /search
```

**Request Body:**
```json
{
  "library_name": "fastapi",
  "search_term": "dependency injection",
  "limit": 5,
  "highlight": true,
  "highlight_threshold": 0.5
}
```

### List Available Libraries

```http
GET /libraries
```

Returns all registered documentation libraries with metadata.

### Get Library Details

```http
GET /libraries/{library_name}
```

Returns detailed information about a specific library.

## WAF (Web Application Firewall) Features

### Security Rules

The server includes a WAF-like rule system to validate and filter requests:

- **Whitelist Rules**: Pre-approved libraries and platforms
- **Blacklist Rules**: Blocked patterns and suspicious content
- **Pattern Matching**: Regex-based request validation
- **Custom Conditions**: Programmable validation logic

### WAF Admin Endpoints

#### List All Rules

```http
GET /admin/waf/rules
```

Returns all configured WAF rules.

#### Enable/Disable Rule

```http
POST /admin/waf/rules/{rule_id}/enable
POST /admin/waf/rules/{rule_id}/disable
```

#### Add Custom Rule

```http
POST /admin/waf/rules
```

**Example:**
```json
{
  "rule_id": "block_sensitive_data",
  "rule_type": "PATTERN",
  "action": "DENY",
  "target": "query",
  "pattern": "(password|api[_-]?key|secret)",
  "priority": 20,
  "description": "Block queries with sensitive data patterns"
}
```

#### Delete Rule

```http
DELETE /admin/waf/rules/{rule_id}
```

#### Get WAF Statistics

```http
GET /admin/waf/stats
```

Returns statistics about rules and request filtering.

## Semantic Highlighting

The server uses `zilliz/semantic-highlight-bilingual-v1` to identify the most relevant sentences in retrieved documents.

### How It Works

1. Documents are retrieved using semantic search
2. Each document is split into sentences
3. The highlight model scores each sentence for relevance to the query
4. Only sentences above the threshold are returned
5. Compression rate shows how much irrelevant content was filtered

### Benefits

- **Reduced Token Usage**: Return only relevant sentences to LLMs
- **Improved Accuracy**: Focus on the most pertinent information
- **Better Context**: Highlight model understands semantic relationships

### Configuration

```json
{
  "highlight": true,
  "highlight_threshold": 0.5
}
```

- `threshold`: 0.0 to 1.0 (lower = more sentences, higher = only most relevant)
- Recommended: 0.5 for balanced results

## Health Check Endpoints

### Server Health

```http
GET /health
```

Returns status of database, embeddings, and GPU availability.

### Semantic Highlight Status

```http
GET /health/highlight
```

Returns status of the semantic highlight model.

## Admin Endpoints

### Rebuild Library Index

```http
POST /admin/resync
```

Rebuild vector indexes for a library.

### Sync Filesystem

```http
POST /admin/sync_fs
```

Scan llm-docs directory and update metadata database.

### Index Analysis

```http
POST /admin/analyze
```

Analyze query performance for index tuning.

### Auto-tune Indexes

```http
POST /admin/auto-tune
```

Automatically optimize index parameters based on sample queries.

## Skills API

Full-featured skills management through `/skills` prefix. See [skills_router.py](mcp_server/skills_router.py) for details.

### Key Endpoints

- `POST /skills/search`: Semantic skill search
- `GET /skills`: List all skills
- `GET /skills/{skill_name}`: Get skill details
- `POST /skills/generate`: AI-powered skill generation
- `POST /skills/convert`: Convert skills between platforms
- `POST /skills/validate`: Validate skill content

## Example Usage Scenarios

### LLM Agent Searching Documentation

```python
# Agent wants to learn about Next.js routing
response = requests.post("http://localhost:8000/mcp/search-docs", json={
    "library_name": "nextjs",
    "query": "How does dynamic routing work in the App Router?",
    "limit": 3,
    "highlight": true
})

results = response.json()
for result in results:
    print(f"Source: {result['source']}")
    print(f"Relevant sentences: {result['highlighted']}")
```

### Getting Platform Guidelines

```python
# Agent needs to create a new skill for Claude Code
response = requests.post("http://localhost:8000/mcp/skill-doc", json={
    "platform": "claude-code"
})

guidelines = response.text
# Use guidelines to create properly formatted skill
```

### Finding Existing Skills

```python
# Agent searches for existing skills to reference
response = requests.post("http://localhost:8000/mcp/search-skills", json={
    "query": "database migration automation",
    "platform": "copilot",
    "limit": 5
})

skills = response.json()
for skill in skills:
    print(f"{skill['name']}: {skill['description']}")
```

## Configuration

### Environment Variables

```bash
# Database
DATABASE_PATH=mcp_server/libraries.db
VECTOR_STORE_DIR=mcp_server/.vector_store

# Models
EMBEDDING_MODEL=all-MiniLM-L6-v2
RERANK_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2
SEMANTIC_HIGHLIGHT_MODEL=zilliz/semantic-highlight-bilingual-v1

# Server
HOST=0.0.0.0
PORT=8000
```

### Index Tuning

The server supports advanced index tuning for optimal performance:

```json
{
  "ann_index_type": "ivf_pq",
  "ann_nlist": 128,
  "file_ann_nlist": 64,
  "ann_nprobe": 8
}
```

Access via `/admin/index-config`.

## Error Handling

All endpoints return standard HTTP status codes:

- `200`: Success
- `403`: Forbidden (WAF blocked)
- `404`: Resource not found
- `500`: Server error

Error responses include detailed messages:

```json
{
  "error": "Request denied by rule: block_sql_injection (Block potential SQL injection patterns)"
}
```

## Best Practices

### For LLM Agents

1. **Use Semantic Highlighting**: Always enable highlighting to reduce token usage
2. **Start Specific**: Use the most specific endpoint for your needs
3. **Validate Inputs**: The WAF will reject malformed queries
4. **Cache Results**: Repeated queries use server-side caching

### For Administrators

1. **Monitor WAF Stats**: Check `/admin/waf/stats` regularly
2. **Tune Indexes**: Use `/admin/auto-tune` for optimal performance
3. **Keep Rules Updated**: Add custom rules for your use case
4. **Review Logs**: Check request history for security issues

## Development

### Running Locally

```bash
# Install dependencies
uv pip install -r mcp_server/requirements.txt

# Start server
uvicorn mcp_server.main:app --reload --host 0.0.0.0 --port 8000
```

### Running with Podman

```bash
podman-compose up
```

## License & Attribution

- Semantic Highlight Model: [zilliz/semantic-highlight-bilingual-v1](https://huggingface.co/zilliz/semantic-highlight-bilingual-v1)
- Sentence Transformers: [sentence-transformers](https://www.sbert.net/)
- LanceDB: [lancedb](https://lancedb.com/)
