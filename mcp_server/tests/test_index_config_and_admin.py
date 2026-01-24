import json
import tempfile
from pathlib import Path

import pytest

from mcp_server.index_config import get_config, update_config, save_config, CONFIG_PATH, DEFAULT_CONFIG


def test_index_config_roundtrip(tmp_path):
    # Move config file to a temp location
    orig = CONFIG_PATH
    tmp = tmp_path / "index_config.json"
    if CONFIG_PATH.exists():
        backup = tmp_path / "backup.json"
        backup.write_bytes(CONFIG_PATH.read_bytes())
    try:
        # Ensure loading creates default when none exists
        if CONFIG_PATH.exists():
            CONFIG_PATH.unlink()
        cfg = get_config()
        assert cfg["ann_index_type"] == DEFAULT_CONFIG["ann_index_type"]

        # Update config and verify
        new = update_config({"ann_nlist": 256})
        assert new["ann_nlist"] == 256

        # Reload from disk
        loaded = get_config()
        assert loaded["ann_nlist"] == 256
    finally:
        # restore backup if present
        if 'backup' in locals() and backup.exists():
            CONFIG_PATH.write_bytes(backup.read_bytes())
        else:
            if CONFIG_PATH.exists():
                CONFIG_PATH.unlink()
            save_config(DEFAULT_CONFIG)
