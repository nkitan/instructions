import os
import re
from pathlib import Path
import lancedb
import pyarrow as pa
from sentence_transformers import SentenceTransformer

from mcp_server.db import ensure_db_initialized, get_library

# --- Configuration ---
BASE_DOCS_DIR = Path(__file__).parent.parent / "llm-docs"
VECTOR_STORE_DIR = Path(__file__).parent / ".vector_store"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"

# Ensure the metadata DB exists
ensure_db_initialized()

# --- Global Variables ---
DB_CONNECTION = None
EMBEDDING_MODEL_INSTANCE = None

# --- Initialization ---
def get_db_connection():
    """Initializes and returns a singleton LanceDB connection."""
    global DB_CONNECTION
    if DB_CONNECTION is None:
        VECTOR_STORE_DIR.mkdir(exist_ok=True)
        DB_CONNECTION = lancedb.connect(VECTOR_STORE_DIR)
    return DB_CONNECTION

def get_embedding_model():
    """Initializes and returns a singleton SentenceTransformer model.

    Tries to use CUDA if available, otherwise falls back to CPU. Any exceptions
    during model load are propagated so callers can handle failures explicitly.
    """
    global EMBEDDING_MODEL_INSTANCE
    if EMBEDDING_MODEL_INSTANCE is None:
        # Prefer CUDA when available, but fall back to CPU gracefully
        device = 'cpu'
        try:
            import torch
            if torch.cuda.is_available():
                device = 'cuda'
        except Exception:
            # If torch isn't available or something goes wrong, default to cpu
            device = 'cpu'

        print(f"Loading embedding model '{EMBEDDING_MODEL}' on device: {device}")
        EMBEDDING_MODEL_INSTANCE = SentenceTransformer(EMBEDDING_MODEL, device=device)
    return EMBEDDING_MODEL_INSTANCE


def embedding_status() -> dict:
    """Return a lightweight status dict about the embedding model.

    This function *may* initialize the model if it isn't already loaded.
    """
    status = {"loaded": False, "device": None, "dim": None, "error": None}
    try:
        model = EMBEDDING_MODEL_INSTANCE
        if model is None:
            model = get_embedding_model()
        # If model is available, expose device and dimension
        status["loaded"] = True
        # SentenceTransformer stores device in _target_device (string) or module param
        dev = getattr(model, '_target_device', None)
        if dev is None:
            # Fallback: try to inspect a parameter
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
    except Exception as e:
        status["error"] = str(e)
    return status

# --- Document Processing ---
def load_and_chunk_documents(library_path: Path) -> list[dict]:
    """Loads and chunks all text-based documents from a library's directory."""
    chunks = []
    text_files = list(library_path.glob("**/*.md")) + list(library_path.glob("**/*.txt"))

    for file_path in text_files:
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            
            # Simple chunking by paragraphs
            paragraphs = content.split("\n\n")
            for para in paragraphs:
                if len(para.strip()) > 50:  # Only consider non-trivial paragraphs
                    chunks.append({
                        "text": para.strip(),
                        "source": str(file_path.relative_to(BASE_DOCS_DIR))
                    })
        except Exception as e:
            print(f"Warning: Could not read or chunk {file_path}: {e}")
    return chunks

# --- Vector Store Management ---
# Constants controlling file-level indexing and search behavior
FILE_INDEX_PREFIX = "files_"
FILE_CANDIDATES = 10           # number of file candidates to pick during stage-1
CHUNKS_PER_FILE = 3            # how many chunks per candidate file to consider

# ANN/index tuning defaults (exposed for admin tuning and persisted to disk)
from mcp_server.index_config import get_config

def _reload_ann_config():
    cfg = get_config()
    return cfg.get("ann_index_type", "ivf_pq"), int(cfg.get("ann_nlist", 128)), int(cfg.get("file_ann_nlist", 64)), int(cfg.get("ann_nprobe", 8))

ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()


def _safe_create_index(tbl, column: str, **kwargs):
    """Try to create an index on `column` and ignore failures.

    LanceDB provides powerful index APIs. Creating a vector ANN index and
    scalar indexes on frequently filtered columns (like `source`) greatly
    improves query performance — see the attached `lancedb-doc` for details.
    """
    try:
        # Many LanceDB versions expose a `create_index` method. We call it
        # defensively to avoid failing on older/newer clients that differ.
        tbl.create_index(column, **kwargs)
        print(f"Created index on {column} (params: {kwargs})")
    except Exception as e:
        print(f"Could not create index on {column}: {e}")


def get_or_create_table(library_name: str):
    """
    Retrieves a LanceDB table for a library. If it doesn't exist, it creates it
    by loading, chunking, and embedding the library's documentation.

    This version uses the SQLite metadata DB to locate library doc paths and
    validates presence before indexing. It also creates a lightweight
    "file-level" index (table `files_{library_name}`) which stores a single
    embedding per file (filename + heading + snippet). This enables a
    two-stage retrieval strategy: (1) find relevant files, (2) search chunks
    only within those files — reducing compute and improving relevance.
    """
    db = get_db_connection()
    model = get_embedding_model()

    if library_name in db.table_names():
        return db.open_table(library_name)

    print(f"Table '{library_name}' not found. Creating new table...")

    # Try to retrieve library metadata from the SQLite DB
    lib = get_library(library_name)
    if lib is None:
        # Backwards compatibility: fall back to checking the filesystem directly
        library_path = BASE_DOCS_DIR / library_name
        if not library_path.exists():
            raise FileNotFoundError(f"Documentation directory not found for library: {library_name}")
    else:
        library_path = Path(lib.get("docs_path", ""))
        if not library_path.exists():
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
        pa.field("source", pa.string())
    ])
    
    data = [
        {"vector": emb.tolist(), "text": chunks[i]['text'], "source": chunks[i]['source']}
        for i, emb in enumerate(embeddings)
    ]

    print(f"Creating table '{library_name}' with {len(data)} chunks...")
    tbl = db.create_table(library_name, data=data, schema=schema)

    # --- Indexing optimizations ---
    # Create a scalar index on `source` (frequently used for filtering).
    # LanceDB docs recommend creating scalar indexes for columns used in WHERE
    # clauses to dramatically reduce search scope for pre-filtering.
    _safe_create_index(tbl, "source")

    # Reload ANN settings from persisted config and create ANN index accordingly
    global ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE
    ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()
    _safe_create_index(tbl, "vector", index_type=ANN_INDEX_TYPE, nlist=ANN_NLIST)

    # --- File-level index: one embedding per filename ---
    # Group chunks by source (file) and compute a lightweight summary per file.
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
                # crude heading extraction
                lines = t.splitlines()
                for ln in lines:
                    if ln.strip().startswith('#'):
                        first_heading = ln.strip('# ').strip()
                        break
                if first_heading:
                    break
        snippet = texts[0][:200].replace('\n', ' ')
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
        # Create the files table (if an older table exists, keep it simple by overwriting)
        if files_table_name in db.table_names():
            db.open_table(files_table_name)
        else:
            ftbl = db.create_table(files_table_name, data=files_data, schema=file_schema)
            _safe_create_index(ftbl, "file")
            _safe_create_index(ftbl, "vector", index_type="ivf_pq", nlist=64)

    return tbl

# --- Search Functionality ---
def search_library(library_name: str, search_term: str, limit: int = 5) -> list[dict]:
    """
    Performs a two-stage semantic search within a specific library's documentation.

    Stage 1: a *lightweight* semantic search over the per-file embeddings
             (table: `files_{library}`) to pick relevant files.
    Stage 2: a focused chunk-level search limited to the top candidate files
             (using a filter on the `source` field). If the file-level index is
             unavailable or yields no results, this falls back to a full-table
             search.

    This approach follows the LanceDB guidance: create scalar indices on
    frequently-filtered columns (e.g., `source`) and use pre-filtering to
    reduce the vector search scope when possible.
    """
    model = get_embedding_model()

    try:
        table = get_or_create_table(library_name)
    except (FileNotFoundError, ValueError) as e:
        return [{"error": str(e)}]

    # Embed the search term once
    query_vector = model.encode(search_term)

    db = get_db_connection()

    # --- Stage 1: file-level search (fast, cheap) ---
    files_table_name = f"{FILE_INDEX_PREFIX}{library_name}"
    candidate_files = []
    try:
        if files_table_name in db.table_names():
            f_tbl = db.open_table(files_table_name)
            file_results = f_tbl.search(query_vector).limit(FILE_CANDIDATES).to_list()
            candidate_files = [r["file"] for r in file_results]
    except Exception as e:
        # If file-level search fails for any reason, fall back to chunk-level
        print(f"File-level search failed: {e}")
        candidate_files = []

    # --- Stage 2: chunk-level search filtered by candidate files ---
    results = []
    try:
        if candidate_files:
            # Build a SQL-friendly IN() list; escape single quotes if present
            files_sql = ",".join([f"'{f.replace("'","''")}'" for f in candidate_files])
            where_clause = f"(source IN ({files_sql}))"
            # Pre-filtering is preferred (reduces search scope). We request more
            # results (CHUNKS_PER_FILE * number_of_files) and then trim to limit.
            results = table.search(query_vector).where(where_clause).limit(limit * CHUNKS_PER_FILE).to_list()

            # If we didn't get enough covered results, fall back to an unfiltered search
            if len(results) < limit:
                fallback = table.search(query_vector).limit(limit).to_list()
                # merge, avoiding duplicates by (content, source)
                seen = set((r['source'], r['text']) for r in results)
                for r in fallback:
                    key = (r['source'], r['text'])
                    if key not in seen:
                        results.append(r)
                        seen.add(key)
                # sort and take the top `limit`
                results = sorted(results, key=lambda x: x.get("_distance", float('inf')))[:limit]
            else:
                results = results[:limit]
        else:
            # No file-level candidates: full-table search (original behavior)
            results = table.search(query_vector).limit(limit).to_list()
    except Exception as e:
        # As a last resort, return an error-like structure for the caller to surface
        return [{"error": f"Search failed: {e}"}]

    # Format results for the API consumer
    formatted_results = [
        {
            "source": item.get("source"),
            "content": item.get("text"),
            "score": item.get("_distance")
        }
        for item in results
    ]
    
    # --- Admin helpers: rebuilding and analyzing indexes ---
    return formatted_results


def rebuild_library(library_name: str, rebuild_chunks: bool = True, rebuild_file_index: bool = True, recreate_indices: bool = True) -> dict:
    """Rebuild the LanceDB artifacts for a library.

    - rebuild_chunks: Drop and recreate the chunk-level table for the library.
    - rebuild_file_index: Drop and recreate the per-file index table.`files_{library}`.
    - recreate_indices: Recreate scalar/vector indices after tables are rebuilt.

    This function is defensive: it tries to use the LanceDB API to drop tables
    and will remove underlying table directories as a fallback. It then calls
    `get_or_create_table` to perform the full indexing pass.
    """
    db = get_db_connection()
    results = {"dropped": [], "created": False, "errors": []}

    def _drop_table(name: str):
        try:
            if name in db.table_names():
                try:
                    db.drop_table(name)
                    results["dropped"].append(name)
                except Exception:
                    # Best-effort fallback: remove underlying directory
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

    # Recreate by calling the normal get_or_create_table, which will (re)build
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
    """Run explain_plan and analyze_plan for a sample query against a library.

    Returns a dict with keys `explain` and `analyze` containing the respective
    outputs. This is a helper intended for interactive tuning and debugging.
    """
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
        analyze = search_obj.limit(limit).analyze_plan()
    except Exception as e:
        analyze = str(e)

    return {"explain": explain, "analyze": analyze}


# ---------------- Automated tuning helper ----------------
def _extract_elapsed_from_analyze(analyze_output) -> float:
    """Best-effort extract of elapsed compute numbers (in milliseconds) from
    analyze_plan output. We handle both dict-like outputs and raw strings.
    Returns total elapsed compute across the plan or -1.0 if parsing fails.
    """
    # If it's a dict-like object with metrics, try to traverse and sum elapsed_compute
    try:
        # If the analyze output is an object with a to_dict-like structure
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
        # traverse and sum any `elapsed_compute` numeric fields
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

    # Fallback: search for time-like patterns in string
    try:
        s = str(analyze_output)
        import re
        # look for patterns like elapsed_compute=123.45ms or elapsed_compute=123.45µs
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
    """Automated tuning helper.

    - `param_grid` is a list of parameter dicts, e.g. `[{"ann_nlist":32},{"ann_nlist":64}]`.
    - For each candidate param set we (best-effort):
      * update the index config (temporarily)
      * recreate the ANN index on the table
      * run `analyze_query` for each sample query and sum the elapsed time
    - Returns a dict describing each candidate's aggregated metrics and the
      recommended best candidate (minimum total elapsed_compute).

    Note: this operation is potentially expensive since it may recreate the
    ANN index and run multiple analyze/queries. Use `persist=False` to avoid
    saving the best configuration automatically.
    """
    db = get_db_connection()
    try:
        tbl = get_or_create_table(library_name)
    except Exception as e:
        return {"error": str(e)}

    results = {"candidates": []}
    best = None
    best_score = float('inf')

    for params in param_grid:
        # Update in-memory config and persist temporarily
        from mcp_server.index_config import load_config, save_config
        orig_cfg = load_config()
        cfg = orig_cfg.copy()
        cfg.update(params)
        save_config(cfg)

        # Recreate/create index with the candidate params
        try:
            # reload local vars
            global ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE
            ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()
            # Try to create index on main table and file table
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

            # Run analysis on sample queries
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
            # restore original config
            save_config(orig_cfg)
            ANN_INDEX_TYPE, ANN_NLIST, FILE_ANN_NLIST, ANN_NPROBE = _reload_ann_config()

    results['recommended'] = best
    if persist and best:
        from mcp_server.index_config import update_config
        update_config(best)

    return results
