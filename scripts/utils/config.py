"""
Shared configuration loader.

Loads settings from config.local.json in the project root directory,
with fallback to environment variables.

Usage:
    from scripts.utils.config import get

    api_key = get("llm.api_key")
    model = get("llm.model", "gpt-4o-mini")
    ss_key = get("semantic_scholar.api_key")

Config file structure (config.local.json):
{
    "llm": {
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-..."
    },
    "semantic_scholar": {
        "api_key": "..."
    }
}

Lookup order: config.local.json → env var (e.g. LLM_API_KEY) → default_value
"""

import json
import os
from pathlib import Path

_CONFIG = None
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_CONFIG_PATH = _PROJECT_ROOT / "config.local.json"


def _load():
    global _CONFIG
    if _CONFIG is not None:
        return _CONFIG
    if _CONFIG_PATH.exists():
        try:
            _CONFIG = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            _CONFIG = {}
    else:
        _CONFIG = {}
    return _CONFIG


def get(key, default=None):
    """Get a config value by dotted key.

    Checks config.local.json first, then the corresponding environment
    variable (e.g. key 'llm.api_key' → env 'LLM_API_KEY'), then default.
    """
    parts = key.split(".")
    val = _load()
    try:
        for p in parts:
            val = val[p]
        if val is not None:
            return val
    except (KeyError, TypeError):
        pass
    env_key = key.upper().replace(".", "_")
    return os.environ.get(env_key, default)
