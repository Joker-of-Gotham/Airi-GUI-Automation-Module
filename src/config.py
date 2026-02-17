"""Settings loaded from config.yaml + environment variables."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    import yaml
except Exception:
    yaml = None

# ── Dynamic defaults (no hardcoded user paths) ──

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

def _default_desktop() -> str:
    """Detect desktop path from environment."""
    # Try USERPROFILE on Windows
    user_profile = os.environ.get("USERPROFILE", "")
    if user_profile:
        desk = Path(user_profile) / "Desktop"
        if desk.is_dir():
            return str(desk).replace("\\", "/")
    # Fallback: HOME on Linux/Mac
    home = Path.home()
    desk = home / "Desktop"
    if desk.is_dir():
        return str(desk).replace("\\", "/")
    return str(home).replace("\\", "/")

def _default_username() -> str:
    """Get current OS username."""
    return os.environ.get("USERNAME", os.environ.get("USER", "User"))


def _load_yaml() -> dict[str, Any]:
    if yaml is None:
        return {}
    for candidate in [
        Path(os.getenv("CONFIG_FILE", "")),
        Path.cwd() / "config.yaml",
        _PROJECT_ROOT / "config.yaml",
    ]:
        try:
            if candidate.is_file():
                return yaml.safe_load(candidate.read_text("utf-8")) or {}
        except Exception:
            continue
    return {}


_YAML = _load_yaml()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", env_file=".env", extra="ignore")

    # Ollama (planner LLM)
    ollama_base_url: str = Field(default=_YAML.get("ollama", {}).get("base_url", "http://localhost:11434"))
    ollama_model: str = Field(default=_YAML.get("ollama", {}).get("model", "qwen3:8b"))
    ollama_timeout: float = Field(default=_YAML.get("ollama", {}).get("timeout", 180))
    ollama_keep_alive: str = Field(default=_YAML.get("ollama", {}).get("keep_alive", "5m"))

    # Environment (auto-detected if not in config.yaml)
    desktop_path: str = Field(default=_YAML.get("desktop_path", "") or _default_desktop())
    username: str = Field(default=_YAML.get("username", "") or _default_username())


@lru_cache
def get_settings() -> Settings:
    return Settings()
