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
    print(f"Parsed {len(entries)} entries from first source")
    return entries

def parse_second_source():
    url = "https://llmstxt.site/"
    html = fetch_html(url)
    soup = BeautifulSoup(html, 'html.parser')
    entries = []
    table = soup.find('table')
    if table:
        rows = table.find_all('tr')
        for row in rows[1:]:  # Skip header
            cells = row.find_all('td')
            if len(cells) >= 3:
                name = cells[0].get_text(strip=True)
                domain = cells[1].get_text(strip=True)
                llms_url = cells[2].get_text(strip=True)
                urls = [llms_url]
                if len(cells) > 3:
                    llms_full = cells[3].get_text(strip=True)
                    if llms_full:
                        urls.append(llms_full)
                entries.append({'name': slugify(name), 'domain': domain, 'urls': urls})
    print(f"Parsed {len(entries)} entries from second source")
    return entries

def parse_third_source():
    url = "https://directory.llmstxt.cloud/"
    html = fetch_html(url)
    soup = BeautifulSoup(html, 'html.parser')
    entries = []
    # The attached page source is a static HTML with anchor tags for each site
    # We'll extract all anchor tags with hrefs containing '/llms.txt' or '/llms-full.txt'
    anchors = soup.find_all('a', href=True)
    seen = set()
    for a in anchors:
        href = a['href']
        if '/llms.txt' in href or '/llms-full.txt' in href:
            domain = urlparse(href).netloc
            if not domain or domain in seen:
                continue
            seen.add(domain)
            name = slugify(domain.split('.')[-2]) if '.' in domain else domain
            urls = [href]
            # Try to find a corresponding full.txt if available
            if '/llms.txt' in href:
                full_url = href.replace('/llms.txt', '/llms-full.txt')
                for b in anchors:
                    if b['href'] == full_url:
                        urls.append(full_url)
                        break
            entries.append({'name': name, 'domain': domain, 'urls': urls})
    print(f"Parsed {len(entries)} entries from third source")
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
        if domain and not domain.endswith('.ru'):
            existing[domain] = lib
    return existing

def merge():
    existing = load_existing()
    first = parse_first_source()
    second = parse_second_source()
    third = parse_third_source()
    all_entries = first + second + third

    # Count URLs per source before deduplication
    first_urls = sum(len(e['urls']) for e in first)
    second_urls = sum(len(e['urls']) for e in second)
    third_urls = sum(len(e['urls']) for e in third)

    # Deduplicate by domain
    merged = {}
    all_llms_urls = set()
    for entry in all_entries:
        if entry['domain'].endswith('.ru'):
            continue
        domain = entry['domain']
        for url in entry['urls']:
            all_llms_urls.add(url)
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

    print(f"Total llms.txt URLs before deduplication: first={first_urls}, second={second_urls}, third={third_urls}, total={first_urls+second_urls+third_urls}")
    print(f"Total unique llms.txt URLs parsed: {len(all_llms_urls)}")

if __name__ == "__main__":
    merge()
    print("Merged successfully.")