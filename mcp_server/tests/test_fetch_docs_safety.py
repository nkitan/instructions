import asyncio
import os
from pathlib import Path
import tempfile

import pytest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from fetch_docs import DocFetcher


def test_download_filtering_policy(tmp_path):
    df = DocFetcher()

    class DummyResp:
        def __init__(self, content, headers):
            self.content = content
            self.text = content.decode('utf-8') if isinstance(content, bytes) else content
            self.headers = headers
            self.status_code = 200
        def raise_for_status(self):
            return

    class DummyClient:
        def __init__(self, resp):
            self._resp = resp
        async def get(self, url):
            return self._resp

    async def run():
        # HTML is accepted (.html extension / text/* content type)
        df.client = DummyClient(DummyResp("<html></html>", {"content-type": "text/html"}))
        await df.download_file('http://example.com/index.html', tmp_path / 'index.html')
        assert (tmp_path / 'index.html').exists()

        # Binary-like response with an unlisted extension is skipped
        df.client = DummyClient(DummyResp(b"\x00\x01\x02", {"content-type": "application/octet-stream"}))
        await df.download_file('http://example.com/file.bin', tmp_path / 'file.bin')
        assert not (tmp_path / 'file.bin').exists()

        # Valid text file
        df.client = DummyClient(DummyResp("some text file\nline2", {"content-type": "text/plain"}))
        await df.download_file('http://example.com/readme.txt', tmp_path / 'readme.txt')
        assert (tmp_path / 'readme.txt').exists()
        # Check permissions are non-executable
        assert oct((tmp_path / 'readme.txt').stat().st_mode & 0o777) in ['0o644', '0o666']

    asyncio.run(run())
