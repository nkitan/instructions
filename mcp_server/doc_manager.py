"""
Documentation Manager for on-demand library documentation downloads.

Provides functionality to:
- Check if docs exist locally
- Download docs on-demand from libraries.json
- Track not-found libraries
- Interface with fetch_docs.py for actual downloading
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import httpx

from mcp_server.logging_config import get_logger, log_exception

logger = get_logger(__name__)

# ═══════════════════════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════════════════════

# Paths relative to project root
PROJECT_ROOT = Path(__file__).parent.parent
BASE_DOCS_DIR = PROJECT_ROOT / "llm-docs"
LIBRARIES_FILE = PROJECT_ROOT / "libraries.json"
BARE_MINIMUMS_FILE = PROJECT_ROOT / "bare-minimums.json"
NOT_FOUND_FILE = PROJECT_ROOT / "not-found.json"

MAX_CONCURRENCY = 10
DOWNLOAD_TIMEOUT = 60.0


# ═══════════════════════════════════════════════════════════════════════════════
# Library Catalog
# ═══════════════════════════════════════════════════════════════════════════════

_libraries_cache: Optional[Dict[str, dict]] = None
_libraries_cache_time: float = 0


def _load_libraries() -> Dict[str, dict]:
    """Load and cache libraries.json as a name -> library mapping."""
    global _libraries_cache, _libraries_cache_time
    
    # Reload if file changed
    try:
        mtime = LIBRARIES_FILE.stat().st_mtime
        if _libraries_cache is not None and mtime <= _libraries_cache_time:
            return _libraries_cache
    except Exception:
        pass
    
    if not LIBRARIES_FILE.exists():
        logger.warning(f"Libraries file not found: {LIBRARIES_FILE}")
        return {}
    
    try:
        with open(LIBRARIES_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        libs = {lib["name"]: lib for lib in data.get("libraries", [])}
        _libraries_cache = libs
        _libraries_cache_time = LIBRARIES_FILE.stat().st_mtime
        logger.info(f"Loaded {len(libs)} libraries from catalog")
        return libs
    except Exception as e:
        log_exception(logger, "Failed to load libraries.json", e)
        return {}


def get_library(name: str) -> Optional[dict]:
    """Get library definition by name (case-insensitive)."""
    libs = _load_libraries()
    
    # Try exact match first
    if name in libs:
        return libs[name]
    
    # Try lowercase match
    name_lower = name.lower()
    for lib_name, lib in libs.items():
        if lib_name.lower() == name_lower:
            return lib
    
    return None


def is_known_library(name: str) -> bool:
    """Check if library exists in libraries.json."""
    return get_library(name) is not None


def list_known_libraries() -> List[str]:
    """List all known library names."""
    return list(_load_libraries().keys())


# ═══════════════════════════════════════════════════════════════════════════════
# Bare Minimums
# ═══════════════════════════════════════════════════════════════════════════════

def load_bare_minimums() -> List[str]:
    """Load list of essential libraries to download on init."""
    if not BARE_MINIMUMS_FILE.exists():
        logger.warning(f"Bare minimums file not found: {BARE_MINIMUMS_FILE}")
        return []
    
    try:
        with open(BARE_MINIMUMS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data.get("libraries", [])
    except Exception as e:
        log_exception(logger, "Failed to load bare-minimums.json", e)
        return []


def get_bare_minimum_libraries() -> List[dict]:
    """Get full library definitions for bare minimum libraries."""
    names = load_bare_minimums()
    libs = []
    
    for name in names:
        lib = get_library(name)
        if lib:
            libs.append(lib)
        else:
            logger.warning(f"Bare minimum library not in catalog: {name}")
    
    return libs


# ═══════════════════════════════════════════════════════════════════════════════
# Not-Found Tracking
# ═══════════════════════════════════════════════════════════════════════════════

def _load_not_found() -> Dict[str, Any]:
    """Load not-found.json."""
    if not NOT_FOUND_FILE.exists():
        return {"description": "Libraries that were queried but not found", "not_found": []}
    
    try:
        with open(NOT_FOUND_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {"description": "Libraries that were queried but not found", "not_found": []}


def _save_not_found(data: Dict[str, Any]) -> None:
    """Save not-found.json."""
    try:
        with open(NOT_FOUND_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        log_exception(logger, "Failed to save not-found.json", e)


def track_not_found(library_name: str) -> None:
    """Add a library to the not-found list."""
    data = _load_not_found()
    not_found_list = data.get("not_found", [])
    
    # Check if already tracked
    for entry in not_found_list:
        if isinstance(entry, dict) and entry.get("name") == library_name:
            # Update last_queried
            entry["last_queried"] = datetime.utcnow().isoformat()
            entry["query_count"] = entry.get("query_count", 1) + 1
            _save_not_found(data)
            return
        elif isinstance(entry, str) and entry == library_name:
            # Migrate string to dict format
            not_found_list.remove(entry)
            break
    
    # Add new entry
    not_found_list.append({
        "name": library_name,
        "first_queried": datetime.utcnow().isoformat(),
        "last_queried": datetime.utcnow().isoformat(),
        "query_count": 1
    })
    data["not_found"] = not_found_list
    _save_not_found(data)
    logger.info(f"Tracked not-found library: {library_name}")


def get_not_found_libraries() -> List[Dict[str, Any]]:
    """Get list of not-found libraries with metadata."""
    data = _load_not_found()
    return data.get("not_found", [])


def clear_not_found(library_name: Optional[str] = None) -> int:
    """Clear not-found entries. If name provided, clear only that one."""
    data = _load_not_found()
    not_found_list = data.get("not_found", [])
    
    if library_name:
        original_len = len(not_found_list)
        data["not_found"] = [
            e for e in not_found_list
            if not (isinstance(e, dict) and e.get("name") == library_name)
            and not (isinstance(e, str) and e == library_name)
        ]
        removed = original_len - len(data["not_found"])
    else:
        removed = len(not_found_list)
        data["not_found"] = []
    
    _save_not_found(data)
    return removed


# ═══════════════════════════════════════════════════════════════════════════════
# Local Docs Check
# ═══════════════════════════════════════════════════════════════════════════════

def has_local_docs(library_name: str) -> bool:
    """Check if documentation exists locally for a library."""
    docs_dir = BASE_DOCS_DIR / library_name
    
    if not docs_dir.exists():
        return False
    
    if not docs_dir.is_dir():
        return False
    
    # Check for at least one file
    try:
        files = list(docs_dir.iterdir())
        return len(files) > 0
    except Exception:
        return False


def get_local_docs_path(library_name: str) -> Optional[Path]:
    """Get the path to local docs if they exist."""
    if has_local_docs(library_name):
        return BASE_DOCS_DIR / library_name
    return None


def list_local_libraries() -> List[str]:
    """List libraries that have local documentation."""
    if not BASE_DOCS_DIR.exists():
        return []
    
    local_libs = []
    for child in BASE_DOCS_DIR.iterdir():
        if child.is_dir() and any(child.iterdir()):
            local_libs.append(child.name)
    
    return sorted(local_libs)


# ═══════════════════════════════════════════════════════════════════════════════
# On-Demand Download
# ═══════════════════════════════════════════════════════════════════════════════

class OnDemandDownloader:
    """Async downloader for on-demand library documentation."""
    
    def __init__(self):
        self.headers = {"User-Agent": "Mozilla/5.0 (PodlabDocFetcher/2.0)"}
        self.visited_urls: Set[str] = set()
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
        self.client: Optional[httpx.AsyncClient] = None
    
    async def __aenter__(self):
        self.client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=DOWNLOAD_TIMEOUT,
            headers=self.headers,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=MAX_CONCURRENCY)
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.client:
            await self.client.aclose()
    
    def _is_text_response(self, response: httpx.Response, url: str) -> bool:
        """Check if response is a text file we want to save."""
        url_lower = url.lower()
        if url_lower.endswith('.txt') or url_lower.endswith('.md'):
            return True
        
        ctype = response.headers.get('content-type', '')
        if ctype:
            ctype = ctype.split(';', 1)[0].strip().lower()
            if ctype.startswith('text/') and ctype != 'text/html':
                return True
            return False
        
        # Fallback: binary check
        snippet = response.content[:4096]
        return b'\x00' not in snippet
    
    def _sanitize_write(self, path: Path, text: str) -> None:
        """Write file with proper permissions."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        try:
            path.chmod(0o644)
        except Exception:
            pass
    
    async def download_file(self, url: str, dest_path: Path) -> bool:
        """Download a single file."""
        if url in self.visited_urls:
            return True
        
        if dest_path.exists():
            self.visited_urls.add(url)
            return True
        
        async with self.semaphore:
            if url in self.visited_urls or dest_path.exists():
                return True
            
            try:
                response = await self.client.get(url)
                if response.status_code == 404:
                    return False
                response.raise_for_status()
                
                if not self._is_text_response(response, url):
                    return False
                
                self._sanitize_write(dest_path, response.text)
                self.visited_urls.add(url)
                logger.debug(f"Downloaded: {dest_path.name}")
                return True
            except httpx.ReadTimeout:
                logger.warning(f"Timeout downloading: {url}")
                return False
            except Exception as e:
                logger.warning(f"Download failed for {url}: {e}")
                return False
    
    async def process_llms_txt(self, url: str, target_dir: Path) -> int:
        """Process an llms.txt index file and download linked docs."""
        if url in self.visited_urls:
            return 0
        
        downloaded = 0
        
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            
            response = await self.client.get(url)
            response.raise_for_status()
            content = response.text
            self.visited_urls.add(url)
            
            # Save the index
            idx_name = urlparse(url).path.split('/')[-1] or "llms-index.txt"
            if 'text/html' not in response.headers.get('content-type', '').lower():
                self._sanitize_write(target_dir / idx_name, content)
                downloaded += 1
            
            # Parse links
            links = re.findall(r'\[.*?\]\((https?://.*?\.txt|https?://.*?\.md)\)', content)
            raw_urls = re.findall(r'(https?://[^\s]+\.(?:txt|md))', content)
            all_urls = set(links + raw_urls)
            
            if all_urls:
                tasks = []
                for link in all_urls:
                    name = urlparse(link).path.split('/')[-1]
                    tasks.append(self.download_file(link, target_dir / name))
                
                results = await asyncio.gather(*tasks)
                downloaded += sum(1 for r in results if r)
            
            return downloaded
        except Exception as e:
            logger.warning(f"Error processing index {url}: {e}")
            return downloaded
    
    def fetch_github_folders(self, repo_url: str, folders: List[str], 
                            target_dir: Path, rename_map: Dict[str, str] = None) -> int:
        """Sync git sparse checkout operation."""
        rename_map = rename_map or {}
        downloaded = 0
        
        # Check if already exists
        all_exist = all((target_dir / rename_map.get(f, f)).exists() for f in folders)
        if all_exist:
            return 0
        
        logger.info(f"Cloning folders from {repo_url}...")
        temp_dir = Path(".temp_git_sync_ondemand")
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", repo_url, str(temp_dir)],
                check=True, capture_output=True
            )
            
            import os
            cwd = os.getcwd()
            os.chdir(temp_dir)
            try:
                subprocess.run(["git", "sparse-checkout", "set"] + folders, check=True, capture_output=True)
            finally:
                os.chdir(cwd)
            
            for folder in folders:
                src = temp_dir / folder
                if src.exists():
                    local_name = rename_map.get(folder, folder)
                    dst = target_dir / local_name
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst)
                    downloaded += 1
                    logger.debug(f"Extracted: {local_name}")
        except Exception as e:
            logger.warning(f"Git error: {e}")
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir)
        
        return downloaded
    
    async def download_library(self, lib: dict) -> Tuple[bool, int]:
        """Download all documentation for a library."""
        name = lib["name"]
        dest = BASE_DOCS_DIR / name
        total_downloaded = 0
        
        logger.info(f"Downloading documentation for: {name}")
        
        for src in lib.get("sources", []):
            if src["type"] == "llms_txt":
                for url in src.get("urls", []):
                    count = await self.process_llms_txt(url, dest)
                    total_downloaded += count
            elif src["type"] == "github_folder":
                count = await asyncio.to_thread(
                    self.fetch_github_folders,
                    src["repo"],
                    src["folders"],
                    dest,
                    src.get("rename_map")
                )
                total_downloaded += count
        
        success = total_downloaded > 0 or has_local_docs(name)
        if success:
            logger.info(f"Downloaded {total_downloaded} files for {name}")
        else:
            logger.warning(f"No documentation found for {name}")
        
        return success, total_downloaded


async def download_library_docs(library_name: str) -> Tuple[bool, str]:
    """
    Download documentation for a library on-demand.
    
    Returns:
        Tuple of (success, message)
    """
    # Check if already downloaded
    if has_local_docs(library_name):
        return True, f"Documentation already exists for {library_name}"
    
    # Find library in catalog
    lib = get_library(library_name)
    if not lib:
        track_not_found(library_name)
        return False, f"Library not found in catalog: {library_name}"
    
    # Download
    try:
        async with OnDemandDownloader() as downloader:
            success, count = await downloader.download_library(lib)
        
        if success:
            return True, f"Downloaded {count} files for {library_name}"
        else:
            return False, f"No documentation found for {library_name}"
    except Exception as e:
        log_exception(logger, f"Failed to download docs for {library_name}", e)
        return False, f"Download failed: {str(e)}"


async def ensure_docs_available(library_name: str) -> Tuple[bool, Optional[Path]]:
    """
    Ensure documentation is available for a library.
    Downloads on-demand if not present.
    
    Returns:
        Tuple of (success, docs_path or None)
    """
    # Check local first
    if has_local_docs(library_name):
        return True, BASE_DOCS_DIR / library_name
    
    # Check if known
    if not is_known_library(library_name):
        track_not_found(library_name)
        logger.info(f"Unknown library queried: {library_name}")
        return False, None
    
    # Download on-demand
    logger.info(f"Downloading docs on-demand for: {library_name}")
    success, msg = await download_library_docs(library_name)
    
    if success:
        return True, BASE_DOCS_DIR / library_name
    
    return False, None


# ═══════════════════════════════════════════════════════════════════════════════
# Stats and Info
# ═══════════════════════════════════════════════════════════════════════════════

def get_doc_stats() -> Dict[str, Any]:
    """Get statistics about documentation state."""
    local_libs = list_local_libraries()
    known_libs = list_known_libraries()
    bare_mins = load_bare_minimums()
    not_found = get_not_found_libraries()
    
    # Calculate storage size
    total_size = 0
    if BASE_DOCS_DIR.exists():
        for f in BASE_DOCS_DIR.rglob("*"):
            if f.is_file():
                total_size += f.stat().st_size
    
    return {
        "local_libraries": len(local_libs),
        "known_libraries": len(known_libs),
        "bare_minimum_count": len(bare_mins),
        "not_found_count": len(not_found),
        "storage_bytes": total_size,
        "storage_mb": round(total_size / (1024 * 1024), 2),
        "docs_path": str(BASE_DOCS_DIR),
    }
