import json
from urllib.parse import urlparse

with open('libraries.json', 'r') as f:
    data = json.load(f)

filtered_libraries = []
for lib in data['libraries']:
    skip = False
    for src in lib.get('sources', []):
        if src['type'] == 'llms_txt':
            for url in src['urls']:
                domain = urlparse(url).netloc
                if domain.endswith('.ru'):
                    skip = True
                    break
        if skip:
            break
    if not skip:
        filtered_libraries.append(lib)

data['libraries'] = filtered_libraries

with open('libraries.json', 'w') as f:
    json.dump(data, f, indent=2)

print(f"Filtered to {len(filtered_libraries)} libraries.")