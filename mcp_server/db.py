import sqlite3
from pathlib import Path
import json
import re
from typing import List, Optional, Dict

from ddgs import DDGS

BASE_DOCS_DIR = Path(__file__).parent.parent / "llm-docs"
DB_PATH = Path(__file__).parent / "libraries.db"

URL_RE = re.compile(r"https?://\S+")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_connection()
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS libraries (
                name TEXT PRIMARY KEY,
                llms_urls TEXT,
                docs_path TEXT,
                description TEXT
            )
            """
        )
        # Skills metadata table
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS skills_metadata (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                platform TEXT NOT NULL,
                description TEXT,
                file_path TEXT UNIQUE,
                folder_path TEXT,
                has_scripts INTEGER DEFAULT 0,
                has_examples INTEGER DEFAULT 0,
                has_references INTEGER DEFAULT 0,
                indexed_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(name, platform)
            )
            """
        )
        # Create index for faster platform lookups
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_skills_platform 
            ON skills_metadata(platform)
            """
        )
    conn.close()


def upsert_library(name: str, urls: List[str], docs_path: str, description: Optional[str]) -> None:
    conn = get_connection()
    with conn:
        conn.execute(
            """
            INSERT INTO libraries(name, llms_urls, docs_path, description)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                llms_urls=excluded.llms_urls,
                docs_path=excluded.docs_path,
                description=excluded.description
            """,
            (name, json.dumps(urls), docs_path, description),
        )
    conn.close()


def get_library(name: str) -> Optional[Dict]:
    conn = get_connection()
    cur = conn.execute("SELECT * FROM libraries WHERE name = ?", (name,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {
        "name": row["name"],
        "llms_urls": json.loads(row["llms_urls"] or "[]"),
        "docs_path": row["docs_path"],
        "description": row["description"],
    }


def list_libraries() -> List[Dict]:
    conn = get_connection()
    cur = conn.execute("SELECT * FROM libraries")
    rows = cur.fetchall()
    conn.close()
    results = []
    for row in rows:
        results.append({
            "name": row["name"],
            "llms_urls": json.loads(row["llms_urls"] or "[]"),
            "docs_path": row["docs_path"],
            "description": row["description"],
        })
    return results


def extract_urls_from_file(file_path: Path) -> List[str]:
    try:
        text = file_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    return URL_RE.findall(text)


def fetch_description_from_web(name: str) -> Optional[str]:
    try:
        ddgs = DDGS()
        results = ddgs.text(name, max_results=1)
        if results:
            # prefer body, then title
            first = results[0]
            return first.get("body") or first.get("title")
    except Exception:
        # network issues or DDGS not installed/available
        return None
    return None


def sync_from_filesystem(fetch_descriptions: bool = True) -> None:
    """Scan `llm-docs` for library folders and populate/update the SQLite database.

    For each top-level directory in `llm-docs` we look for a `llms.txt` file. If not found,
    we look for any .txt file at the library root and extract URLs from it.
    """
    init_db()

    for child in sorted(BASE_DOCS_DIR.iterdir()):
        if not child.is_dir():
            continue
        name = child.name
        # Prefer a file named exactly 'llms.txt'
        txt_file = child / "llms.txt"
        if not txt_file.exists():
            # fallback: any .txt file in the root
            candidates = [p for p in child.glob("*.txt")]
            if candidates:
                txt_file = candidates[0]
            else:
                txt_file = None

        urls = []
        if txt_file:
            urls = extract_urls_from_file(txt_file)

        desc = None
        if fetch_descriptions:
            desc = fetch_description_from_web(name)

        upsert_library(name, urls, str(child), desc)


def ensure_db_initialized() -> None:
    init_db()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Sync mcp_server library metadata DB from the local llm-docs folder")
    parser.add_argument("--no-fetch", action="store_true", help="Do not fetch descriptions from the web via DDGS")
    args = parser.parse_args()

    print("Initializing DB and syncing libraries from filesystem...")
    init_db()
    sync_from_filesystem(fetch_descriptions=(not args.no_fetch))
    print("Done. Use the server endpoints to view libraries (/libraries).")
