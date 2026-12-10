"""Background WebP 8x6 sprite-sheet slicer, LRU cache, blink/breath state, and WAV SFX."""

from __future__ import annotations

import json
import os
import random
import threading
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6.QtGui import QImage, QPixmap

if os.name == "nt":
    import winsound
else:
    winsound = None  # type: ignore[assignment]


WORK_STATE_CLIPS = {
    "think": ("work_think", True, None),
    "tool": ("work_tool", True, None),
    "wait": ("work_wait", True, "alert.wav"),
    "result": ("work_result", True, None),
    "success": ("work_success", False, "palm.wav"),
    "error": ("work_error", False, "hiss.wav"),
}

ZONE_REACTIONS = {
    "hairpin": ("click_wave", "✦ 发夹上的四芒星在发光哦~", "nya.wav"),
    "ahoge": ("turn", "📡 呆毛雷达接收到信号！", "nya.wav"),
    "head": ("click_happy", "呜喵~ 摸头最舒服了♪", "nya.wav"),
    "face": ("click_shy", "戳脸颊会变软的啦…", "nya.wav"),
    "tail": ("click_tsundere", "呀！尾巴是敏感带，不许偷袭！", "hiss.wav"),
    "body": ("click_tickle", "好痒哈哈~ 点气泡可以看优化建议哦", "nya.wav"),
}


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    """Convert a Pillow RGBA image into an independent QPixmap."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    raw = rgba.tobytes("raw", "RGBA")
    qimg = QImage(raw, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
    return QPixmap.fromImage(qimg)


def slice_webp_sheet(
    sheet_path: Path,
    cols: int,
    rows: int,
    target_size: tuple[int, int],
) -> list[QImage]:
    """Slice one WxH grid WebP sprite sheet into a list of QImages."""
    img = Image.open(sheet_path).convert("RGBA")
    sw, sh = img.size
    cell_w = sw // cols
    cell_h = sh // rows
    tw, th = target_size
    frames: list[QImage] = []
    for r in range(rows):
        for c in range(cols):
            box = (c * cell_w, r * cell_h, (c + 1) * cell_w, (r + 1) * cell_h)
            cell = img.crop(box)
            if (cell_w, cell_h) != (tw, th):
                cell = cell.resize((tw, th), Image.Resampling.BILINEAR)
            raw = cell.tobytes("raw", "RGBA")
            qimg = QImage(raw, tw, th, tw * 4, QImage.Format.Format_RGBA8888).copy()
            frames.append(qimg)
    return frames


class SpriteEngine:
    """Manages sprite sheets, static blink frames, LRU caching, and WAV playback."""

    MAX_LRU_CLIPS = 5

    def __init__(self, assets_dir: Path, muted: bool = False) -> None:
        self.assets_dir = assets_dir
        self.sheets_dir = assets_dir / "sheets"
        self.sounds_dir = assets_dir / "sounds"
        self.muted = muted

        self.manifest: dict = {}
        self.cols = 8
        self.rows = 6
        self.aspect = 1.5
        self.target_size = (450, 300)

        self.rest_pixmap: QPixmap | None = None
        self.drowsy_pixmap: QPixmap | None = None
        self.sleep_pixmap: QPixmap | None = None

        self._lock = threading.Lock()
        self._clip_cache: OrderedDict[str, list[QPixmap]] = OrderedDict()
        self._inflight: dict[str, Future] = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="SpriteSlice")
        self._load_manifest_and_rest()

    def _load_manifest_and_rest(self) -> None:
        manifest_path = self.sheets_dir / "manifest.json"
        if manifest_path.exists():
            self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.cols = int(self.manifest.get("cols", 8))
            self.rows = int(self.manifest.get("rows", 6))
            self.aspect = float(self.manifest.get("aspect", 1.5))

        rest_name = self.manifest.get("restFile", "rest.png")
        self.rest_pixmap = self._load_static_pixmap(rest_name)
        self.drowsy_pixmap = self._load_static_pixmap("drowsy.png") or self.rest_pixmap
        self.sleep_pixmap = self._load_static_pixmap("sleep.png") or self.drowsy_pixmap

    def _load_static_pixmap(self, filename: str) -> QPixmap | None:
        p = self.sheets_dir / filename
        if not p.exists():
            return None
        img = Image.open(p).convert("RGBA")
        if img.size != self.target_size:
            img = img.resize(self.target_size, Image.Resampling.LANCZOS)
        return pil_to_qpixmap(img)

    def warm_core_clips(self) -> None:
        for name in ("idle", "work_think", "work_tool", "work_success", "drag"):
            self.request_clip(name)

    def get_clip_frames(self, clip_name: str) -> list[QPixmap] | None:
        with self._lock:
            frames = self._clip_cache.get(clip_name)
            if frames is not None:
                self._clip_cache.move_to_end(clip_name)
                return frames
        self.request_clip(clip_name)
        return None

    def get_clip_fps(self, clip_name: str) -> float:
        meta = (self.manifest.get("clips") or {}).get(clip_name) or {}
        return float(meta.get("fps", 12.0))

    def request_clip(
        self,
        clip_name: str,
        on_ready: Callable[[str], None] | None = None,
    ) -> None:
        clips = self.manifest.get("clips") or {}
        if clip_name not in clips:
            return
        with self._lock:
            if clip_name in self._clip_cache:
                self._clip_cache.move_to_end(clip_name)
                if on_ready:
                    on_ready(clip_name)
                return
            if clip_name in self._inflight:
                return

            files = list(clips[clip_name].get("files") or [])
            fut = self._executor.submit(self._decode_clip_worker, clip_name, files)
            self._inflight[clip_name] = fut
            if on_ready:
                fut.add_done_callback(lambda _f: on_ready(clip_name))

    def _decode_clip_worker(self, clip_name: str, files: list[str]) -> list[QImage]:
        all_images: list[QImage] = []
        for fname in files:
            p = self.sheets_dir / fname
            if p.exists():
                all_images.extend(slice_webp_sheet(p, self.cols, self.rows, self.target_size))
        return all_images

    def finalize_ready_clips(self) -> None:
        """Convert finished background QImage slices into QPixmaps on the GUI thread."""
        done_names: list[str] = []
        with self._lock:
            for name, fut in list(self._inflight.items()):
                if fut.done():
                    done_names.append(name)
        for name in done_names:
            with self._lock:
                fut = self._inflight.pop(name, None)
            if fut is None:
                continue
            try:
                qimgs = fut.result()
                pixmaps = [QPixmap.fromImage(qi) for qi in qimgs]
                if pixmaps:
                    with self._lock:
                        self._clip_cache[name] = pixmaps
                        self._clip_cache.move_to_end(name)
                        while len(self._clip_cache) > self.MAX_LRU_CLIPS:
                            self._clip_cache.popitem(last=False)
            except Exception:
                pass

    def play_sound(self, filename: str | None) -> None:
        if self.muted or not filename or winsound is None:
            return
        p = self.sounds_dir / filename
        if not p.exists():
            return
        try:
            winsound.PlaySound(
                str(p),
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
        except Exception:
            pass

    @staticmethod
    def detect_hit_zone(nx: float, ny: float, facing_left: bool = False) -> str:
        """Map normalized (0..1) coordinates to the 6-zone hitbox layout."""
        x = 1.0 - nx if facing_left else nx
        if 0.54 <= x <= 0.65 and 0.29 <= ny <= 0.44:
            return "hairpin"
        if 0.44 <= x <= 0.56 and 0.18 <= ny <= 0.29:
            return "ahoge"
        if 0.36 <= x <= 0.64 and 0.18 <= ny <= 0.38:
            return "head"
        if 0.40 <= x <= 0.58 and 0.38 < ny <= 0.54:
            return "face"
        if 0.53 <= x <= 0.67 and 0.70 <= ny <= 0.96:
            return "tail"
        return "body"

    @staticmethod
    def pick_blink_pixmap(
        rest: QPixmap | None,
        drowsy: QPixmap | None,
        sleep: QPixmap | None,
        dt_ms: float,
        double_blink: bool,
    ) -> tuple[QPixmap | None, bool]:
        """Return (pixmap, blink_finished) for natural anime blinking."""
        if dt_ms < 0:
            return rest, False
        total = 340.0 if double_blink else 150.0
        if dt_ms < 38:
            return drowsy or rest, False
        if dt_ms < 112:
            return sleep or drowsy or rest, False
        if dt_ms < 150:
            return drowsy or rest, False
        if double_blink:
            if dt_ms < 195:
                return rest, False
            if dt_ms < 230:
                return drowsy or rest, False
            if dt_ms < 305:
                return sleep or drowsy or rest, False
            if dt_ms < 340:
                return drowsy or rest, False
        return rest, dt_ms >= total

    @staticmethod
    def next_blink_delay_ms() -> tuple[float, bool]:
        return 3000.0 + random.random() * 3200.0, random.random() < 0.20

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
