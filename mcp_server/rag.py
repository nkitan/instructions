import os
import re
from pathlib import Path
import lancedb
import pyarrow as pa
from sentence_transformers import SentenceTransformer

# --- Configuration ---
BASE_DOCS_DIR = Path(__file__).parent.parent / "llm-docs"
VECTOR_STORE_DIR = Path(__file__).parent / ".vector_store"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"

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
    """Initializes and returns a singleton SentenceTransformer model."""
    global EMBEDDING_MODEL_INSTANCE
    if EMBEDDING_MODEL_INSTANCE is None:
        EMBEDDING_MODEL_INSTANCE = SentenceTransformer(EMBEDDING_MODEL, device='cuda')
    return EMBEDDING_MODEL_INSTANCE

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
    library_path = BASE_DOCS_DIR / library_name
    if not library_path.exists():
        raise FileNotFoundError(f"Documentation directory not found for library: {library_name}")

    # 1. Load and Chunk
    chunks = load_and_chunk_documents(library_path)
    if not chunks:
        raise ValueError(f"No content found to index for library: {library_name}")

    # 2. Embed
    texts = [item['text'] for item in chunks]
    embeddings = model.encode(texts, show_progress_bar=True)

    # 3. Create Schema and Table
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
    return tbl

# --- Search Functionality ---
def search_library(library_name: str, search_term: str, limit: int = 5) -> list[dict]:
    """
    Performs a semantic search within a specific library's documentation.
    """
    model = get_embedding_model()
    
    try:
        table = get_or_create_table(library_name)
    except (FileNotFoundError, ValueError) as e:
        return [{"error": str(e)}]

    # Embed the search term
    query_vector = model.encode(search_term)

    # Perform the search
    result = table.search(query_vector).limit(limit).to_list()

    # Format the results
    formatted_results = [
        {
            "source": item["source"],
            "content": item["text"],
            "score": item["_distance"]
        }
        for item in result
    ]
    return formatted_results
