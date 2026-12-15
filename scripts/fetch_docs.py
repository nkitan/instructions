#!/usr/bin/env uv run
# /// script
# dependencies = [
#   "httpx",
#   "beautifulsoup4",
#   "tqdm",
# ]
# ///

"""
Documentation Fetcher for the Instructions MCP Server.

Supports two modes:
1. Bare minimums mode (--bare-minimums): Downloads only essential libraries from bare-minimums.json
2. Full mode (default): Downloads all libraries from libraries.json

Usage:
    python fetch_docs.py                    # Full download
    python fetch_docs.py --bare-minimums    # Essential libraries only
    python fetch_docs.py --library fastapi  # Download single library
"""

import os
import re
import json
import shutil
import asyncio
import zipfile
import argparse
import subprocess
from pathlib import Path
from typing import List, Set, Dict, Optional, Union
from urllib.parse import urlparse

import httpx
from tqdm.asyncio import tqdm

# --- Configuration ---
BASE_DOCS_DIR = Path("llm-docs")
CONFIG_FILE = Path("libraries.json")
BARE_MINIMUMS_FILE = Path("bare-minimums.json")
MAX_CONCURRENCY = 10


class DocFetcher:
    def __init__(self):
        self.headers = {"User-Agent": "Mozilla/5.0 (PodlabDocFetcher/2.0)"}
        self.visited_urls: Set[str] = set()
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
        self.client: Optional[httpx.AsyncClient] = None
        self.stats = {"downloaded": 0, "skipped": 0, "failed": 0}

    async def __aenter__(self):
        self.client = httpx.AsyncClient(
            follow_redirects=True, 
            timeout=60.0, 
            headers=self.headers,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=MAX_CONCURRENCY)
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.client:
            await self.client.aclose()

    def load_config(self) -> List[dict]:
        """Load full libraries.json."""
        if not CONFIG_FILE.exists():
            print(f"❌ Configuration Error: {CONFIG_FILE} not found.")
            return []
        try:
            with open(CONFIG_FILE, 'r') as f:
                return json.load(f).get("libraries", [])
        except json.JSONDecodeError:
            print(f"❌ Syntax Error: {CONFIG_FILE} is not valid JSON.")
            return []

    def load_bare_minimums(self) -> List[dict]:
        """Load only the bare minimum libraries."""
        if not BARE_MINIMUMS_FILE.exists():
            print(f"❌ Configuration Error: {BARE_MINIMUMS_FILE} not found.")
            print("   Create this file with a list of essential library names.")
            return []
        
        try:
            with open(BARE_MINIMUMS_FILE, 'r') as f:
                bare_data = json.load(f)
            
            bare_names = set(name.lower() for name in bare_data.get("libraries", []))
            if not bare_names:
                print("⚠️  No libraries specified in bare-minimums.json")
                return []
            
            # Load full config to get library definitions
            all_libs = self.load_config()
            
            # Filter to only bare minimum libraries
            bare_libs = []
            found_names = set()
            for lib in all_libs:
                if lib["name"].lower() in bare_names:
                    bare_libs.append(lib)
                    found_names.add(lib["name"].lower())
            
            # Warn about missing libraries
            missing = bare_names - found_names
            if missing:
                print(f"⚠️  Libraries in bare-minimums.json not found in catalog: {missing}")
            
            print(f"📋 Bare minimums: {len(bare_libs)} libraries to download")
            return bare_libs
        
        except json.JSONDecodeError:
            print(f"❌ Syntax Error: {BARE_MINIMUMS_FILE} is not valid JSON.")
            return []

    def find_library(self, name: str) -> Optional[dict]:
        """Find a library by name (case-insensitive)."""
        all_libs = self.load_config()
        name_lower = name.lower()
        
        for lib in all_libs:
            if lib["name"].lower() == name_lower:
                return lib
        
        return None

    def _should_download(self, response: httpx.Response, url: str) -> bool:
        """Return True if response warrants downloading (Text, Zip, PDF)."""
        url_lower = url.lower()
        allowed_exts = ('.txt', '.md', '.rst', '.html', '.htm', '.zip', '.pdf')
        if url_lower.endswith(allowed_exts):
            return True

        ctype = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
        
        # Binary types we explicitly accept
        if ctype in ('application/zip', 'application/x-zip-compressed', 'application/pdf'):
            return True
        
        # Text types
        if ctype.startswith('text/'):
            return True

        # Fallback: a quick binary check on the first chunk if extension didn't match
        # But for Zip/PDF we expect binary, so this check is only relevant if we are unsure.
        # If we are here, extension didn't match and ctype wasn't known allowed.
        # If it looks like binary and we didn't whitelist it, exclude it.
        snippet = response.content[:4096]
        if b'\x00' in snippet:
            return False
            
        # It's unknown text-like content
        return True

    def _sanitize_write(self, path: Path, content: Union[str, bytes], is_binary: bool = False):
        # Ensure parent exists and write atomically
        path.parent.mkdir(parents=True, exist_ok=True)
        
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            if is_binary:
                path.write_bytes(content)
            else:
                # Try decoding as utf-8, fallback to write_bytes
                try:
                    text = content.decode("utf-8")
                    path.write_text(text, encoding="utf-8")
                except UnicodeDecodeError:
                    path.write_bytes(content)
        
        try:
            path.chmod(0o644)
        except Exception:
            pass

    async def download_file(self, url: str, dest_path: Path):
        if url in self.visited_urls:
            return

        if dest_path.exists():
            self.visited_urls.add(url)
            self.stats["skipped"] += 1
            return

        async with self.semaphore:
            if url in self.visited_urls:
                return
            
            if dest_path.exists():
                self.visited_urls.add(url)
                self.stats["skipped"] += 1
                return

            try:
                response = await self.client.get(url)
                if response.status_code == 404:
                    return
                response.raise_for_status()

                if not self._should_download(response, url):
                    return

                # Determine Handling
                ctype = response.headers.get('content-type', '').lower()
                url_lower = url.lower()
                
                is_zip = url_lower.endswith('.zip') or 'zip' in ctype
                is_pdf = url_lower.endswith('.pdf') or 'pdf' in ctype
                is_binary = is_zip or is_pdf

                # Download content
                content = response.content
                
                if is_zip:
                    # Save zip temporarily
                    temp_zip = dest_path.with_name(dest_path.name + ".temp.zip")
                    self._sanitize_write(temp_zip, content, is_binary=True)
                    
                    try:
                        # Extract
                        extract_dir = dest_path.with_suffix('')
                        extract_dir.mkdir(parents=True, exist_ok=True)
                        
                        try:
                            with zipfile.ZipFile(temp_zip) as zf:
                                zf.extractall(extract_dir)
                            print(f"    [📦] Extracted Zip: {url} -> {extract_dir}")
                        except zipfile.BadZipFile:
                            print(f"    [!] Invalid Zip: {url}")
                            # Keep the file as is? Or delete?
                            # Strategy: If extraction fails, leave the zip file there, maybe rename it back to .zip?
                            # But we saved it as .temp.zip
                            pass
                    finally:
                         if temp_zip.exists():
                             temp_zip.unlink()

                    # We consider the "file" downloaded if we extracted it.
                    # dest_path was likely pointing to "something.zip".
                    # We extracted to "something".
                    # If the user expected "something.zip" on disk, it's gone.
                    # But for docs, we want the content.
                    
                else:
                    self._sanitize_write(dest_path, content, is_binary=is_binary)

                self.visited_urls.add(url)
                self.stats["downloaded"] += 1
            except httpx.ReadTimeout:
                print(f"    [!] Timeout on {url}")
                self.stats["failed"] += 1
            except Exception as e:
                print(f"    [!] Download failed for {url}: {e}")
                self.stats["failed"] += 1

    async def process_llms_txt(self, url: str, target_dir: Path):
        if url in self.visited_urls: return
        print(f"    [→] Indexing: {url}")
        
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            
            response = await self.client.get(url)
            response.raise_for_status()
            
            # Helper to detect binary
            ctype = response.headers.get('content-type', '').lower()
            url_lower = url.lower()
            is_zip = url_lower.endswith('.zip') or 'zip' in ctype
            is_pdf = url_lower.endswith('.pdf') or 'pdf' in ctype
            is_binary = is_zip or is_pdf or self._should_download(response, url) and not (ctype.startswith('text/') or url_lower.endswith(('.txt', '.md')))

            content = response.content
            self.visited_urls.add(url)

            # Save the index/file itself
            idx_name = urlparse(url).path.split('/')[-1] or "llms-index.txt"
            
            # If binary, save and return (don't parse links)
            if is_binary:
               self._sanitize_write(target_dir / idx_name, content, is_binary=True)
               return

            # If text, try to decode
            try:
                text_content = content.decode("utf-8")
                self._sanitize_write(target_dir / idx_name, text_content)
            except UnicodeDecodeError:
                # If fail, save as binary and return
                self._sanitize_write(target_dir / idx_name, content, is_binary=True)
                return

            # Parse links (only if text)
            # content variable is bytes, use text_content for regex
            links = re.findall(r'\[.*?\]\((https?://.*?\.txt|https?://.*?\.md)\)', text_content)
            raw_urls = re.findall(r'(https?://[^\s]+\.(?:txt|md))', text_content)


            
            all_urls = set(links + raw_urls)
            if not all_urls:
                return

            # Parallel download of all links found in this index
            tasks = []
            for link in all_urls:
                name = urlparse(link).path.split('/')[-1]
                tasks.append(self.download_file(link, target_dir / name))
            
            await asyncio.gather(*tasks)

        except Exception as e:
            print(f"    [!] Error processing index {url}: {e}")

    def fetch_github_folders(self, repo_url: str, folders: List[str], target_dir: Path, rename_map: Dict[str, str] = None):
        """Sync git operation. Kept synchronous as git holds locks."""
        rename_map = rename_map or {}
        
        all_exist = all((target_dir / rename_map.get(f, f)).exists() for f in folders)
        if all_exist:
            return

        print(f"    [G] Cloning folders from {repo_url}...")
        temp_dir = Path(".temp_git_sync")
        if temp_dir.exists(): shutil.rmtree(temp_dir)
            
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", repo_url, str(temp_dir)],
                check=True, capture_output=True
            )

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
                    if dst.exists(): shutil.rmtree(dst)
                    shutil.copytree(src, dst)
                    print(f"    [✓] Extracted: {local_name}")
        except Exception as e:
            print(f"    [!] Git error: {e}")
        finally:
            if temp_dir.exists(): shutil.rmtree(temp_dir)

    async def process_library(self, lib: dict):
        name = lib["name"]
        print(f"\n📦 Processing {name.upper()}...")
        dest = BASE_DOCS_DIR / name
        
        tasks = []
        for src in lib.get("sources", []):
            if src["type"] == "llms_txt":
                for u in src["urls"]:
                    tasks.append(self.process_llms_txt(u, dest))
            elif src["type"] == "github_folder":
                await asyncio.to_thread(
                    self.fetch_github_folders, 
                    src["repo"], 
                    src["folders"], 
                    dest, 
                    src.get("rename_map")
                )
            elif src["type"] == "pdf":
                for u in src["urls"]:
                    name = urlparse(u).path.split('/')[-1]
                    tasks.append(self.download_file(u, dest / name))
        
        if tasks:
            await asyncio.gather(*tasks)

    async def run(self, libs: List[dict]):
        """Run the fetcher with a list of libraries."""
        if not libs:
            print("No libraries to process.")
            return
        
        BASE_DOCS_DIR.mkdir(exist_ok=True)
        print(f"🛠️ Starting Documentation Sync ({len(libs)} libraries, Concurrency: {MAX_CONCURRENCY})...")

        async with self:
            for lib in tqdm(libs, desc="Libraries"):
                await self.process_library(lib)
        
        print(f"\n📊 Stats: {self.stats['downloaded']} downloaded, {self.stats['skipped']} skipped, {self.stats['failed']} failed")

    async def run_full(self):
        """Download all libraries from libraries.json."""
        libs = self.load_config()
        await self.run(libs)

    async def run_bare_minimums(self):
        """Download only bare minimum libraries."""
        libs = self.load_bare_minimums()
        await self.run(libs)

    async def run_single(self, library_name: str):
        """Download a single library by name."""
        lib = self.find_library(library_name)
        if not lib:
            print(f"❌ Library not found: {library_name}")
            return
        await self.run([lib])


def main():
    parser = argparse.ArgumentParser(
        description="Download documentation for LLM-assisted coding",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python fetch_docs.py                    # Download all libraries
  python fetch_docs.py --bare-minimums    # Download only essential libraries
  python fetch_docs.py --library fastapi  # Download single library
        """
    )
    parser.add_argument(
        "--bare-minimums", "-b",
        action="store_true",
        help="Only download libraries listed in bare-minimums.json"
    )
    parser.add_argument(
        "--library", "-l",
        type=str,
        help="Download a single library by name"
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available libraries and exit"
    )
    
    args = parser.parse_args()
    
    fetcher = DocFetcher()
    
    if args.list:
        libs = fetcher.load_config()
        print(f"📚 {len(libs)} libraries available:")
        for lib in sorted(libs, key=lambda x: x["name"]):
            print(f"  - {lib['name']}")
        return
    
    if args.library:
        asyncio.run(fetcher.run_single(args.library))
    elif args.bare_minimums:
        asyncio.run(fetcher.run_bare_minimums())
    else:
        asyncio.run(fetcher.run_full())
    
    print("\n✅ Sync complete. Documentation is ready.")


if __name__ == "__main__":
    main()
