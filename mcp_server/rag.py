import os
import re
from pathlib import Path
import lancedb
import pyarrow as pa
from sentence_transformers import SentenceTransformer, CrossEncoder

from mcp_server.db import ensure_db_initialized, get_library
import asyncio

# Import doc_manager for on-demand downloads (lazy import to avoid circular deps)

# --- Configuration ---
BASE_DOCS_DIR = Path(__file__).parent.parent / "llm-docs"
VECTOR_STORE_DIR = Path(__file__).parent / ".vector_store"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"

# Ensure the metadata DB exists
ensure_db_initialized()

# --- Global Variables ---
DB_CONNECTION = None
EMBEDDING_MODEL_INSTANCE = None
RERANKER_INSTANCE = None

# --- Initialization ---
def get_db_connection():
    """Initializes and returns a singleton LanceDB connection."""
    global DB_CONNECTION
    if DB_CONNECTION is None:
        VECTOR_STORE_DIR.mkdir(exist_ok=True)
        DB_CONNECTION = lancedb.connect(VECTOR_STORE_DIR)
    return DB_CONNECTION

def get_embedding_model():
    """Initializes and returns a singleton SentenceTransformer model."""
    global EMBEDDING_MODEL_INSTANCE
    if EMBEDDING_MODEL_INSTANCE is None:
        device = 'cpu'
        try:
            import torch
            if torch.cuda.is_available():
                device = 'cuda'
        except Exception:
            pass

        print(f"Loading embedding model '{EMBEDDING_MODEL}' on device: {device}")
        EMBEDDING_MODEL_INSTANCE = SentenceTransformer(EMBEDDING_MODEL, device=device)
    return EMBEDDING_MODEL_INSTANCE

def get_reranker():
    """Initializes and returns a singleton CrossEncoder model."""
    global RERANKER_INSTANCE
    if RERANKER_INSTANCE is None:
        device = 'cpu'
        try:
            import torch
            if torch.cuda.is_available():
                device = 'cuda'
        except Exception:
            pass
        
        print(f"Loading reranker '{RERANK_MODEL}' on device: {device}")
        RERANKER_INSTANCE = CrossEncoder(RERANK_MODEL, device=device)
    return RERANKER_INSTANCE

def embedding_status() -> dict:
    """Return a lightweight status dict about the embedding/reranking models."""
    status = {"loaded": False, "device": None, "dim": None, "reranker_loaded": False, "error": None}
    try:
        model = EMBEDDING_MODEL_INSTANCE
        if model is None:
            model = get_embedding_model()
        
        status["loaded"] = True
        dev = getattr(model, '_target_device', None)
        if dev is None:
            try:
                import torch
                for p in model._first_module().parameters():
                    status["device"] = str(p.device)
                    break
            except Exception:
                status["device"] = "unknown"
        else:
            status["device"] = str(dev)
            
        status["dim"] = model.get_sentence_embedding_dimension()
        
        # Check reranker status
        if RERANKER_INSTANCE:
            status["reranker_loaded"] = True
            
    except Exception as e:
        status["error"] = str(e)
    return status

# --- Document Processing ---
def recursive_split(text: str, max_size: int, overlap: int) -> list[str]:
    """Helper to split text attempting to keep sentences/paragraphs intact."""
    if len(text) <= max_size:
        return [text]
    
    # Try splitting by paragraph
    separators = ["\n\n", "\n", ". ", " ", ""]
    
    for sep in separators:
        if sep == "": # Character split fallback
            chunks = []
            for i in range(0, len(text), max_size - overlap):
                chunks.append(text[i:i + max_size])
            return chunks
            
        parts = text.split(sep)
        final_chunks = []
        current_chunk = []
        current_len = 0
        
        for part in parts:
            part_len = len(part) + len(sep)
            if current_len + part_len > max_size:
                # Flush current chunk
                if current_chunk:
                    joined = sep.join(current_chunk)
                    final_chunks.append(joined)
                    # Start new chunk with overlap if possible (complex with simple list, 
                    # so we just start new). For simple RAG, strict overlap is less critical
                    # than semantic coherence. We just carry over if it's small? 
                    # Simpler is better: just start new.
                    current_chunk = []
                    current_len = 0
            
            current_chunk.append(part)
            current_len += part_len
            
        if current_chunk:
            final_chunks.append(sep.join(current_chunk))
            
        # Verify if this separator was effective (if we still have huge chunks, recurse)
        if any(len(c) > max_size for c in final_chunks):
            # If splitting by this sep didn't help (e.g. no paragraphs), try next sep
            continue
            
        return final_chunks
    return [text]

def load_and_chunk_documents(library_path: Path) -> list[dict]:
    """Loads and chunks all text-based documents from a library's directory."""
    chunks = []
    text_files = list(library_path.glob("**/*.md")) + list(library_path.glob("**/*.txt"))

    # Settings for chunking
    MAX_CHUNK_SIZE = 1000
    OVERLAP = 100

    for file_path in text_files:
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            
            # Use improved splitter
            raw_chunks = recursive_split(content, MAX_CHUNK_SIZE, OVERLAP)
            
            for i, chunk_text in enumerate(raw_chunks):
                if len(chunk_text.strip()) > 20: 
                    chunks.append({
                        "text": chunk_text.strip(),
                        "source": str(file_path.relative_to(BASE_DOCS_DIR)),
                        "chunk_id": i
                    })
        except Exception as e:
            print(f"Warning: Could not read or chunk {file_path}: {e}")
    return chunks

# --- Vector Store Management ---
# Constants controlling file-level indexing and search behavior
FILE_INDEX_PREFIX = "files_"
FILE_CANDIDATES = 10           # number of file candidates to pick during stage-1
CHUNKS_PER_FILE = 5            # Increased chunks per file for better coverage

# ANN/index tuning defaults (exposed for admin tuning and persisted to disk)
from mcp_server.index_config import get_config

def _reload_ann_config():
    cfg = get_config()
    return cfg.get("ann_index_type", "ivf_pq"), int(cfg.get("ann_nlist", 128)), int(cfg.get("file_ann_nlist", 64)), int(cfg.get("ann_nprobe", 8))

ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()


def _safe_create_index(tbl, column: str, **kwargs):
    """Try to create an index on `column` and ignore failures."""
    try:
        tbl.create_index(column, **kwargs)
        print(f"Created index on {column} (params: {kwargs})")
    except Exception as e:
        print(f"Could not create index on {column}: {e}")


def get_or_create_table(library_name: str):
    """
    Retrieves a LanceDB table for a library. If it doesn't exist, it creates it
    by loading, chunking, and embedding the library's documentation.
    """
    db = get_db_connection()
    model = get_embedding_model()

    if library_name in db.table_names():
        return db.open_table(library_name)

    print(f"Table '{library_name}' not found. Creating new table...")

    # Try to retrieve library metadata from the SQLite DB
    lib = get_library(library_name)
    if lib is None:
        # Backwards compatibility
        library_path = BASE_DOCS_DIR / library_name
        if not library_path.exists():
            # Try on-demand download
            try:
                from mcp_server.doc_manager import ensure_docs_available, track_not_found, is_known_library
                
                # Check if library is known
                if not is_known_library(library_name):
                    track_not_found(library_name)
                    raise FileNotFoundError(f"Library not in catalog: {library_name}")
                
                # Try to download on-demand
                print(f"Attempting on-demand download for: {library_name}")
                loop = asyncio.new_event_loop()
                try:
                    success, docs_path = loop.run_until_complete(ensure_docs_available(library_name))
                finally:
                    loop.close()
                
                if success and docs_path:
                    library_path = docs_path
                else:
                    raise FileNotFoundError(f"Failed to download documentation for: {library_name}")
            except ImportError:
                # doc_manager not available, fall back to error
                raise FileNotFoundError(f"Documentation directory not found for library: {library_name}")
    else:
        library_path = Path(lib.get("docs_path", ""))
        if not library_path.exists():
            # Try on-demand download
            try:
                from mcp_server.doc_manager import download_library_docs
                
                print(f"Attempting on-demand download for: {library_name}")
                loop = asyncio.new_event_loop()
                try:
                    success, msg = loop.run_until_complete(download_library_docs(library_name))
                finally:
                    loop.close()
                
                if not success:
                    raise FileNotFoundError(f"Failed to download documentation for: {library_name}")
                
                # Update library_path to the downloaded location
                library_path = BASE_DOCS_DIR / library_name
            except ImportError:
                raise FileNotFoundError(f"Documentation directory not found for library: {library_name}")

    # 1. Load and Chunk
    chunks = load_and_chunk_documents(library_path)
    if not chunks:
        raise ValueError(f"No content found to index for library: {library_name}")

    # 2. Embed (chunk-level)
    texts = [item['text'] for item in chunks]
    embeddings = model.encode(texts, show_progress_bar=True)

    # 3. Create Schema and Table (chunk table)
    schema = pa.schema([
        pa.field("vector", pa.list_(pa.float32(), list_size=model.get_sentence_embedding_dimension())),
        pa.field("text", pa.string()),
        pa.field("source", pa.string()),
        pa.field("chunk_id", pa.int32())
    ])
    
    data = [
        {"vector": emb.tolist(), "text": chunks[i]['text'], "source": chunks[i]['source'], "chunk_id": chunks[i]['chunk_id']}
        for i, emb in enumerate(embeddings)
    ]

    print(f"Creating table '{library_name}' with {len(data)} chunks...")
    tbl = db.create_table(library_name, data=data, schema=schema)

    # --- Indexing optimizations ---
    _safe_create_index(tbl, "source")
    
    global ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE
    ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()
    _safe_create_index(tbl, "vector", index_type=ANN_INDEX_TYPE, nlist=ANN_NLIST)

    # --- File-level index: one embedding per filename ---
    from collections import defaultdict
    file_to_texts = defaultdict(list)
    for c in chunks:
        file_to_texts[c['source']].append(c['text'])

    file_summaries = []
    file_paths = []
    for fp, texts in file_to_texts.items():
        # Build a compact summary: filename | first heading (if any) | leading snippet
        filename = Path(fp).name
        first_heading = ""
        for t in texts:
            if '\n#' in t or t.strip().startswith('#'):
                lines = t.splitlines()
                for ln in lines:
                    if ln.strip().startswith('#'):
                        first_heading = ln.strip('# ').strip()
                        break
                if first_heading:
                    break
        snippet = texts[0][:300].replace('\n', ' ')
        summary = " | ".join([p for p in [filename, first_heading, snippet] if p])
        file_paths.append(fp)
        file_summaries.append(summary)

    if file_summaries:
        print(f"Creating file-level index for '{library_name}' ({len(file_summaries)} files)")
        file_embeddings = model.encode(file_summaries, show_progress_bar=False)

        file_schema = pa.schema([
            pa.field("vector", pa.list_(pa.float32(), list_size=model.get_sentence_embedding_dimension())),
            pa.field("file", pa.string()),
            pa.field("summary", pa.string()),
            pa.field("num_chunks", pa.int32())
        ])

        files_data = [
            {"vector": emb.tolist(), "file": file_paths[i], "summary": file_summaries[i], "num_chunks": len(file_to_texts[file_paths[i]])}
            for i, emb in enumerate(file_embeddings)
        ]

        files_table_name = f"{FILE_INDEX_PREFIX}{library_name}"
        if files_table_name in db.table_names():
            db.open_table(files_table_name)
        else:
            ftbl = db.create_table(files_table_name, data=files_data, schema=file_schema)
            _safe_create_index(ftbl, "file")
            _safe_create_index(ftbl, "vector", index_type="ivf_pq", nlist=64)

    return tbl

# --- Search Functionality ---
def search_library(
    library_name: str, 
    search_term: str, 
    limit: int = 5,
    highlight: bool = False,
    highlight_threshold: float = 0.5
) -> list[dict]:
    """
    Performs a semantic search within a specific library's documentation.
    Uses Reranking to improve quality, with optional semantic highlighting.
    
    Args:
        library_name: Name of the documentation library to search
        search_term: Query to search for
        limit: Maximum number of results
        highlight: If True, add highlighted sentences to results
        highlight_threshold: Relevance threshold for highlighting (0-1)
    """
    model = get_embedding_model()

    try:
        table = get_or_create_table(library_name)
    except (FileNotFoundError, ValueError) as e:
        return [{"error": str(e)}]

    # Embed the search term once
    query_vector = model.encode(search_term)

    db = get_db_connection()

    # --- Stage 1: file-level search ---
    files_table_name = f"{FILE_INDEX_PREFIX}{library_name}"
    candidate_files = []
    try:
        if files_table_name in db.table_names():
            f_tbl = db.open_table(files_table_name)
            file_results = f_tbl.search(query_vector).limit(FILE_CANDIDATES).to_list()
            candidate_files = [r["file"] for r in file_results]
    except Exception as e:
        print(f"File-level search failed: {e}")
        candidate_files = []

    # --- Stage 2: chunk-level search ---
    # We fetch more candidates than `limit` to allow the reranker to work its magic.
    RERANK_CANDIDATE_POOL = limit * 3 
    
    results = []
    try:
        if candidate_files:
            files_sql = ",".join([f"'{f.replace("'","''")}'" for f in candidate_files])
            where_clause = f"(source IN ({files_sql}))"
            results = table.search(query_vector).where(where_clause).limit(RERANK_CANDIDATE_POOL).to_list()

            if len(results) < limit:
                # Fallback to broad search if file-filter was too restrictive
                fallback = table.search(query_vector).limit(RERANK_CANDIDATE_POOL).to_list()
                seen = set((r['source'], r['text']) for r in results)
                for r in fallback:
                    key = (r['source'], r['text'])
                    if key not in seen:
                        results.append(r)
                        seen.add(key)
        else:
            # Full table search
            results = table.search(query_vector).limit(RERANK_CANDIDATE_POOL).to_list()
    except Exception as e:
        return [{"error": f"Search failed: {e}"}]

    # --- Stage 3: Reranking ---
    if not results:
        return []
        
    try:
        reranker = get_reranker()
        # pairs = [[query, doc_text], ...]
        pairs = [[search_term, r.get("text", "")] for r in results]
        scores = reranker.predict(pairs)
        
        # Attach reranker scores
        for i, r in enumerate(results):
            r["_rerank_score"] = float(scores[i])
            
        # Refine results by reranker score (descending)
        results = sorted(results, key=lambda x: x["_rerank_score"], reverse=True)
        
    except Exception as e:
        print(f"Reranking failed: {e}. Falling back to cosine score.")
        # If reranking fails, just stick to vector score (ascending distance usually, but lancedb returns distance)
        # Assuming metric is L2 or cosine distance, smaller is better, but here we usually want relevance.
        # Let's just return raw results if rerank fails.
        pass

    # Trim to final limit
    final_results = results[:limit]

    # Format results with optional semantic highlighting
    formatted_results = []
    for item in final_results:
        result = {
            "source": item.get("source"),
            "content": item.get("text"),
            "score": item.get("_rerank_score", item.get("_distance"))
        }
        
        # Apply semantic highlighting if requested
        if highlight:
            try:
                from mcp_server.semantic_highlight import highlight_context
                hl_result = highlight_context(
                    question=search_term,
                    context=item.get("text", ""),
                    threshold=highlight_threshold
                )
                result["highlighted"] = hl_result.get("highlighted_sentences", [])
                result["highlight_scores"] = hl_result.get("sentence_probabilities", [])
            except Exception as e:
                result["highlight_error"] = str(e)
        
        formatted_results.append(result)
    
    return formatted_results

def rebuild_library(library_name: str, rebuild_chunks: bool = True, rebuild_file_index: bool = True, recreate_indices: bool = True) -> dict:
    """Rebuild the LanceDB artifacts for a library."""
    db = get_db_connection()
    results = {"dropped": [], "created": False, "errors": []}

    def _drop_table(name: str):
        try:
            if name in db.table_names():
                try:
                    db.drop_table(name)
                    results["dropped"].append(name)
                except Exception:
                    tbl_dir = VECTOR_STORE_DIR / name
                    if tbl_dir.exists():
                        import shutil
                        shutil.rmtree(tbl_dir)
                        results["dropped"].append(name)
        except Exception as e:
            results["errors"].append(f"drop_{name}:{e}")

    if rebuild_chunks:
        _drop_table(library_name)
    if rebuild_file_index:
        _drop_table(f"{FILE_INDEX_PREFIX}{library_name}")

    try:
        tbl = get_or_create_table(library_name)
        results["created"] = True

        if recreate_indices:
            try:
                _safe_create_index(tbl, "source")
                _safe_create_index(tbl, "vector", index_type=ANN_INDEX_TYPE, nlist=ANN_NLIST)
                f_name = f"{FILE_INDEX_PREFIX}{library_name}"
                if f_name in db.table_names():
                    ftbl = db.open_table(f_name)
                    _safe_create_index(ftbl, "vector", index_type=ANN_INDEX_TYPE, nlist=FILE_ANN_NLIST)
            except Exception as e:
                results["errors"].append(f"recreate_indices:{e}")
    except Exception as e:
        results["errors"].append(str(e))

    return results

def analyze_query(library_name: str, sample_query: str, limit: int = 100, where_clause: str | None = None) -> dict:
    """Run explain_plan and analyze_plan for a sample query against a library."""
    model = get_embedding_model()
    try:
        tbl = get_or_create_table(library_name)
    except Exception as e:
        return {"error": str(e)}

    qvec = model.encode(sample_query)
    search_obj = tbl.search(qvec)
    if where_clause:
        try:
            search_obj = search_obj.where(where_clause)
        except Exception as e:
            return {"error": f"Invalid where_clause: {e}"}

    explain = None
    analyze = None
    try:
        explain = search_obj.limit(limit).explain_plan(True)
    except Exception as e:
        explain = str(e)
    try:
        # analyze_plan might need an experimental flag in some versions, ignoring failure
        analyze = search_obj.limit(limit).analyze_plan()
    except Exception as e:
        analyze = str(e)

    return {"explain": explain, "analyze": analyze}

# ---------------- Automated tuning helper ----------------
def _extract_elapsed_from_analyze(analyze_output) -> float:
    try:
        if hasattr(analyze_output, 'to_dict'):
            d = analyze_output.to_dict()
        elif isinstance(analyze_output, dict):
            d = analyze_output
        else:
            d = None
    except Exception:
        d = None

    total_ms = 0.0
    if d:
        def walk(node):
            nonlocal total_ms
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == 'elapsed_compute' and isinstance(v, (int, float)):
                        total_ms += float(v)
                    else:
                        walk(v)
            elif isinstance(node, list):
                for it in node:
                    walk(it)
        walk(d)
        if total_ms > 0:
            return total_ms

    try:
        s = str(analyze_output)
        matches = re.findall(r"elapsed_compute\s*=\s*([0-9\.]+)(µs|ms|s)?", s)
        for val, unit in matches:
            v = float(val)
            if unit == 'µs':
                v = v / 1000.0
            elif unit == 's':
                v = v * 1000.0
            total_ms += v
        if total_ms > 0:
            return total_ms
    except Exception:
        pass

    return -1.0

def tune_indices(library_name: str, sample_queries: list[str], param_grid: list[dict], persist: bool = True) -> dict:
    db = get_db_connection()
    try:
        tbl = get_or_create_table(library_name)
    except Exception as e:
        return {"error": str(e)}

    results = {"candidates": []}
    best = None
    best_score = float('inf')

    for params in param_grid:
        from mcp_server.index_config import load_config, save_config
        orig_cfg = load_config()
        cfg = orig_cfg.copy()
        cfg.update(params)
        save_config(cfg)

        try:
            global ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE
            ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()
            try:
                _safe_create_index(tbl, "vector", index_type=ANN_INDEX_TYPE, nlist=ANN_NLIST)
            except Exception:
                pass
            f_name = f"{FILE_INDEX_PREFIX}{library_name}"
            if f_name in db.table_names():
                try:
                    _safe_create_index(db.open_table(f_name), "vector", index_type=ANN_INDEX_TYPE, nlist=FILE_ANN_NLIST)
                except Exception:
                    pass

            total_ms = 0.0
            per_query = []
            for q in sample_queries:
                out = analyze_query(library_name, q)
                an = out.get('analyze')
                elapsed = _extract_elapsed_from_analyze(an)
                per_query.append({'query': q, 'elapsed_ms': elapsed})
                if elapsed > 0:
                    total_ms += elapsed

            results['candidates'].append({'params': params, 'total_elapsed_ms': total_ms, 'per_query': per_query})

            if total_ms >= 0 and total_ms < best_score:
                best_score = total_ms
                best = params

        finally:
            save_config(orig_cfg)
            ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()

    results['recommended'] = best
    if persist and best:
        from mcp_server.index_config import update_config
        update_config(best)

    return results
