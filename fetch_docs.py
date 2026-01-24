#!/usr/bin/env uv run
# /// script
# dependencies = [
#   "httpx",
#   "beautifulsoup4",
# ]
# ///

import os
import re
import json
import shutil
import subprocess
from pathlib import Path
from typing import List, Set, Dict
from urllib.parse import urlparse

import httpx

# --- Configuration ---
BASE_DOCS_DIR = Path("llm-docs")
CONFIG_FILE = Path("libraries.json")

class DocFetcher:
    def __init__(self):
        self.headers = {"User-Agent": "Mozilla/5.0 (PodlabDocFetcher/1.0)"}
        # 60s timeout for large llms-full.txt files
        self.client = httpx.Client(
            follow_redirects=True, 
            timeout=60.0, 
            headers=self.headers,
            limits=httpx.Limits(max_connections=5)
        )
        self.visited_urls: Set[str] = set()

    def load_config(self) -> List[dict]:
        if not CONFIG_FILE.exists():
            print(f"❌ Configuration Error: {CONFIG_FILE} not found.")
            return []
        try:
            with open(CONFIG_FILE, 'r') as f:
                return json.load(f).get("libraries", [])
        except json.JSONDecodeError:
            print(f"❌ Syntax Error: {CONFIG_FILE} is not valid JSON.")
            return []

    def download_file(self, url: str, dest_path: Path):
        """Failsafe download: creates parent folders immediately before writing."""
        if url in self.visited_urls: return
        
        try:
            response = self.client.get(url)
            if response.status_code == 404:
                print(f"    [!] 404 - Skipping: {url}")
                return
            response.raise_for_status()
            
            # ATOMIC DIRECTORY CREATION: 
            # Ensures llm-docs/library-name/ exists before file write
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            
            dest_path.write_text(response.text, encoding="utf-8")
            self.visited_urls.add(url)
            print(f"    [↓] Saved: {dest_path.name}")
        except httpx.ReadTimeout:
            print(f"    [!] Timeout on {url} (Server is likely busy).")
        except Exception as e:
            print(f"    [!] Download failed for {url}: {e}")

    def process_llms_txt(self, url: str, target_dir: Path):
        """Processes index files and recursively fetches linked content."""
        if url in self.visited_urls: return
        print(f"    [→] Indexing: {url}")
        
        try:
            # Pre-emptive directory check
            target_dir.mkdir(parents=True, exist_ok=True)
            
            response = self.client.get(url)
            response.raise_for_status()
            content = response.text
            self.visited_urls.add(url)

            # Save the index itself
            idx_name = urlparse(url).path.split('/')[-1] or "llms-index.txt"
            (target_dir / idx_name).write_text(content, encoding="utf-8")

            # Extract linked documentation
            links = re.findall(r'\[.*?\]\((https?://.*?\.txt|https?://.*?\.md)\)', content)
            raw_urls = re.findall(r'(https?://[^\s]+\.(?:txt|md))', content)
            
            for link in set(links + raw_urls):
                name = urlparse(link).path.split('/')[-1]
                self.download_file(link, target_dir / name)
        except Exception as e:
            print(f"    [!] Error processing index {url}: {e}")

    def fetch_github_folders(self, repo_url: str, folders: List[str], target_dir: Path, rename_map: Dict[str, str] = None):
        """Clones specific repo folders using Git sparse-checkout."""
        print(f"    [G] Cloning folders from {repo_url}...")
        temp_dir = Path(".temp_git_sync")
        if temp_dir.exists(): shutil.rmtree(temp_dir)
        rename_map = rename_map or {}
            
        try:
            # Create a clean target first
            target_dir.mkdir(parents=True, exist_ok=True)
            
            subprocess.run(
                ["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", repo_url, str(temp_dir)],
                check=True, capture_output=True
            )

            original_dir = os.getcwd()
            os.chdir(temp_dir)
            subprocess.run(["git", "sparse-checkout", "set"] + folders, check=True)
            os.chdir(original_dir)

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

    def run(self):
        libs = self.load_config()
        if not libs: return
        
        # Ensure base directory exists before anything else
        BASE_DOCS_DIR.mkdir(exist_ok=True)
        print(f"🛠️ Starting Documentation Sync...")

        for lib in libs:
            name = lib["name"]
            print(f"\n📦 {name.upper()}")
            dest = BASE_DOCS_DIR / name
            
            for src in lib.get("sources", []):
                if src["type"] == "llms_txt":
                    for u in src["urls"]: self.process_llms_txt(u, dest)
                elif src["type"] == "github_folder":
                    self.fetch_github_folders(src["repo"], src["folders"], dest, src.get("rename_map"))

if __name__ == "__main__":
    DocFetcher().run()
    print("\n✅ Sync complete. Documentation is ready.")
