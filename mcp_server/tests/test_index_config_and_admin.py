import json

import pytest

import mcp_server.index_config as index_config
from mcp_server.index_config import (
    DEFAULT_CONFIG,
    get_config,
    update_config,
)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """Point CONFIG_PATH at a tmp file instead of touching the real one."""
    path = tmp_path / "index_config.json"
    monkeypatch.setattr(index_config, "CONFIG_PATH", path)
    return path


def test_index_config_roundtrip(isolated_config):
    # Loading creates the default config when none exists. (This used to
    # deadlock: load_config held a plain Lock and called save_config.)
    cfg = get_config()
    assert cfg["ann_index_type"] == DEFAULT_CONFIG["ann_index_type"]
    assert isolated_config.exists()

    # Update config and verify, then reload from disk.
    new = update_config({"ann_nlist": 256})
    assert new["ann_nlist"] == 256
    assert get_config()["ann_nlist"] == 256
    assert json.loads(isolated_config.read_text(encoding="utf-8"))["ann_nlist"] == 256


def test_index_config_corrupt_file_recovers_to_defaults(isolated_config):
    isolated_config.write_text("{not json", encoding="utf-8")
    cfg = get_config()
    assert cfg == DEFAULT_CONFIG
    # File is rewritten with valid defaults.
    assert json.loads(isolated_config.read_text(encoding="utf-8")) == DEFAULT_CONFIG
