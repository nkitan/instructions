import time
import tempfile
from pathlib import Path

import pytest

from mcp_server.rag import rebuild_library, analyze_query, tune_indices
from mcp_server.rag import get_or_create_table, search_library
from mcp_server.index_config import update_config


def make_sample_library(tmpdir):
    libdir = Path(tmpdir) / "llm-docs" / "testlib"
    libdir.mkdir(parents=True)
    (libdir / "a.txt").write_text("# Title A\n\nThis file discusses routing and client-side rendering in detail.")
    (libdir / "b.txt").write_text("# Title B\n\nThis file covers data fetching and caching strategies.")
    return str(libdir)


def test_rebuild_and_search(tmp_path, monkeypatch):
    # Use small deterministic fake embedding model by monkeypatching encode
    class FakeModel:
        def __init__(self):
            self.dim = 4
        def encode(self, texts, show_progress_bar=False):
            # simple hash-based vector for determinism
            import numpy as np
            vecs = []
            for t in texts:
                s = sum(ord(c) for c in t) % 100
                arr = [float((s + i) % 10) for i in range(self.dim)]
                vecs.append(arr)
            return vecs
        def get_sentence_embedding_dimension(self):
            return self.dim

    from mcp_server import rag
    monkeypatch.setattr(rag, 'get_embedding_model', lambda: FakeModel())

    # Prepare files
    repo_root = tmp_path
    llm = make_sample_library(repo_root)

    # Point BASE_DOCS_DIR to our tmp location for this test
    monkeypatch.setattr(rag, 'BASE_DOCS_DIR', Path(repo_root) / 'llm-docs')

    # Rebuild and search
    res = rebuild_library('testlib', rebuild_chunks=True, rebuild_file_index=True, recreate_indices=True)
    assert res.get('created', False)

    # simple search
    out = search_library('testlib', 'routing', limit=3)
    assert isinstance(out, list)
    assert len(out) > 0


def test_tuning_helper_runs(tmp_path, monkeypatch):
    # Reuse previous fake model
    class FakeModel:
        def __init__(self):
            self.dim = 4
        def encode(self, texts, show_progress_bar=False):
            import numpy as np
            vecs = []
            for t in texts:
                s = sum(ord(c) for c in t) % 100
                arr = [float((s + i) % 10) for i in range(self.dim)]
                vecs.append(arr)
            return vecs
        def get_sentence_embedding_dimension(self):
            return self.dim

    from mcp_server import rag
    monkeypatch.setattr(rag, 'get_embedding_model', lambda: FakeModel())
    monkeypatch.setattr(rag, 'BASE_DOCS_DIR', Path(tmp_path) / 'llm-docs')

    # create sample library
    libdir = Path(tmp_path) / 'llm-docs' / 'tune_lib'
    libdir.mkdir(parents=True)
    (libdir / 'a.txt').write_text('routing and navigation docs')
    (libdir / 'b.txt').write_text('data fetching docs')

    # Rebuild baseline indices
    rebuild_library('tune_lib', rebuild_chunks=True, rebuild_file_index=True, recreate_indices=True)

    # Run tune with simple grid
    params = [
        {'ann_index_type': 'ivf_pq', 'ann_nlist': 32},
        {'ann_index_type': 'ivf_pq', 'ann_nlist': 64},
    ]

    # This should run and return a dict of results; we only assert it completes
    res = tune_indices('tune_lib', ['routing', 'fetching'], params, persist=False)
    assert isinstance(res, dict)
    assert 'candidates' in res


def test_benchmark_script(tmp_path, monkeypatch):
    # Very small smoke benchmark ensuring no errors
    class FakeModel:
        def __init__(self):
            self.dim = 4
        def encode(self, texts, show_progress_bar=False):
            vecs = [[1.0,2.0,3.0,4.0] for _ in texts]
            return vecs
        def get_sentence_embedding_dimension(self):
            return self.dim

    from mcp_server import rag
    monkeypatch.setattr(rag, 'get_embedding_model', lambda: FakeModel())
    monkeypatch.setattr(rag, 'BASE_DOCS_DIR', Path(tmp_path) / 'llm-docs')

    libdir = Path(tmp_path) / 'llm-docs' / 'bench_lib'
    libdir.mkdir(parents=True)
    (libdir / 'a.txt').write_text('alpha beta gamma')
    rebuild_library('bench_lib', rebuild_chunks=True, rebuild_file_index=True, recreate_indices=True)

    # benchmark timing
    import time
    t0 = time.perf_counter()
    _ = search_library('bench_lib', 'alpha', limit=5)
    t1 = time.perf_counter()
    assert (t1 - t0) < 5.0
