"""Frameless frosted-glass popup bubble for Next-Prompt Suggestions & Prompt Optimizer."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.prompt_engine import PromptSuggestion, filter_builtin_prompts, list_prompt_scenes


class SuggestionCard(QFrame):
    """Clickable prompt suggestion card with copy + edit actions."""

    clicked = Signal(str)
    edit_requested = Signal(str)

    def __init__(
        self,
        item: PromptSuggestion,
        parent: QWidget | None = None,
        click_label: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._item = item
        self._prompt = item.prompt
        self._click_label = click_label
        self.setObjectName("suggestionCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        tip_parts = [item.reason] if item.reason else []
        if item.source:
            tip_parts.append(f"来源：{item.source}")
        tip_parts.append("点击整张卡片即可复制完整提示词")
        self.setToolTip("\n".join(tip_parts))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        title_lbl = QLabel(item.title)
        title_lbl.setObjectName("cardTitle")
        title_lbl.setWordWrap(True)
        tag_lbl = QLabel(item.tag)
        tag_lbl.setObjectName("cardTag")
        tag_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        top_row.addWidget(title_lbl, 1)
        top_row.addWidget(tag_lbl, 0, Qt.AlignmentFlag.AlignTop)

        if item.reason:
            preview = item.reason
        else:
            preview = item.prompt.replace("\n", " ")
            if len(preview) > 54:
                preview = preview[:54] + "…"
        sub_lbl = QLabel(preview)
        sub_lbl.setObjectName("cardPreview")
        sub_lbl.setWordWrap(True)

        text_col.addLayout(top_row)
        text_col.addWidget(sub_lbl)

        if item.source:
            src_lbl = QLabel(f"来源：{item.source}")
            src_lbl.setObjectName("cardSource")
            src_lbl.setWordWrap(True)
            text_col.addWidget(src_lbl)

        layout.addLayout(text_col, 1)

        self.edit_btn = QPushButton("润色")
        self.edit_btn.setObjectName("cardEditBtn")
        self.edit_btn.setToolTip("载入到提示词润色器填写占位符或微调")
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.clicked.connect(lambda: self.edit_requested.emit(self._prompt))
        layout.addWidget(self.edit_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._prompt)
        super().mouseReleaseEvent(event)


class BubblePopup(QWidget):
    """Floating dark-glass bubble for prompt suggestions and prompt refinement."""

    copy_prompt = Signal(str)
    refresh_suggestions = Signal(str, str, bool)  # mode, conv_id, force
    optimize_prompt = Signal(str, str, str, int)  # raw_text, mode, conv_id, req_seq
    select_session = Signal(str)  # conv_id
    user_activity = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(392)
        self._builtin_prompts: list[PromptSuggestion] = []
        self._active_scene = "全部"
        self._scene_buttons: dict[str, QPushButton] = {}
        self._lib_cards: list[SuggestionCard] = []
        self._session_buttons: dict[str, QPushButton] = {}
        self._active_conv_id: str = ""
        self._current_opt_conv_id: str = ""
        self._opt_drafts: dict[str, tuple[str, str]] = {}
        self._opt_req_seq: int = 0
        self._opt_inflight_seq: int | None = None
        self._suppress_activity = False
        self._codex_inflight_convs: set[str] = set()
        self._ai_backend: str = "gemini"
        self._last_pet_rect: QRect | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.card = QFrame(self)
        self.card.setObjectName("glassCard")
        outer.addWidget(self.card)

        root = QVBoxLayout(self.card)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header row: tab buttons + close
        head = QHBoxLayout()
        head.setSpacing(6)

        self.tab_suggest_btn = QPushButton("✦ 下一步建议")
        self.tab_suggest_btn.setObjectName("tabBtn")
        self.tab_suggest_btn.setCheckable(True)
        self.tab_suggest_btn.setChecked(True)
        self.tab_suggest_btn.clicked.connect(lambda: self.switch_tab(0))

        self.tab_opt_btn = QPushButton("✎ 提示词润色")
        self.tab_opt_btn.setObjectName("tabBtn")
        self.tab_opt_btn.setCheckable(True)
        self.tab_opt_btn.clicked.connect(lambda: self.switch_tab(1))

        self.tab_lib_btn = QPushButton("📚 提示词库")
        self.tab_lib_btn.setObjectName("tabBtn")
        self.tab_lib_btn.setCheckable(True)
        self.tab_lib_btn.clicked.connect(lambda: self.switch_tab(2))

        close_btn = QPushButton("✕")
        close_btn.setObjectName("closeBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setToolTip("收起气泡")
        close_btn.clicked.connect(self.hide)

        head.addWidget(self.tab_suggest_btn)
        head.addWidget(self.tab_opt_btn)
        head.addWidget(self.tab_lib_btn)
        head.addStretch(1)
        head.addWidget(close_btn)
        root.addLayout(head)

        self.stack = QStackedWidget()
        root.addWidget(self.stack)

        # Page 0: Suggestions
        page_s = QWidget()
        ps_lay = QVBoxLayout(page_s)
        ps_lay.setContentsMargins(0, 0, 0, 0)
        ps_lay.setSpacing(8)

        self.sessions_bar = QWidget()
        self.sessions_bar_layout = QHBoxLayout(self.sessions_bar)
        self.sessions_bar_layout.setContentsMargins(0, 0, 0, 0)
        self.sessions_bar_layout.setSpacing(5)
        self.sessions_bar.setVisible(False)
        ps_lay.addWidget(self.sessions_bar)

        self.summary_lbl = QLabel("等待你的下一条指令")
        self.summary_lbl.setObjectName("summaryBadge")
        self.summary_lbl.setWordWrap(True)
        ps_lay.addWidget(self.summary_lbl)

        self.cards_container = QVBoxLayout()
        self.cards_container.setSpacing(7)
        ps_lay.addLayout(self.cards_container)

        s_foot = QHBoxLayout()
        s_foot.setSpacing(6)
        self.refresh_local_btn = QPushButton("刷新建议")
        self.refresh_local_btn.setObjectName("actionBtn")
        self.refresh_local_btn.clicked.connect(
            lambda: self.refresh_suggestions.emit("local", self._active_conv_id, True)
        )

        self.refresh_codex_btn = QPushButton("✨ Gemini 深度建议")
        self.refresh_codex_btn.setObjectName("primaryBtn")
        self.refresh_codex_btn.clicked.connect(self._on_codex_suggest)

        s_foot.addWidget(self.refresh_local_btn)
        s_foot.addWidget(self.refresh_codex_btn, 1)
        ps_lay.addLayout(s_foot)
        self.stack.addWidget(page_s)

        # Page 1: Prompt Optimizer
        page_o = QWidget()
        po_lay = QVBoxLayout(page_o)
        po_lay.setContentsMargins(0, 0, 0, 0)
        po_lay.setSpacing(8)

        hint_lbl = QLabel("输入一句大白话，快速整理成发给 Antigravity 的高质量指令：")
        hint_lbl.setObjectName("mutedHint")
        hint_lbl.setWordWrap(True)
        po_lay.addWidget(hint_lbl)

        self.raw_input = QTextEdit()
        self.raw_input.setObjectName("promptEdit")
        self.raw_input.setPlaceholderText("例如：帮我把这个页面的列表加载慢修一下，顺便加个失败重试")
        self.raw_input.setFixedHeight(68)
        self.raw_input.textChanged.connect(self._on_editor_activity)
        po_lay.addWidget(self.raw_input)

        o_btns = QHBoxLayout()
        o_btns.setSpacing(6)
        self.opt_local_btn = QPushButton("⚡ 快速结构化")
        self.opt_local_btn.setObjectName("actionBtn")
        self.opt_local_btn.clicked.connect(lambda: self._trigger_optimize("local"))

        self.opt_codex_btn = QPushButton("✨ Gemini 深度润色")
        self.opt_codex_btn.setObjectName("primaryBtn")
        self.opt_codex_btn.clicked.connect(lambda: self._trigger_optimize("ai"))

        o_btns.addWidget(self.opt_local_btn)
        o_btns.addWidget(self.opt_codex_btn, 1)
        po_lay.addLayout(o_btns)

        self.opt_output = QTextEdit()
        self.opt_output.setObjectName("promptOutput")
        self.opt_output.setPlaceholderText("润色后的提示词会显示在这里…")
        self.opt_output.setFixedHeight(96)
        po_lay.addWidget(self.opt_output)

        copy_opt_btn = QPushButton("📋 复制润色结果（回 Antigravity Ctrl+V）")
        copy_opt_btn.setObjectName("primaryBtn")
        copy_opt_btn.clicked.connect(self._copy_optimized_output)
        po_lay.addWidget(copy_opt_btn)

        self.stack.addWidget(page_o)

        # Page 2: Curated Prompt Library
        page_l = QWidget()
        pl_lay = QVBoxLayout(page_l)
        pl_lay.setContentsMargins(0, 0, 0, 0)
        pl_lay.setSpacing(7)

        self.lib_search = QLineEdit()
        self.lib_search.setObjectName("libSearch")
        self.lib_search.setPlaceholderText("🔍 搜索名称、场景、提示词或来源…")
        self.lib_search.textChanged.connect(self._on_search_changed)
        pl_lay.addWidget(self.lib_search)

        self.lib_scenes_grid = QGridLayout()
        self.lib_scenes_grid.setSpacing(5)
        pl_lay.addLayout(self.lib_scenes_grid)

        self.lib_count_lbl = QLabel("共 0 条可复用提示词")
        self.lib_count_lbl.setObjectName("mutedHint")
        pl_lay.addWidget(self.lib_count_lbl)

        self.lib_scroll = QScrollArea()
        self.lib_scroll.setObjectName("libScroll")
        self.lib_scroll.setWidgetResizable(True)
        self.lib_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lib_scroll.setFixedHeight(290)

        self.lib_scroll_inner = QWidget()
        self.lib_scroll_inner.setObjectName("libScrollInner")
        self.lib_cards_layout = QVBoxLayout(self.lib_scroll_inner)
        self.lib_cards_layout.setContentsMargins(0, 0, 4, 0)
        self.lib_cards_layout.setSpacing(7)
        self.lib_cards_layout.addStretch(1)
        self.lib_scroll.setWidget(self.lib_scroll_inner)
        pl_lay.addWidget(self.lib_scroll)

        self.stack.addWidget(page_l)

        self.status_lbl = QLabel("点击卡片直接复制 · 可拖拽 Gemini 娘移动")
        self.status_lbl.setObjectName("statusFoot")
        root.addWidget(self.status_lbl)

        self._apply_styles()

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            #glassCard {
                background-color: rgba(18, 21, 34, 242);
                border: 1px solid rgba(167, 116, 255, 130);
                border-radius: 16px;
            }
            QLabel { color: #eef1ff; font-family: "Microsoft YaHei", "Segoe UI", sans-serif; }
            #summaryBadge {
                background-color: rgba(111, 182, 255, 34);
                border: 1px solid rgba(111, 182, 255, 90);
                border-radius: 9px;
                padding: 6px 9px;
                font-size: 12px;
                color: #cbe5ff;
            }
            #mutedHint { font-size: 11.5px; color: #aeb7da; }
            #statusFoot { font-size: 11px; color: #8c96bd; }
            #tabBtn {
                background-color: rgba(255, 255, 255, 14);
                color: #b7c0e3;
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 8px;
                padding: 5px 10px;
                font-size: 12px;
                font-weight: 600;
            }
            #tabBtn:checked {
                background-color: rgba(167, 116, 255, 76);
                border-color: rgba(167, 116, 255, 190);
                color: #ffffff;
            }
            #closeBtn {
                background-color: transparent;
                color: #9ba5cc;
                border: none;
                border-radius: 6px;
                font-size: 13px;
            }
            #closeBtn:hover { background-color: rgba(255, 255, 255, 24); color: #ffffff; }
            #suggestionCard {
                background-color: rgba(255, 255, 255, 13);
                border: 1px solid rgba(255, 255, 255, 26);
                border-radius: 11px;
            }
            #suggestionCard:hover {
                background-color: rgba(139, 108, 255, 48);
                border-color: rgba(167, 116, 255, 185);
            }
            #cardTitle { font-size: 12.5px; font-weight: 600; color: #f5f7ff; }
            #cardPreview { font-size: 11px; color: #9ea8cc; }
            #cardSource { font-size: 10.5px; color: #7e88b0; }
            #libSearch {
                background-color: rgba(11, 13, 22, 220);
                border: 1px solid rgba(167, 116, 255, 95);
                border-radius: 8px;
                padding: 6px 9px;
                color: #f3f5ff;
                font-size: 12px;
            }
            #scenePill {
                background-color: rgba(255, 255, 255, 14);
                color: #b7c0e3;
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 7px;
                padding: 3px 8px;
                font-size: 11px;
            }
            #scenePill:checked {
                background-color: rgba(111, 182, 255, 58);
                border-color: rgba(111, 182, 255, 190);
                color: #ffffff;
                font-weight: 600;
            }
            #sessionPill {
                background-color: rgba(255, 255, 255, 12);
                color: #b7c0e3;
                border: 1px solid rgba(255, 255, 255, 26);
                border-radius: 7px;
                padding: 3px 7px;
                font-size: 11px;
            }
            #sessionPill:checked {
                background-color: rgba(139, 108, 255, 72);
                border-color: rgba(167, 116, 255, 200);
                color: #ffffff;
                font-weight: 600;
            }
            #sessionPill[unread="true"] {
                border-color: rgba(110, 231, 183, 185);
                color: #c8fce6;
            }
            #libScroll, #libScrollInner {
                background-color: transparent;
                border: none;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 2px 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(167, 116, 255, 110);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            #cardTag {
                background-color: rgba(111, 182, 255, 45);
                color: #9ad1ff;
                border-radius: 6px;
                padding: 1px 6px;
                font-size: 10.5px;
                font-weight: 600;
            }
            #cardEditBtn {
                background-color: rgba(255, 255, 255, 18);
                border: 1px solid rgba(255, 255, 255, 34);
                border-radius: 7px;
                color: #dbe2ff;
                padding: 4px 8px;
                font-size: 11px;
            }
            #cardEditBtn:hover { background-color: rgba(167, 116, 255, 90); }
            #actionBtn, #primaryBtn {
                border-radius: 8px;
                padding: 6px 10px;
                font-size: 12px;
                font-weight: 600;
                color: #f4f6ff;
            }
            #actionBtn {
                background-color: rgba(255, 255, 255, 18);
                border: 1px solid rgba(255, 255, 255, 36);
            }
            #actionBtn:hover { background-color: rgba(255, 255, 255, 32); }
            #primaryBtn {
                background-color: rgba(126, 92, 255, 150);
                border: 1px solid rgba(167, 116, 255, 200);
            }
            #primaryBtn:hover { background-color: rgba(146, 112, 255, 195); }
            #promptEdit, #promptOutput {
                background-color: rgba(11, 13, 22, 220);
                border: 1px solid rgba(167, 116, 255, 90);
                border-radius: 9px;
                padding: 6px 8px;
                color: #f3f5ff;
                font-size: 12px;
                font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
            }
            """
        )

    def _on_editor_activity(self) -> None:
        if not self._suppress_activity:
            self.user_activity.emit()

    def _on_search_changed(self, _text: str) -> None:
        if not self._suppress_activity:
            self.user_activity.emit()
        self._render_library_cards()

    def switch_tab(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self.tab_suggest_btn.setChecked(idx == 0)
        self.tab_opt_btn.setChecked(idx == 1)
        self.tab_lib_btn.setChecked(idx == 2)
        if not self._suppress_activity:
            self.user_activity.emit()
        self.adjustSize()
        if self.isVisible() and self._last_pet_rect is not None:
            self.position_near_rect(self._last_pet_rect)

    def set_builtin_prompts(self, items: list[PromptSuggestion]) -> None:
        self._builtin_prompts = list(items)
        self._rebuild_scene_pills()
        self._render_library_cards()

    def _rebuild_scene_pills(self) -> None:
        while self.lib_scenes_grid.count():
            it = self.lib_scenes_grid.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._scene_buttons.clear()

        scenes = ["全部", *list_prompt_scenes(self._builtin_prompts)]
        if self._active_scene not in scenes:
            self._active_scene = "全部"
        cols = 4
        for idx, sc in enumerate(scenes):
            btn = QPushButton(sc)
            btn.setObjectName("scenePill")
            btn.setCheckable(True)
            btn.setChecked(sc == self._active_scene)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _chk=False, s=sc: self._select_scene(s))
            self._scene_buttons[sc] = btn
            self.lib_scenes_grid.addWidget(btn, idx // cols, idx % cols)

    def _select_scene(self, scene: str) -> None:
        self._active_scene = scene
        for sc, btn in self._scene_buttons.items():
            btn.setChecked(sc == scene)
        self._render_library_cards()

    def _render_library_cards(self) -> None:
        while self.lib_cards_layout.count() > 1:
            it = self.lib_cards_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._lib_cards.clear()

        query = self.lib_search.text() if hasattr(self, "lib_search") else ""
        filtered = filter_builtin_prompts(self._builtin_prompts, scene=self._active_scene, query=query)
        self.lib_count_lbl.setText(f"共 {len(filtered)} 条匹配（点击复制，含【】占位符可点右侧「润色」填写）")
        for item in filtered:
            card = SuggestionCard(item, self.lib_scroll_inner)
            card.clicked.connect(lambda p, t=item.title: self._on_lib_card_clicked(t, p))
            card.edit_requested.connect(self._load_into_optimizer)
            self.lib_cards_layout.insertWidget(self.lib_cards_layout.count() - 1, card)
            self._lib_cards.append(card)

    def _on_lib_card_clicked(self, title: str, prompt: str) -> None:
        self.copy_prompt.emit(prompt)
        self.status_lbl.setText(f"✓ 已复制「{title}」，Ctrl+V 粘贴后替换【】占位符即可")

    def _sync_optimizer_session(self, next_conv_id: str) -> None:
        if next_conv_id == self._current_opt_conv_id:
            return
        # Save current task's draft/output before switching
        self._opt_drafts[self._current_opt_conv_id] = (
            self.raw_input.toPlainText(),
            self.opt_output.toPlainText(),
        )
        self._current_opt_conv_id = next_conv_id
        draft, out = self._opt_drafts.get(next_conv_id, ("", ""))
        self._suppress_activity = True
        try:
            self.raw_input.setPlainText(draft)
            self.opt_output.setPlainText(out)
        finally:
            self._suppress_activity = False

    def apply_state_snapshot(self, snap: dict) -> None:
        if snap.get("aiBackend"):
            self.set_ai_backend(str(snap["aiBackend"]))
        next_conv_id = str(snap.get("activeConversationId") or "")
        self._active_conv_id = next_conv_id
        self._sync_optimizer_session(next_conv_id)

        sessions = snap.get("sessions") or []
        self._render_session_pills(sessions)

        summary = str(snap.get("summary") or "等待你的下一条指令")
        src_mode = str(snap.get("suggestionSource") or "local")
        cache_reused = bool(snap.get("cacheReused", snap.get("cacheHit")))
        has_cache = bool(snap.get("hasCache"))
        if src_mode == "gemini":
            badge = "Gemini 账号缓存"
        elif src_mode == "codex":
            badge = "Codex 深度缓存"
        elif src_mode == "local_fallback":
            badge = "降级本地建议 · 可点重试"
        elif src_mode == "pending":
            badge = "执行中 · 完成后入队缓存"
        elif cache_reused:
            badge = "已缓存 · 切换不重问"
        elif has_cache:
            badge = "已生成并缓存"
        else:
            badge = "实时分析"
        title_prefix = f"[{snap.get('activeTitle')}] " if snap.get("activeTitle") and len(sessions) > 1 else ""
        items = [PromptSuggestion(**s) for s in (snap.get("suggestions") or [])]
        self.set_suggestions(f"{title_prefix}{summary}  ({badge})", items)

    def _session_icon_and_tip(self, sess: dict) -> tuple[str, str]:
        raw_title = str(sess.get("title") or sess.get("convId") or "任务")
        st = str(sess.get("state") or "idle")
        unread = bool(sess.get("unreadDone"))
        cached = bool(sess.get("cached"))
        if st in {"think", "tool", "wait"}:
            return "🔵", f"{raw_title}（运行中）"
        if unread:
            return "🟢", f"{raw_title}（新完成未读）"
        if st == "error":
            return "🔴", f"{raw_title}（异常）"
        if cached:
            return "✦", f"{raw_title}（已缓存）"
        return "○", f"{raw_title}（待机）"

    def _render_session_pills(self, sessions: list[dict]) -> None:
        while self.sessions_bar_layout.count():
            it = self.sessions_bar_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._session_buttons.clear()

        if not sessions:
            self.sessions_bar.setVisible(False)
            return

        self.sessions_bar.setVisible(True)
        visible_sessions = sessions[:3]
        overflow_sessions = sessions[3:]
        for sess in visible_sessions:
            cid = str(sess.get("convId") or "")
            raw_title = str(sess.get("title") or cid[:6] or "任务")
            short = raw_title[:8] + ("…" if len(raw_title) > 8 else "")
            unread = bool(sess.get("unreadDone"))
            is_active = bool(sess.get("isActive"))
            icon, tip_line = self._session_icon_and_tip(sess)

            btn = QPushButton(f"{icon} {short}")
            btn.setObjectName("sessionPill")
            btn.setCheckable(True)
            btn.setChecked(is_active)
            btn.setProperty("unread", "true" if unread else "false")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"{tip_line}\n点击切换该任务的建议（已缓存不会重复询问）")
            btn.clicked.connect(lambda _chk=False, target=cid: self.select_session.emit(target))
            self._session_buttons[cid] = btn
            self.sessions_bar_layout.addWidget(btn)

        if overflow_sessions:
            more_btn = QPushButton(f"▾ +{len(overflow_sessions)}")
            more_btn.setObjectName("sessionPill")
            more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            more_btn.setToolTip("查看并切换其余并发任务")
            menu = QMenu(more_btn)
            for sess in overflow_sessions:
                cid = str(sess.get("convId") or "")
                icon, tip_line = self._session_icon_and_tip(sess)
                act = menu.addAction(f"{icon} {tip_line}")
                act.triggered.connect(lambda _chk=False, target=cid: self.select_session.emit(target))
            more_btn.setMenu(menu)
            self.sessions_bar_layout.addWidget(more_btn)
        self.sessions_bar_layout.addStretch(1)

    def _ai_name(self) -> str:
        if self._ai_backend == "codex":
            return "Codex"
        if self._ai_backend == "local":
            return "本地规则"
        return "Gemini"

    def set_ai_backend(self, backend: str) -> None:
        normalized = (backend or "gemini").strip().lower()
        if normalized not in {"gemini", "codex", "local"}:
            normalized = "gemini"
        self._ai_backend = normalized
        self._sync_codex_suggest_button()
        if self._opt_inflight_seq is None:
            self.opt_codex_btn.setText(self._optimize_btn_label(False))

    def _suggest_btn_label(self, in_flight: bool) -> str:
        name = self._ai_name()
        if self._ai_backend == "local":
            return "刷新中…" if in_flight else "⚡ 深度刷新本地建议"
        return f"{name} 思考中…" if in_flight else f"✨ {name} 深度建议"

    def _optimize_btn_label(self, in_flight: bool) -> str:
        name = self._ai_name()
        if self._ai_backend == "local":
            return "结构化中…" if in_flight else "⚡ 深度结构化"
        return f"{name} 润色中…" if in_flight else f"✨ {name} 深度润色"

    def _sync_codex_suggest_button(self) -> None:
        in_flight = self._active_conv_id in self._codex_inflight_convs
        self.refresh_codex_btn.setEnabled(not in_flight)
        self.refresh_codex_btn.setText(self._suggest_btn_label(in_flight))

    def mark_codex_suggest_finished(self, conv_id: str, res: dict) -> None:
        self._codex_inflight_convs.discard(conv_id)
        self._sync_codex_suggest_button()
        src = str(res.get("source") or "")
        src_name = "Codex" if src == "codex" else ("Gemini" if src == "gemini" else self._ai_name())
        if res.get("stale"):
            self.status_lbl.setText(f"⚠ 任务已更新，原 {src_name} 深度请求已自动作废")
        elif src == "local_fallback":
            self.status_lbl.setText("⚠ 未检测到已登录 Gemini/Codex CLI，已降级本地建议（可运行 gemini 登录账号）")
        elif res.get("cacheReused"):
            self.status_lbl.setText(f"✦ 命中 {src_name} 深度缓存（任务未更新，未重复询问）")
        else:
            self.status_lbl.setText(f"✦ 已生成并缓存 {src_name} 深度建议")

    def set_suggestions(self, summary: str, suggestions: list[PromptSuggestion]) -> None:
        self.summary_lbl.setText(f"✦ {summary}")
        while self.cards_container.count():
            item = self.cards_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for sugg in suggestions[:3]:
            card = SuggestionCard(sugg, self)
            card.clicked.connect(self._on_card_clicked)
            card.edit_requested.connect(self._load_into_optimizer)
            self.cards_container.addWidget(card)
        self._sync_codex_suggest_button()
        self.adjustSize()
        if self.isVisible() and self._last_pet_rect is not None:
            self.position_near_rect(self._last_pet_rect)

    def set_optimized_result(self, text: str, conv_id: str = "", req_seq: int = 0) -> None:
        target_conv = conv_id or self._current_opt_conv_id
        draft = self._opt_drafts.get(target_conv, (self.raw_input.toPlainText(), ""))[0]
        if target_conv == self._current_opt_conv_id:
            draft = self.raw_input.toPlainText()
        self._opt_drafts[target_conv] = (draft, text)

        if self._opt_inflight_seq is None or req_seq == self._opt_inflight_seq:
            self._opt_inflight_seq = None
            self.opt_codex_btn.setEnabled(True)
            self.opt_codex_btn.setText(self._optimize_btn_label(False))

        if target_conv == self._current_opt_conv_id and (req_seq == 0 or req_seq == self._opt_req_seq):
            self.opt_output.setPlainText(text)
            self.status_lbl.setText("✦ 润色完成，点击下方按钮一键复制")

    def set_status_text(self, msg: str) -> None:
        self.status_lbl.setText(msg)

    def _on_card_clicked(self, prompt: str) -> None:
        self.copy_prompt.emit(prompt)
        self.status_lbl.setText("✓ 已复制提示词！切回 Antigravity 按 Ctrl+V 即可")

    def _load_into_optimizer(self, prompt: str) -> None:
        self._suppress_activity = True
        try:
            self.raw_input.setPlainText(prompt)
            self.opt_output.setPlainText(prompt)
        finally:
            self._suppress_activity = False
        self._opt_drafts[self._current_opt_conv_id] = (prompt, prompt)
        self.switch_tab(1)
        self.raw_input.setFocus()

    def _on_codex_suggest(self) -> None:
        self._codex_inflight_convs.add(self._active_conv_id)
        self._sync_codex_suggest_button()
        if self._ai_backend == "local":
            self.status_lbl.setText("正在使用本地规则生成下一步建议…")
        elif self._ai_backend == "codex":
            self.status_lbl.setText("正在检查缓存 / 调用本机 Codex CLI 生成深度建议…")
        else:
            self.status_lbl.setText("正在检查缓存 / 调用 Gemini CLI（账号额度）生成深度建议…")
        self.refresh_suggestions.emit("ai", self._active_conv_id, False)

    def _trigger_optimize(self, mode: str) -> None:
        raw = self.raw_input.toPlainText().strip()
        if not raw:
            self.status_lbl.setText("先在上方输入一句你想说的话吧~")
            return
        self._opt_req_seq += 1
        req_seq = self._opt_req_seq
        self._opt_drafts[self._current_opt_conv_id] = (raw, self.opt_output.toPlainText())
        if mode in {"ai", "gemini", "codex"}:
            self._opt_inflight_seq = req_seq
            self.opt_codex_btn.setEnabled(False)
            self.opt_codex_btn.setText(self._optimize_btn_label(True))
            if self._ai_backend == "codex" or mode == "codex":
                self.status_lbl.setText("正在调用本机 Codex CLI 润色提示词…")
            elif self._ai_backend == "local":
                self.status_lbl.setText("正在使用本地规则润色提示词…")
            else:
                self.status_lbl.setText("正在调用 Gemini CLI（账号额度）润色提示词…")
        self.optimize_prompt.emit(raw, mode, self._current_opt_conv_id, req_seq)

    def _copy_optimized_output(self) -> None:
        text = self.opt_output.toPlainText().strip()
        if not text:
            text = self.raw_input.toPlainText().strip()
        if not text:
            self.status_lbl.setText("还没有可复制的内容哦")
            return
        self.copy_prompt.emit(text)
        self.status_lbl.setText("✓ 润色提示词已复制到剪贴板！")

    def position_near_rect(self, pet_rect: QRect) -> None:
        """Place popup neatly above or beside the pet window, clamped to screen."""
        self._last_pet_rect = QRect(pet_rect)
        self.adjustSize()
        screen = QGuiApplication.screenAt(pet_rect.center()) or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        bw, bh = self.width(), self.height()

        x = pet_rect.center().x() - bw // 2
        y = pet_rect.top() - bh - 6
        if y < avail.top() + 8:
            # Try placing to the left or right of the pet
            y = max(avail.top() + 8, min(avail.bottom() - bh - 8, pet_rect.bottom() - bh))
            if pet_rect.left() - bw - 8 >= avail.left():
                x = pet_rect.left() - bw - 8
            else:
                x = min(avail.right() - bw - 8, pet_rect.right() + 8)
        x = max(avail.left() + 8, min(avail.right() - bw - 8, x))
        y = max(avail.top() + 8, min(avail.bottom() - bh - 8, y))
        self.move(QPoint(x, y))
