"""Always-on-top transparent floating pet window with 60fps dynamics & tray icon."""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from app.bubble_widget import BubblePopup
from app.config import DEFAULT_PREFS_PATH, PetPrefs, record_manual_exit
from app.local_server import PetStateHub
from app.prompt_engine import PromptSuggestion
from app.sprite_engine import SpriteEngine, WORK_STATE_CLIPS, ZONE_REACTIONS


@dataclass
class StarParticle:
    x: float
    y: float
    vx: float
    vy: float
    size: float
    life: float
    max_life: float
    rot: float
    vrot: float
    color: QColor


def _build_star_icon() -> QIcon:
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#9c78ff"))
    p.setPen(QColor("#dbeaff"))
    path = QPainterPath()
    cx, cy, outer, inner = 16.0, 16.0, 13.0, 4.2
    for i in range(8):
        rad = outer if i % 2 == 0 else inner
        ang = i * math.pi / 4.0
        pt = QPointF(cx + math.cos(ang) * rad, cy + math.sin(ang) * rad)
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    p.drawPath(path)
    p.end()
    return QIcon(pix)


class PetWindow(QWidget):
    """Frameless transparent always-on-top floating desktop pet."""

    state_snapshot_signal = Signal(object, bool)
    show_request_signal = Signal()
    suggest_ready_signal = Signal(str, object)
    optimize_ready_signal = Signal(str, str, int)

    def __init__(
        self,
        hub: PetStateHub,
        sprite_engine: SpriteEngine,
        prefs: PetPrefs,
        enable_tray: bool = True,
        demo_bubble: bool = False,
    ) -> None:
        super().__init__(None)
        self.hub = hub
        self.sprites = sprite_engine
        self.prefs = prefs

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setMouseTracking(True)

        self._apply_pet_size(prefs.size_px)
        self._restore_or_dock_position()

        # Animation & physics state
        self._mode = "rest"  # "rest" | "workloop" | "oneshot" | "drag" | "stroll"
        self._active_clip: str | None = None
        self._frame_idx = 0
        self._last_frame_ms = time.monotonic() * 1000.0
        self._oneshot_until = 0.0
        self._facing_left = False

        # Crossfade snapshot
        self._xfade_from: QPixmap | None = None
        self._xfade_start = 0.0
        self._xfade_dur = 130.0
        self._last_drawn: QPixmap | None = None

        # Blinking
        delay, dbl = self.sprites.next_blink_delay_ms()
        self._next_blink_ms = time.monotonic() * 1000.0 + delay
        self._double_blink = dbl

        # Drag & spring physics
        self._dragging = False
        self._drag_moved = False
        self._press_global = QPoint()
        self._drag_offset = QPoint()
        self._last_drag_x = 0
        self._vel_x = 0.0
        self._tilt_deg = 0.0
        self._tilt_vel = 0.0
        self._squash_x = 1.0
        self._squash_y = 1.0

        # Stroll state
        self._stroll_vx = 72.0
        self._stroll_vy = 38.0

        # Particles & toast
        self._particles: list[StarParticle] = []
        self._toast_text = ""
        self._toast_until = 0.0
        self._last_snapshot_seq = 0
        self._last_animated_key = ("", "idle", "")

        # Sibling frosted-glass bubble popup
        self.bubble = BubblePopup(None)
        self.bubble.set_ai_backend(self.prefs.ai_backend)
        snap = self.hub.get_snapshot()
        self._last_snapshot_seq = int(snap.get("snapshotSeq") or 0)
        self.bubble.apply_state_snapshot(snap)
        self.bubble.set_builtin_prompts(self.hub.builtin_prompts)
        self.bubble.copy_prompt.connect(self._copy_to_clipboard)
        self.bubble.refresh_suggestions.connect(self._on_refresh_suggestions)
        self.bubble.optimize_prompt.connect(self._on_optimize_prompt)
        self.bubble.select_session.connect(self._on_select_session)
        self.bubble.user_activity.connect(self.hub.touch_user_activity)

        # Wire hub signals safely onto Qt GUI thread
        self.state_snapshot_signal.connect(self._handle_state_snapshot)
        self.show_request_signal.connect(self._handle_show_request)
        self.suggest_ready_signal.connect(self._on_suggest_ready)
        self.optimize_ready_signal.connect(self.bubble.set_optimized_result)

        self.hub.on_state_snapshot = lambda s, auto_pop: self.state_snapshot_signal.emit(s, auto_pop)
        self.hub.on_show_request = lambda: self.show_request_signal.emit()

        # System tray
        self.tray: QSystemTrayIcon | None = None
        if enable_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self._init_tray()

        self.sprites.warm_core_clips()

        # 60fps main animation loop
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        # Auto-reset transient success/error clips
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._reset_to_rest)

        if demo_bubble:
            QTimer.singleShot(350, lambda: self.show_bubble_pop(burst=True))

    def _apply_pet_size(self, height_px: int) -> None:
        self.prefs.size_px = max(160, min(380, height_px))
        w = int(round(self.prefs.size_px * self.sprites.aspect))
        self.setFixedSize(w, self.prefs.size_px)

    def _restore_or_dock_position(self) -> None:
        if self.prefs.pos_x is not None and self.prefs.pos_y is not None:
            saved_pt = QPoint(self.prefs.pos_x + self.width() // 2, self.prefs.pos_y + self.height() // 2)
            screen = QGuiApplication.screenAt(saved_pt) or QGuiApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
            x = max(avail.left() - 40, min(avail.right() - self.width() + 40, self.prefs.pos_x))
            y = max(avail.top() - 20, min(avail.bottom() - self.height() + 20, self.prefs.pos_y))
            self.move(x, y)
        else:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
            self.move(avail.right() - self.width() - 28, avail.bottom() - self.height() - 36)

    def _dock_bottom_right(self) -> None:
        screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        self.move(avail.right() - self.width() - 28, avail.bottom() - self.height() - 36)
        self._save_position()
        if self.bubble.isVisible():
            self.bubble.position_near_rect(self.geometry())

    def _save_position(self) -> None:
        self.prefs.pos_x = self.x()
        self.prefs.pos_y = self.y()
        self.prefs.save(DEFAULT_PREFS_PATH)

    def _init_tray(self) -> None:
        self.tray = QSystemTrayIcon(_build_star_icon(), self)
        self.tray.setToolTip("Gemini 娘 · Antigravity 提示词桌宠")
        menu = QMenu()
        menu.addAction("✦ 展开/收起建议气泡", self.toggle_bubble)
        menu.addAction("✎ 打开提示词润色器", self.open_optimizer)
        menu.addAction("📚 打开提示词库", self.open_prompt_library)
        menu.addAction("🎉 模拟任务完成弹气泡", self.simulate_task_done)
        menu.addSeparator()
        menu.addAction("📍 贴回屏幕右下角", self._dock_bottom_right)
        menu.addAction("🚪 退出桌宠", self._quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.toggle_bubble()
            if reason == QSystemTrayIcon.ActivationReason.Trigger
            else None
        )
        self.tray.show()

    def _begin_crossfade(self, dur_ms: float = 130.0) -> None:
        if self._last_drawn is not None:
            self._xfade_from = self._last_drawn
            self._xfade_start = time.monotonic() * 1000.0
            self._xfade_dur = dur_ms

    def _switch_clip(self, mode: str, clip_name: str, duration_ms: float = 0.0) -> None:
        self._begin_crossfade(125.0)
        self._mode = mode
        self._active_clip = clip_name
        self._frame_idx = 0
        self._last_frame_ms = time.monotonic() * 1000.0
        self.sprites.request_clip(clip_name)
        if duration_ms > 0:
            self._oneshot_until = self._last_frame_ms + duration_ms
        else:
            self._oneshot_until = 0.0

    def _reset_to_rest(self) -> None:
        if self._dragging:
            return
        self._begin_crossfade(140.0)
        if self.prefs.stroll_enabled:
            self._mode = "stroll"
            self._active_clip = "move_step"
            self.sprites.request_clip("move_step")
        else:
            self._mode = "rest"
            self._active_clip = None

    def _spawn_stars(self, count: int = 12, cx: float | None = None, cy: float | None = None) -> None:
        w, h = self.width(), self.height()
        ox = w * 0.5 if cx is None else cx
        oy = h * 0.44 if cy is None else cy
        palette = [QColor("#75beff"), QColor("#b388ff"), QColor("#f487d0"), QColor("#ffe082")]
        for _ in range(count):
            ang = random.uniform(0, math.pi * 2)
            spd = random.uniform(0.8, 2.4)
            self._particles.append(
                StarParticle(
                    x=ox + random.uniform(-18, 18),
                    y=oy + random.uniform(-18, 18),
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd - 0.8,
                    size=random.uniform(4.5, 9.5),
                    life=0.0,
                    max_life=random.uniform(34.0, 58.0),
                    rot=random.uniform(0, math.pi),
                    vrot=random.uniform(-0.1, 0.1),
                    color=random.choice(palette),
                )
            )

    def _show_toast(self, text: str, duration_sec: float = 2.4) -> None:
        self._toast_text = text
        self._toast_until = time.monotonic() + duration_sec

    def show_bubble_pop(self, burst: bool = False) -> None:
        self.bubble.position_near_rect(self.geometry())
        self.bubble.show()
        self.bubble.raise_()
        if burst:
            self._spawn_stars(14)

    def toggle_bubble(self) -> None:
        if self.bubble.isVisible():
            self.bubble.hide()
        else:
            self.show_bubble_pop(burst=True)

    def open_optimizer(self) -> None:
        self.bubble.switch_tab(1)
        self.show_bubble_pop(burst=False)
        self.bubble.activateWindow()
        self.bubble.raw_input.setFocus()

    def open_prompt_library(self) -> None:
        self.bubble.switch_tab(2)
        self.show_bubble_pop(burst=False)
        self.bubble.activateWindow()
        self.bubble.lib_search.setFocus()

    def simulate_task_done(self) -> None:
        self.hub.handle_hook_payload(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "lastUserInput": "完成当前模块的桌宠与提示词优化开发",
            }
        )

    def _handle_show_request(self) -> None:
        self.showNormal()
        self.raise_()
        self.show_bubble_pop(burst=True)

    def _handle_state_snapshot(self, snap: dict, should_auto_pop: bool) -> None:
        seq = int(snap.get("snapshotSeq") or 0)
        if seq and seq < self._last_snapshot_seq:
            return
        if seq:
            self._last_snapshot_seq = seq

        self.bubble.apply_state_snapshot(snap)
        active_id = str(snap.get("activeConversationId") or "")
        event_id = str(snap.get("eventConvId") or active_id)
        is_fresh = bool(snap.get("isFreshCompletion"))
        active_state = str(snap.get("state") or "idle")
        active_ver = str(snap.get("activeStepVersion") or "")

        # Background task completed while user is focused on another task:
        if event_id != active_id:
            if is_fresh:
                self.sprites.play_sound("alert.wav")
                self._spawn_stars(8)
                self._show_toast("🟢 有后台任务刚完成（点气泡切换）")
            return

        anim_key = (active_id, active_state, active_ver)
        if anim_key == self._last_animated_key and not is_fresh:
            return
        self._last_animated_key = anim_key

        if active_state == "idle":
            if self._mode == "workloop":
                self._reset_to_rest()
            return
        if self._dragging:
            return
        cfg = WORK_STATE_CLIPS.get(active_state)
        if not cfg:
            return
        clip_name, is_loop, sound_file = cfg
        if sound_file:
            self.sprites.play_sound(sound_file)
        if is_loop:
            self._reset_timer.stop()
            self._switch_clip("workloop", clip_name)
        else:
            self._switch_clip("oneshot", clip_name, duration_ms=5200.0)
            self._reset_timer.start(5200)
            if active_state == "success":
                self._spawn_stars(16)
                self._squash_x, self._squash_y = 1.14, 0.88
                if should_auto_pop and self.prefs.auto_pop_bubble:
                    self.show_bubble_pop(burst=False)
            elif active_state == "error" and should_auto_pop and self.prefs.auto_pop_bubble:
                self.show_bubble_pop(burst=False)

    def _on_select_session(self, conv_id: str) -> None:
        snap = self.hub.select_session(conv_id)
        self._last_animated_key = (
            str(snap.get("activeConversationId") or ""),
            str(snap.get("state") or "idle"),
            str(snap.get("activeStepVersion") or ""),
        )
        self.bubble.set_status_text("✦ 已切换到该任务缓存建议（未重复询问）")

    def _copy_to_clipboard(self, text: str) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self._spawn_stars(12)
        self.sprites.play_sound("nya.wav")
        self._show_toast("✓ 已复制提示词")

    def _on_refresh_suggestions(self, mode: str, conv_id: str, force: bool) -> None:
        def worker() -> None:
            res = self.hub.refresh_suggestions(mode=mode, conv_id=conv_id or None, force=force)
            self.suggest_ready_signal.emit(conv_id, res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_suggest_ready(self, conv_id: str, res: object) -> None:
        if isinstance(res, dict):
            self.bubble.mark_codex_suggest_finished(conv_id, res)
        self._spawn_stars(10)

    def _on_optimize_prompt(self, raw_text: str, mode: str, conv_id: str, req_seq: int) -> None:
        def worker() -> None:
            result = self.hub.optimize_prompt(raw_text, mode=mode, conv_id=conv_id or None)
            self.optimize_ready_signal.emit(result, conv_id, req_seq)

        threading.Thread(target=worker, daemon=True).start()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._press_global = event.globalPosition().toPoint()
            self._drag_offset = self._press_global - self.pos()
            self._last_drag_x = self._press_global.x()
            self._vel_x = 0.0
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._dragging:
            return
        gpos = event.globalPosition().toPoint()
        if not self._drag_moved and (gpos - self._press_global).manhattanLength() > 5:
            self._drag_moved = True
            self._reset_timer.stop()
            self._switch_clip("drag", "drag")
        if self._drag_moved:
            dx = gpos.x() - self._last_drag_x
            self._last_drag_x = gpos.x()
            self._vel_x = self._vel_x * 0.55 + dx * 0.45
            self.move(gpos - self._drag_offset)
            if self.bubble.isVisible():
                self.bubble.position_near_rect(self.geometry())
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or not self._dragging:
            return
        self._dragging = False
        if self._drag_moved:
            self._squash_x, self._squash_y = 1.18, 0.84
            self.sprites.play_sound("land.wav")
            self._spawn_stars(8, cy=self.height() * 0.82)
            self._save_position()
            self._reset_to_rest()
        else:
            # Click: trigger zone reaction + toggle suggestion bubble
            pt = event.position()
            zone = self.sprites.detect_hit_zone(
                pt.x() / max(1, self.width()),
                pt.y() / max(1, self.height()),
                facing_left=self._facing_left,
            )
            clip_name, msg, sfx = ZONE_REACTIONS.get(zone, ZONE_REACTIONS["body"])
            self._squash_x, self._squash_y = 1.11, 0.90
            self.sprites.play_sound(sfx)
            self._switch_clip("oneshot", clip_name, duration_ms=2600.0)
            self._reset_timer.start(2600)
            self._spawn_stars(10, cx=pt.x(), cy=pt.y())
            self._show_toast(msg)
            self.toggle_bubble()
        event.accept()

    def _open_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("✦ 展开 / 收起建议气泡", self.toggle_bubble)
        menu.addAction("✎ 打开提示词润色器", self.open_optimizer)
        menu.addAction("📚 打开提示词库", self.open_prompt_library)
        menu.addAction("🎉 模拟任务完成弹气泡", self.simulate_task_done)
        menu.addSeparator()

        stroll_act = QAction("🐾 全屏自由漫步", menu, checkable=True)
        stroll_act.setChecked(self.prefs.stroll_enabled)
        stroll_act.triggered.connect(self._toggle_stroll)
        menu.addAction(stroll_act)

        size_menu = menu.addMenu("📐 调整大小")
        for label, px in (("小 (190px)", 190), ("中 (240px)", 240), ("大 (300px)", 300)):
            act = QAction(label, size_menu, checkable=True)
            act.setChecked(abs(self.prefs.size_px - px) < 15)
            act.triggered.connect(lambda _chk=False, p=px: self._change_size(p))
            size_menu.addAction(act)

        mute_act = QAction("🔇 静音模式", menu, checkable=True)
        mute_act.setChecked(self.prefs.muted)
        mute_act.triggered.connect(self._toggle_mute)
        menu.addAction(mute_act)

        autostart_act = QAction("🚀 随 Antigravity 自动启动", menu, checkable=True)
        autostart_act.setChecked(self.prefs.auto_start)
        autostart_act.triggered.connect(self._toggle_auto_start)
        menu.addAction(autostart_act)

        ai_menu = menu.addMenu("🤖 默认 AI 引擎")
        for label, backend_key in (
            ("Gemini CLI（已登录账号额度 · 默认）", "gemini"),
            ("Codex CLI（备选）", "codex"),
            ("仅本地规则（零外部调用）", "local"),
        ):
            act = QAction(label, ai_menu, checkable=True)
            act.setChecked(self.prefs.ai_backend == backend_key)
            act.triggered.connect(lambda _chk=False, b=backend_key: self._change_ai_backend(b))
            ai_menu.addAction(act)

        menu.addAction("📍 贴回右下角", self._dock_bottom_right)
        menu.addSeparator()
        menu.addAction("🚪 退出桌宠", self._quit_app)
        menu.exec(global_pos)

    def _toggle_stroll(self, checked: bool) -> None:
        self.prefs.stroll_enabled = checked
        self.prefs.save(DEFAULT_PREFS_PATH)
        if checked:
            self._switch_clip("stroll", "move_step")
        elif self._mode == "stroll":
            self._reset_to_rest()

    def _change_size(self, px: int) -> None:
        self._apply_pet_size(px)
        self.prefs.save(DEFAULT_PREFS_PATH)
        if self.bubble.isVisible():
            self.bubble.position_near_rect(self.geometry())

    def _toggle_mute(self, checked: bool) -> None:
        self.prefs.muted = checked
        self.sprites.muted = checked
        self.prefs.save(DEFAULT_PREFS_PATH)

    def _toggle_auto_start(self, checked: bool) -> None:
        self.prefs.auto_start = checked
        self.prefs.save(DEFAULT_PREFS_PATH)

    def _change_ai_backend(self, backend: str) -> None:
        self.prefs.ai_backend = backend
        self.prefs.save(DEFAULT_PREFS_PATH)
        self.hub.ai_backend = backend
        self.bubble.set_ai_backend(backend)

    def _quit_app(self) -> None:
        record_manual_exit(getattr(self.hub, "last_ls_addr", ""))
        self.shutdown()
        QApplication.quit()

    def _tick(self) -> None:
        now_ms = time.monotonic() * 1000.0
        self.sprites.finalize_ready_clips()

        if self._mode == "oneshot" and self._oneshot_until > 0 and now_ms >= self._oneshot_until:
            self._reset_to_rest()

        # Advance active sprite clip
        if self._active_clip:
            frames = self.sprites.get_clip_frames(self._active_clip)
            if frames:
                fps = max(1.0, self.sprites.get_clip_fps(self._active_clip))
                step_ms = 1000.0 / fps
                if now_ms - self._last_frame_ms >= step_ms:
                    advance = int((now_ms - self._last_frame_ms) // step_ms)
                    self._last_frame_ms += advance * step_ms
                    self._frame_idx = (self._frame_idx + advance) % len(frames)

        # Stroll across screen and bounce on edges
        if self._mode == "stroll" and not self._dragging:
            screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
            nx = self.x() + self._stroll_vx * 0.016
            ny = self.y() + self._stroll_vy * 0.016
            if nx <= avail.left() + 8:
                nx = avail.left() + 8
                self._stroll_vx = abs(self._stroll_vx)
            elif nx >= avail.right() - self.width() - 8:
                nx = avail.right() - self.width() - 8
                self._stroll_vx = -abs(self._stroll_vx)
            if ny <= avail.top() + 8:
                ny = avail.top() + 8
                self._stroll_vy = abs(self._stroll_vy)
            elif ny >= avail.bottom() - self.height() - 8:
                ny = avail.bottom() - self.height() - 8
                self._stroll_vy = -abs(self._stroll_vy)
            self._facing_left = self._stroll_vx < 0
            self.move(int(round(nx)), int(round(ny)))
            if self.bubble.isVisible():
                self.bubble.position_near_rect(self.geometry())

        # Spring tilt & squash recovery
        target_tilt = max(-16.0, min(16.0, -self._vel_x * 0.85)) if self._dragging else 0.0
        self._tilt_vel = (self._tilt_vel + (target_tilt - self._tilt_deg) * 0.18) * 0.78
        self._tilt_deg += self._tilt_vel
        self._vel_x *= 0.82
        self._squash_x += (1.0 - self._squash_x) * 0.18
        self._squash_y += (1.0 - self._squash_y) * 0.18

        # Update star particles
        for i in range(len(self._particles) - 1, -1, -1):
            pt = self._particles[i]
            pt.x += pt.vx
            pt.y += pt.vy
            pt.rot += pt.vrot
            pt.life += 1.0
            if pt.life >= pt.max_life:
                self._particles.pop(i)

        self.update()

    def _current_pixmap(self, now_ms: float) -> QPixmap | None:
        if self._active_clip:
            frames = self.sprites.get_clip_frames(self._active_clip)
            if frames:
                return frames[self._frame_idx % len(frames)]

        dt_blink = now_ms - self._next_blink_ms
        pix, finished = self.sprites.pick_blink_pixmap(
            self.sprites.rest_pixmap,
            self.sprites.drowsy_pixmap,
            self.sprites.sleep_pixmap,
            dt_blink,
            self._double_blink,
        )
        if finished:
            delay, dbl = self.sprites.next_blink_delay_ms()
            self._next_blink_ms = now_ms + delay
            self._double_blink = dbl
        return pix

    def paintEvent(self, _event) -> None:  # noqa: N802
        now_ms = time.monotonic() * 1000.0
        pix = self._current_pixmap(now_ms)
        if pix is None:
            return
        self._last_drawn = pix

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        w, h = self.width(), self.height()
        t_sec = now_ms / 1000.0
        breath_wave = 0.5 - 0.5 * math.cos(t_sec * 1.85)
        breath_scale_y = 1.0 + 0.017 * breath_wave
        breath_y = -2.2 * breath_wave
        sway_x = math.sin(t_sec * 1.2) * 0.9 if self._mode == "rest" else 0.0

        def draw_pix(pm: QPixmap, alpha: float) -> None:
            painter.save()
            painter.setOpacity(alpha)
            painter.translate(w / 2.0 + sway_x, h / 2.0 + breath_y)
            if abs(self._tilt_deg) > 0.05:
                painter.rotate(self._tilt_deg)
            sx = self._squash_x * (-1.0 if self._facing_left else 1.0)
            sy = self._squash_y * breath_scale_y
            painter.scale(sx, sy)
            painter.translate(-w / 2.0, -h / 2.0)
            painter.drawPixmap(QRect(0, 0, w, h), pm)
            painter.restore()

        if self._xfade_from is not None:
            xp = (now_ms - self._xfade_start) / max(1.0, self._xfade_dur)
            if xp >= 1.0:
                self._xfade_from = None
                draw_pix(pix, 1.0)
            else:
                t = max(0.0, xp)
                smooth = t * t * (3.0 - 2.0 * t)
                draw_pix(self._xfade_from, 1.0 - smooth)
                draw_pix(pix, smooth)
        else:
            draw_pix(pix, 1.0)

        # Render glowing 4-pointed star particles
        for pt in self._particles:
            prog = pt.life / pt.max_life
            alpha = prog / 0.2 if prog < 0.2 else max(0.0, 1.0 - (prog - 0.2) / 0.8)
            col = QColor(pt.color)
            col.setAlphaF(alpha * 0.9)
            painter.save()
            painter.translate(pt.x, pt.y)
            painter.rotate(math.degrees(pt.rot))
            painter.setBrush(col)
            painter.setPen(Qt.PenStyle.NoPen)
            r = pt.size * (1.0 - prog * 0.25)
            inner = r * 0.28
            path = QPainterPath()
            for i in range(8):
                rad = r if i % 2 == 0 else inner
                ang = i * math.pi / 4.0
                p = QPointF(math.cos(ang) * rad, math.sin(ang) * rad)
                if i == 0:
                    path.moveTo(p)
                else:
                    path.lineTo(p)
            path.closeSubpath()
            painter.drawPath(path)
            painter.restore()

        # Render compact feedback toast if active
        if self._toast_text and time.monotonic() < self._toast_until:
            painter.save()
            rect = QRect(12, 8, w - 24, 24)
            painter.setBrush(QColor(18, 21, 34, 220))
            painter.setPen(QColor(167, 116, 255, 160))
            painter.drawRoundedRect(rect, 11, 11)
            painter.setPen(QColor("#eef3ff"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._toast_text)
            painter.restore()

        painter.end()

    def shutdown(self) -> None:
        self._timer.stop()
        self._reset_timer.stop()
        if self.tray is not None:
            self.tray.hide()
        self.bubble.close()
        self.close()
