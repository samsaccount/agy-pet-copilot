"""Application paths, defaults, and local JSON preference persistence."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

APP_NAME = "tool-agy-pet-copilot"
APP_VERSION = "0.4.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("AGY_PET_PORT", "19831"))
VALID_AI_BACKENDS = ("gemini", "codex", "local")
_env_backend = os.environ.get("AGY_PET_AI_BACKEND", "gemini").strip().lower()
DEFAULT_AI_BACKEND = _env_backend if _env_backend in VALID_AI_BACKENDS else "gemini"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ASSETS_DIR = PROJECT_ROOT / "assets" / "hakimi"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_PREFS_PATH = DEFAULT_DATA_DIR / "prefs.json"
DEFAULT_AUTOSTART_STATE_PATH = DEFAULT_DATA_DIR / "autostart_state.json"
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
    auto_start: bool = True
    ai_backend: str = DEFAULT_AI_BACKEND

    @classmethod
    def load(cls, path: Path = DEFAULT_PREFS_PATH) -> "PetPrefs":
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cls()
            raw_backend = str(data.get("ai_backend") or DEFAULT_AI_BACKEND).strip().lower()
            ai_backend = raw_backend if raw_backend in VALID_AI_BACKENDS else DEFAULT_AI_BACKEND
            return cls(
                size_px=max(160, min(380, int(data.get("size_px", 240)))),
                muted=bool(data.get("muted", False)),
                stroll_enabled=bool(data.get("stroll_enabled", False)),
                pos_x=int(data["pos_x"]) if isinstance(data.get("pos_x"), (int, float)) else None,
                pos_y=int(data["pos_y"]) if isinstance(data.get("pos_y"), (int, float)) else None,
                auto_pop_bubble=bool(data.get("auto_pop_bubble", True)),
                auto_start=bool(data.get("auto_start", True)),
                ai_backend=ai_backend,
            )
        except Exception:
            return cls()

    def save(self, path: Path = DEFAULT_PREFS_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")


def _update_autostart_state(updates: dict, path: Path = DEFAULT_AUTOSTART_STATE_PATH) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        data.update(updates)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def record_manual_exit(ls_addr: str = "", path: Path = DEFAULT_AUTOSTART_STATE_PATH) -> None:
    """Record a user-initiated exit so same-session hooks do not immediately respawn the pet."""
    _update_autostart_state(
        {
            "manualExit": True,
            "manualExitAt": int(time.time() * 1000),
            "manualExitLsAddr": str(ls_addr or "").strip(),
        },
        path=path,
    )


def clear_manual_exit(ls_addr: str = "", path: Path = DEFAULT_AUTOSTART_STATE_PATH) -> None:
    """Clear manual-exit suppression once the pet starts cleanly."""
    updates: dict = {"manualExit": False}
    if ls_addr:
        updates["lastLsAddr"] = str(ls_addr).strip()
    _update_autostart_state(updates, path=path)
