#!/usr/bin/env uv run
# /// script
# dependencies = [
#   "httpx",
#   "beautifulsoup4",
# ]
# ///

import json
import re
from urllib.parse import urlparse
from collections import defaultdict
import httpx
from bs4 import BeautifulSoup

def slugify(text):
    return re.sub(r'[^a-z0-9-]', '-', text.lower()).strip('-')

def fetch_json(url):
    response = httpx.get(url)
    response.raise_for_status()
    return response.json()

def fetch_html(url):
    response = httpx.get(url)
    response.raise_for_status()
    return response.text

def parse_first_source():
    url = "https://raw.githubusercontent.com/thedaviddias/llms-txt-hub/refs/heads/main/data/websites.json"
    data = fetch_json(url)
    entries = []
    for item in data:
        name = slugify(item['name'])
        urls = []
        if 'llmsTxtUrl' in item and item['llmsTxtUrl']:
            urls.append(item['llmsTxtUrl'])
        if 'llmsFullTxtUrl' in item and item['llmsFullTxtUrl']:
            urls.append(item['llmsFullTxtUrl'])
        if urls:
            entries.append({'name': name, 'domain': item['domain'], 'urls': urls})
    return entries

def parse_second_source():
    url = "https://llmstxt.site/"
    html = fetch_html(url)
    soup = BeautifulSoup(html, 'html.parser')
    entries = []
    # The table is in <table> or something, but from the text, it's | separated
    # Actually, the fetch returned text with | separated lines
    lines = html.split('\n')
    for line in lines:
        if '|' in line and 'llms.txt' in line:
            parts = [p.strip() for p in line.split('|') if p.strip()]
            if len(parts) >= 3:
                name = parts[0]
                domain = parts[1]
                llms_url = parts[2]
                llms_full_url = parts[4] if len(parts) > 4 and parts[4] != ' ' else None
                urls = [llms_url]
                if llms_full_url:
                    urls.append(llms_full_url)
                entries.append({'name': slugify(name), 'domain': domain, 'urls': urls})
    return entries

def parse_third_source():
    url = "https://directory.llmstxt.cloud/"
    html = fetch_html(url)
    entries = []
    # Parse the markdown list
    matches = re.findall(r'\[([^\]]+)\]\(([^)]+)\)[^/]*\[/llms\.txt\]\(([^)]+)\)([^/]*)(?:\[\/llms-full\.txt\]\(([^)]+)\))?', html)
    for match in matches:
        name, website, llms_url, middle, llms_full_url = match
        urls = [llms_url]
        if llms_full_url:
            urls.append(llms_full_url)
        domain = urlparse(website).netloc
        entries.append({'name': slugify(name), 'domain': domain, 'urls': urls})
    return entries

def load_existing():
    with open('libraries.json', 'r') as f:
        data = json.load(f)
    existing = {}
    for lib in data['libraries']:
        domain = None
        for src in lib.get('sources', []):
            if src['type'] == 'llms_txt':
                for u in src['urls']:
                    domain = urlparse(u).netloc
                    break
            if domain:
                break
        if domain:
            existing[domain] = lib
    return existing

def merge():
    existing = load_existing()
    all_entries = parse_first_source() + parse_second_source() + parse_third_source()
    
    # Deduplicate by domain
    merged = {}
    for entry in all_entries:
        domain = entry['domain']
        if domain in merged:
            # Merge urls
            existing_urls = set(merged[domain]['urls'])
            new_urls = set(entry['urls'])
            merged[domain]['urls'] = list(existing_urls | new_urls)
        else:
            merged[domain] = entry
    
    # Now, create the libraries list
    libraries = list(existing.values())  # Keep existing
    for domain, entry in merged.items():
        if domain not in existing:
            lib = {
                'name': entry['name'],
                'sources': [{'type': 'llms_txt', 'urls': entry['urls']}]
            }
            libraries.append(lib)
    
    # Write back
    data = {'libraries': libraries}
    with open('libraries.json', 'w') as f:
        json.dump(data, f, indent=2)

if __name__ == "__main__":
    merge()
    print("Merged successfully.")