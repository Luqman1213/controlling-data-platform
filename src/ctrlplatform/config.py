"""Configuration loading."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = REPO_ROOT / "config" / "settings.toml"


@dataclass(frozen=True)
class Settings:
    raw: dict
    root: Path

    def path(self, key: str) -> Path:
        p = Path(self.raw["paths"][key])
        return p if p.is_absolute() else self.root / p

    def __getitem__(self, section: str) -> dict:
        return self.raw[section]


def load_settings(config_file: Path | None = None, root: Path | None = None,
                  overrides: dict | None = None) -> Settings:
    """Load settings.toml; `overrides` patches individual sections (used by tests)."""
    with open(config_file or DEFAULT_CONFIG, "rb") as fh:
        raw = tomllib.load(fh)
    for section, values in (overrides or {}).items():
        raw.setdefault(section, {}).update(values)
    return Settings(raw=raw, root=root or REPO_ROOT)
