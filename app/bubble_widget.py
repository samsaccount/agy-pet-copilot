"""Frameless frosted-glass popup bubble for Next-Prompt Suggestions & Prompt Optimizer."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.prompt_engine import PromptSuggestion


class SuggestionCard(QFrame):
    """Clickable prompt suggestion card with copy + edit actions."""

    clicked = Signal(str)
    edit_requested = Signal(str)

    def __init__(self, item: PromptSuggestion, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._prompt = item.prompt
        self.setObjectName("suggestionCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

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

        preview = item.prompt.replace("\n", " ")
        if len(preview) > 54:
            preview = preview[:54] + "…"
        sub_lbl = QLabel(preview)
        sub_lbl.setObjectName("cardPreview")
        sub_lbl.setWordWrap(True)

        text_col.addLayout(top_row)
        text_col.addWidget(sub_lbl)
        layout.addLayout(text_col, 1)

        edit_btn = QPushButton("润色")
        edit_btn.setObjectName("cardEditBtn")
        edit_btn.setToolTip("载入到提示词润色器继续微调")
        edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        edit_btn.clicked.connect(lambda: self.edit_requested.emit(self._prompt))
        layout.addWidget(edit_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._prompt)
        super().mouseReleaseEvent(event)


class BubblePopup(QWidget):
    """Floating dark-glass bubble for prompt suggestions and prompt refinement."""

    copy_prompt = Signal(str)
    refresh_suggestions = Signal(str)  # mode: "local" | "codex"
    optimize_prompt = Signal(str, str)  # raw_text, mode: "local" | "codex"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(356)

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

        close_btn = QPushButton("✕")
        close_btn.setObjectName("closeBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setToolTip("收起气泡")
        close_btn.clicked.connect(self.hide)

        head.addWidget(self.tab_suggest_btn)
        head.addWidget(self.tab_opt_btn)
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
        self.refresh_local_btn.clicked.connect(lambda: self.refresh_suggestions.emit("local"))

        self.refresh_codex_btn = QPushButton("✨ GPT 深度建议")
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
        po_lay.addWidget(self.raw_input)

        o_btns = QHBoxLayout()
        o_btns.setSpacing(6)
        self.opt_local_btn = QPushButton("⚡ 快速结构化")
        self.opt_local_btn.setObjectName("actionBtn")
        self.opt_local_btn.clicked.connect(lambda: self._trigger_optimize("local"))

        self.opt_codex_btn = QPushButton("✨ GPT 深度润色")
        self.opt_codex_btn.setObjectName("primaryBtn")
        self.opt_codex_btn.clicked.connect(lambda: self._trigger_optimize("codex"))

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

    def switch_tab(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self.tab_suggest_btn.setChecked(idx == 0)
        self.tab_opt_btn.setChecked(idx == 1)
        self.adjustSize()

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
        self.refresh_codex_btn.setEnabled(True)
        self.refresh_codex_btn.setText("✨ GPT 深度建议")
        self.adjustSize()

    def set_optimized_result(self, text: str) -> None:
        self.opt_output.setPlainText(text)
        self.opt_codex_btn.setEnabled(True)
        self.opt_codex_btn.setText("✨ GPT 深度润色")
        self.status_lbl.setText("✦ 润色完成，点击下方按钮一键复制")

    def set_status_text(self, msg: str) -> None:
        self.status_lbl.setText(msg)

    def _on_card_clicked(self, prompt: str) -> None:
        self.copy_prompt.emit(prompt)
        self.status_lbl.setText("✓ 已复制提示词！切回 Antigravity 按 Ctrl+V 即可")

    def _load_into_optimizer(self, prompt: str) -> None:
        self.raw_input.setPlainText(prompt)
        self.opt_output.setPlainText(prompt)
        self.switch_tab(1)
        self.raw_input.setFocus()

    def _on_codex_suggest(self) -> None:
        self.refresh_codex_btn.setEnabled(False)
        self.refresh_codex_btn.setText("GPT 思考中…")
        self.status_lbl.setText("正在调用本机 Codex CLI 生成深度建议…")
        self.refresh_suggestions.emit("codex")

    def _trigger_optimize(self, mode: str) -> None:
        raw = self.raw_input.toPlainText().strip()
        if not raw:
            self.status_lbl.setText("先在上方输入一句你想说的话吧~")
            return
        if mode == "codex":
            self.opt_codex_btn.setEnabled(False)
            self.opt_codex_btn.setText("GPT 润色中…")
            self.status_lbl.setText("正在调用本机 Codex CLI 润色提示词…")
        self.optimize_prompt.emit(raw, mode)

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
