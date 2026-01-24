import os
from pathlib import Path
import tempfile

import pytest

from fetch_docs import DocFetcher


def test_download_only_text(tmp_path, monkeypatch):
    df = DocFetcher()

    class DummyResp:
        def __init__(self, content, headers):
            self.content = content
            self.text = content.decode('utf-8') if isinstance(content, bytes) else content
            self.headers = headers
            self.status_code = 200
        def raise_for_status(self):
            return

    # Non-text (html)
    resp_html = DummyResp("<html></html>", {"content-type": "text/html"})
    monkeypatch.setattr(df.client, 'get', lambda url: resp_html)
    df.download_file('http://example.com/index.html', tmp_path / 'index.html')
    assert not (tmp_path / 'index.html').exists()

    # Binary-like response
    resp_bin = DummyResp(b"\x00\x01\x02", {"content-type": "application/octet-stream"})
    monkeypatch.setattr(df.client, 'get', lambda url: resp_bin)
    df.download_file('http://example.com/file.bin', tmp_path / 'file.bin')
    assert not (tmp_path / 'file.bin').exists()

    # Valid text file
    resp_txt = DummyResp("some text file\nline2", {"content-type": "text/plain"})
    monkeypatch.setattr(df.client, 'get', lambda url: resp_txt)
    df.download_file('http://example.com/readme.txt', tmp_path / 'readme.txt')
    assert (tmp_path / 'readme.txt').exists()
    # Check permissions are non-executable
    assert oct((tmp_path / 'readme.txt').stat().st_mode & 0o777) in ['0o644', '0o666']
