"""Application paths, defaults, and local JSON preference persistence."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

APP_NAME = "tool-agy-pet-copilot"
APP_VERSION = "0.1.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("AGY_PET_PORT", "19831"))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ASSETS_DIR = PROJECT_ROOT / "assets" / "hakimi"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_PREFS_PATH = DEFAULT_DATA_DIR / "prefs.json"
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"


@dataclass
class PetPrefs:
    """Persisted user preferences for the floating pet."""

    size_px: int = 240
    muted: bool = False
    stroll_enabled: bool = False
    pos_x: int | None = None
    pos_y: int | None = None
    auto_pop_bubble: bool = True

    @classmethod
    def load(cls, path: Path = DEFAULT_PREFS_PATH) -> "PetPrefs":
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cls()
            return cls(
                size_px=max(160, min(380, int(data.get("size_px", 240)))),
                muted=bool(data.get("muted", False)),
                stroll_enabled=bool(data.get("stroll_enabled", False)),
                pos_x=int(data["pos_x"]) if isinstance(data.get("pos_x"), (int, float)) else None,
                pos_y=int(data["pos_y"]) if isinstance(data.get("pos_y"), (int, float)) else None,
                auto_pop_bubble=bool(data.get("auto_pop_bubble", True)),
            )
        except Exception:
            return cls()

    def save(self, path: Path = DEFAULT_PREFS_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
