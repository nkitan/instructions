import json
from pathlib import Path
from threading import RLock
from typing import Dict, Any

CONFIG_PATH = Path(__file__).parent / "index_config.json"
DEFAULT_CONFIG: Dict[str, Any] = {
    "ann_index_type": "ivf_pq",
    "ann_nlist": 128,
    "file_ann_nlist": 64,
    "ann_nprobe": 8
}

# RLock (not Lock): load_config() calls save_config() while holding the
# lock (missing/corrupt file recovery), which deadlocked with a plain Lock.
_lock = RLock()


def load_config() -> Dict[str, Any]:
    with _lock:
        if not CONFIG_PATH.exists():
            save_config(DEFAULT_CONFIG)
            return DEFAULT_CONFIG.copy()
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            # If parsing fails, overwrite with defaults
            save_config(DEFAULT_CONFIG)
            return DEFAULT_CONFIG.copy()


def save_config(cfg: Dict[str, Any]) -> None:
    with _lock:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def get_config() -> Dict[str, Any]:
    return load_config()


def update_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    # Hold the (reentrant) lock across load+save so concurrent updates
    # cannot interleave and lose patches.
    with _lock:
        cfg = load_config()
        cfg.update(patch)
        save_config(cfg)
        return cfg
