"""CLI entrypoint for tool-agy-pet-copilot."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
VENV_SITE = PROJECT_ROOT / ".venv" / "Lib" / "site-packages"
if VENV_SITE.exists() and str(VENV_SITE) not in sys.path:
    sys.path.insert(0, str(VENV_SITE))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.config import (
    DEFAULT_ASSETS_DIR,
    DEFAULT_BRAIN_DIR,
    DEFAULT_DATA_DIR,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_PREFS_PATH,
    PetPrefs,
    clear_manual_exit,
)
from app.local_server import PetStateHub, create_http_server
from app.pet_window import PetWindow
from app.session_store import DEFAULT_CACHE_PATH
from app.sprite_engine import SpriteEngine
from app.transcript_watcher import TranscriptWatcher


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _try_wake_existing_instance(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{DEFAULT_HOST}:{port}/health", timeout=0.6) as resp:
            if resp.status != 200:
                return False
        req = urllib.request.Request(
            f"http://{DEFAULT_HOST}:{port}/api/show",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=0.8).close()
        return True
    except Exception:
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tool-agy-pet-copilot",
        description="Gemini-chan floating desktop pet & Antigravity next-prompt copilot.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Local hook/HTTP server port (default: 19831)")
    parser.add_argument("--size", type=int, default=0, help="Override pet height in pixels (160..380)")
    parser.add_argument("--assets-dir", type=Path, default=DEFAULT_ASSETS_DIR, help="Sprite/sound asset directory")
    parser.add_argument("--no-tray", action="store_true", help="Disable system tray icon")
    parser.add_argument("--demo-bubble", action="store_true", help="Show suggestion bubble immediately on launch")
    parser.add_argument("--muted", action="store_true", help="Start muted without WAV sound effects")
    parser.add_argument("--console", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Initialize Qt windows, HTTP server, and watcher briefly, then exit cleanly",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)

    try:
        return _run_app(args)
    except Exception:
        import traceback
        from app.config import DEFAULT_DATA_DIR

        DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_path = DEFAULT_DATA_DIR / "startup.log"
        log_path.write_text(traceback.format_exc(), encoding="utf-8")
        raise


def _run_app(args: argparse.Namespace) -> int:
    if not args.smoke_test and _try_wake_existing_instance(args.port):
        print(f"Existing pet instance on {DEFAULT_HOST}:{args.port} activated.")
        return 0

    prefs = PetPrefs.load(DEFAULT_PREFS_PATH)
    if args.size:
        prefs.size_px = max(160, min(380, args.size))
    if args.muted:
        prefs.muted = True

    if not args.smoke_test:
        clear_manual_exit(os.environ.get("AGY_PET_LS_ADDR", ""))

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)

    cache_path = None if args.smoke_test else (
        DEFAULT_CACHE_PATH if args.port == DEFAULT_PORT else DEFAULT_DATA_DIR / f"session_cache_{args.port}.json"
    )
    hub = PetStateHub(cache_path=cache_path, ai_backend=prefs.ai_backend)
    sprites = SpriteEngine(args.assets_dir, muted=prefs.muted)
    pet = PetWindow(
        hub=hub,
        sprite_engine=sprites,
        prefs=prefs,
        enable_tray=not args.no_tray and not args.smoke_test,
        demo_bubble=args.demo_bubble,
    )

    server = create_http_server(hub, host=DEFAULT_HOST, port=0 if args.smoke_test else args.port)
    srv_thread = threading.Thread(target=server.serve_forever, name="PetHttpServer", daemon=True)
    srv_thread.start()

    watcher = TranscriptWatcher(brain_dir=DEFAULT_BRAIN_DIR, on_state_change=hub.update_from_watcher)
    hub.attach_watcher(watcher)
    watcher.start()

    def cleanup() -> None:
        watcher.stop()
        server.shutdown()
        server.server_close()
        sprites.shutdown()
        pet.shutdown()

    app.aboutToQuit.connect(cleanup)

    pet.show()
    if args.smoke_test:
        pet.show_bubble_pop(burst=True)
        pet.simulate_task_done()
        QTimer.singleShot(300, lambda: (cleanup(), app.quit()))

    rc = app.exec()
    if args.smoke_test:
        cleanup()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
