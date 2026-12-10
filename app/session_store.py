"""Multi-session task pool & versioned suggestion cache queue."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from app.config import DEFAULT_DATA_DIR
from app.prompt_engine import (
    PromptSuggestion,
    generate_ai_suggestions_with_status,
    generate_local_suggestions,
)
from app.transcript_watcher import TaskContext

DEFAULT_CACHE_PATH = DEFAULT_DATA_DIR / "session_cache.json"
ACTIVE_STATES = {"think", "tool", "wait"}
DONE_STATES = {"success", "error"}
AI_MODES = {"ai", "gemini", "codex"}
AI_SUCCESS_SOURCES = {"gemini", "codex"}


@dataclass
class TaskSession:
    """Tracked state for one Antigravity conversation."""

    conv_id: str
    title: str
    work_state: str
    context: TaskContext
    step_version: str = ""
    turn_id: str = ""
    turn_seq: int = 0
    last_completed_sig: str = ""
    updated_at: float = 0.0
    last_input_at: float = 0.0
    unread_done: bool = False


@dataclass
class CachedSuggestionEntry:
    """Cached prompt suggestions bound to a specific conversation + step_version."""

    conv_id: str
    step_version: str
    turn_id: str
    summary: str
    suggestions: list[PromptSuggestion]
    source_mode: str = "local"  # "local" | "gemini" | "codex" | "local_fallback"
    generated_at: float = 0.0


@dataclass
class _InflightEntry:
    event: threading.Event
    result: tuple[str, list[PromptSuggestion], str, bool, bool, bool] | None = None


def _derive_session_title(conv_id: str, ctx: TaskContext, fallback: str = "") -> str:
    raw = (ctx.last_user_input or "").strip()
    if raw:
        first_line = " ".join(raw.splitlines()[0].split())
        if first_line:
            return first_line[:24] + ("…" if len(first_line) > 24 else "")
    if ctx.touched_files:
        name = ctx.touched_files[0].replace("\\", "/").split("/")[-1]
        if name:
            return name[:24]
    if fallback:
        return fallback
    return f"任务 {conv_id[:6]}" if conv_id else "当前任务"


def _input_digest(text: str) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha1(cleaned[:300].encode("utf-8")).hexdigest()[:10]


class SessionQueueManager:
    """Thread-safe multi-conversation store with pop-on-update suggestion cache."""

    MAX_SESSIONS = 20
    FOCUS_LOCK_SEC = 15.0

    def __init__(
        self,
        cache_path: Path | None = DEFAULT_CACHE_PATH,
        local_generator: Callable[[TaskContext], tuple[str, list[PromptSuggestion]]] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.cache_path = cache_path
        self._local_generator = local_generator or generate_local_suggestions
        self.sessions: OrderedDict[str, TaskSession] = OrderedDict()
        self.suggestion_cache: OrderedDict[str, CachedSuggestionEntry] = OrderedDict()
        self._inflight: dict[tuple[str, str, str], _InflightEntry] = {}
        self.active_conv_id: str = ""
        self.active_input_at: float = 0.0
        self.user_pinned_at: float = 0.0
        self.snapshot_seq: int = 0
        self._load_persisted_cache()

    def _load_persisted_cache(self) -> None:
        if not self.cache_path or not self.cache_path.exists():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            for entry in raw.get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                conv_id = str(entry.get("conv_id") or "").strip()
                step_ver = str(entry.get("step_version") or "").strip()
                if not conv_id or not step_ver:
                    continue
                suggs: list[PromptSuggestion] = []
                for s in entry.get("suggestions") or []:
                    if isinstance(s, dict) and s.get("title") and s.get("prompt"):
                        suggs.append(
                            PromptSuggestion(
                                title=str(s["title"]),
                                tag=str(s.get("tag") or "建议"),
                                prompt=str(s["prompt"]),
                                reason=str(s.get("reason") or ""),
                                scene=str(s.get("scene") or ""),
                                source=str(s.get("source") or ""),
                            )
                        )
                if not suggs:
                    continue
                turn_id = str(entry.get("turn_id") or "")
                ctx = TaskContext(
                    conversation_id=conv_id,
                    last_user_input=str(entry.get("last_user_input") or ""),
                    touched_files=list(entry.get("touched_files") or []),
                    step_version=step_ver,
                    turn_id=turn_id,
                    updated_at=float(entry.get("generated_at") or 0.0),
                )
                title = str(entry.get("title") or "") or _derive_session_title(conv_id, ctx)
                self.sessions[conv_id] = TaskSession(
                    conv_id=conv_id,
                    title=title,
                    work_state="idle",
                    context=ctx,
                    step_version=step_ver,
                    turn_id=turn_id,
                    turn_seq=int(entry.get("turn_seq") or 0),
                    last_completed_sig=str(entry.get("last_completed_sig") or ""),
                    updated_at=float(entry.get("generated_at") or 0.0),
                )
                self.suggestion_cache[conv_id] = CachedSuggestionEntry(
                    conv_id=conv_id,
                    step_version=step_ver,
                    turn_id=turn_id,
                    summary=str(entry.get("summary") or title),
                    suggestions=suggs,
                    source_mode=str(entry.get("source_mode") or "local"),
                    generated_at=float(entry.get("generated_at") or 0.0),
                )
            self._evict_overflow_locked()
        except Exception:
            pass

    def _save_persisted_cache_locked(self) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            entries = []
            for conv_id, cached in self.suggestion_cache.items():
                sess = self.sessions.get(conv_id)
                entries.append(
                    {
                        "conv_id": conv_id,
                        "title": sess.title if sess else "",
                        "step_version": cached.step_version,
                        "turn_id": cached.turn_id,
                        "turn_seq": sess.turn_seq if sess else 0,
                        "last_completed_sig": sess.last_completed_sig if sess else "",
                        "summary": cached.summary,
                        "source_mode": cached.source_mode,
                        "generated_at": cached.generated_at,
                        "last_user_input": sess.context.last_user_input if sess else "",
                        "touched_files": sess.context.touched_files if sess else [],
                        "suggestions": [asdict(s) for s in cached.suggestions],
                    }
                )
            payload = {"version": 2, "entries": entries}
            tmp_path = self.cache_path.with_name(f"{self.cache_path.name}.{os.getpid()}.tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.cache_path)
        except Exception:
            pass

    def _evict_overflow_locked(self) -> bool:
        evicted = False
        while len(self.sessions) > self.MAX_SESSIONS:
            victim_id = next(iter(self.sessions))
            if victim_id == self.active_conv_id and len(self.sessions) > 1:
                self.sessions.move_to_end(victim_id)
                victim_id = next(iter(self.sessions))
            self.sessions.pop(victim_id, None)
            if self.suggestion_cache.pop(victim_id, None) is not None:
                evicted = True
        return evicted

    def _effective_version_locked(self, session: TaskSession, incoming_ver: str) -> str:
        if incoming_ver:
            return incoming_ver
        in_tag = _input_digest(session.context.last_user_input)
        return f"turn:{session.turn_seq}:{in_tag}:{session.work_state}"

    def _merge_context_locked(self, old: TaskContext, new: TaskContext) -> TaskContext:
        if not new.last_user_input and old.last_user_input:
            new.last_user_input = old.last_user_input
        if not new.turn_id and old.turn_id:
            new.turn_id = old.turn_id
        if not new.recent_tools and old.recent_tools and new.work_state in DONE_STATES:
            new.recent_tools = list(old.recent_tools)
        if not new.touched_files and old.touched_files and new.work_state in DONE_STATES:
            new.touched_files = list(old.touched_files)
        return new

    def touch_user_activity(self) -> None:
        """Extend focus lock while the user is actively interacting inside the bubble."""
        with self._lock:
            self.user_pinned_at = time.time()

    def on_task_event(
        self,
        next_state: str,
        ctx: TaskContext,
        is_fresh_completion: bool = False,
        source: str = "watcher",
        generator_fn: Callable[[TaskContext], tuple[str, list[PromptSuggestion]]] | None = None,
    ) -> dict:
        """Update per-conversation session, pop stale cache on real updates, and guard focus."""
        gen = generator_fn or generate_local_suggestions
        now = time.time()
        conv_id = (ctx.conversation_id or "").strip() or "default"
        ctx.conversation_id = conv_id
        ctx.work_state = next_state

        with self._lock:
            existing = self.sessions.get(conv_id)
            prev_input_digest = _input_digest(existing.context.last_user_input) if existing else ""
            incoming_input_digest = _input_digest(ctx.last_user_input)
            is_new_turn_signal = False

            if existing is None:
                is_new_turn_signal = next_state in ACTIVE_STATES or is_fresh_completion
                session = TaskSession(
                    conv_id=conv_id,
                    title=_derive_session_title(conv_id, ctx),
                    work_state=next_state,
                    context=ctx,
                    step_version=ctx.step_version,
                    turn_id=ctx.turn_id,
                    turn_seq=1 if is_new_turn_signal else 0,
                    updated_at=now,
                    last_input_at=now if (next_state == "think" and (source == "hook" or ctx.is_user_input)) else 0.0,
                )
                self.sessions[conv_id] = session
            else:
                prev_state = existing.work_state
                prev_turn_id = existing.turn_id
                ctx = self._merge_context_locked(existing.context, ctx)

                # Detect a genuine new turn even if PreInvocation was missed (e.g. different user input / turn_id)
                input_changed = bool(incoming_input_digest and prev_input_digest and incoming_input_digest != prev_input_digest)
                turn_id_changed = bool(ctx.turn_id and prev_turn_id and ctx.turn_id != prev_turn_id)
                hook_pre = source == "hook" and next_state == "think"
                watcher_new_user = ctx.is_user_input and (turn_id_changed or input_changed or prev_state not in ACTIVE_STATES)

                if hook_pre or watcher_new_user or (next_state in DONE_STATES and (input_changed or turn_id_changed)):
                    existing.turn_seq += 1
                    is_new_turn_signal = True
                if hook_pre or watcher_new_user:
                    existing.last_input_at = now

                if ctx.turn_id:
                    existing.turn_id = ctx.turn_id
                existing.work_state = next_state
                existing.context = ctx
                existing.title = _derive_session_title(conv_id, ctx, fallback=existing.title)
                existing.updated_at = now
                session = existing
                self.sessions.move_to_end(conv_id)

            incoming_ver = (ctx.step_version or "").strip()
            cached = self.suggestion_cache.get(conv_id)
            popped_cache = False
            cache_dirty = False
            reused_cache = False

            # Pop-on-Update rule:
            # Invalidate ONLY on confirmed new turn or changed step_version (not duplicate/startup re-scans).
            if next_state in ACTIVE_STATES:
                target_ver = incoming_ver or f"turn:{session.turn_seq}:active"
                ver_changed = bool(target_ver and session.step_version and target_ver != session.step_version)
                if cached is not None and (is_new_turn_signal or ver_changed):
                    self.suggestion_cache.pop(conv_id, None)
                    cached = None
                    popped_cache = True
                    cache_dirty = True
                session.step_version = target_ver
                session.unread_done = False
            elif next_state in DONE_STATES:
                effective_ver = self._effective_version_locked(session, incoming_ver)
                # Reconcile synthetic Stop cache (e.g. turn:1:...) when watcher later reports real step_version for same turn
                if (
                    cached is not None
                    and incoming_ver
                    and cached.step_version.startswith("turn:")
                    and not is_new_turn_signal
                    and (not cached.turn_id or not session.turn_id or cached.turn_id == session.turn_id)
                ):
                    cached.step_version = effective_ver
                    cached.turn_id = session.turn_id
                    cache_dirty = True
                elif cached is not None and cached.step_version != effective_ver:
                    self.suggestion_cache.pop(conv_id, None)
                    cached = None
                    popped_cache = True
                    cache_dirty = True
                session.step_version = effective_ver
            else:
                # idle: reconcile turn-versioned cache if same turn; pop only if genuinely newer version
                if incoming_ver and cached is not None and cached.step_version != incoming_ver:
                    if (
                        cached.step_version.startswith("turn:")
                        and not is_new_turn_signal
                        and (not cached.turn_id or not session.turn_id or cached.turn_id == session.turn_id)
                    ):
                        cached.step_version = incoming_ver
                        cached.turn_id = session.turn_id
                        cache_dirty = True
                    else:
                        self.suggestion_cache.pop(conv_id, None)
                        cached = None
                        popped_cache = True
                        cache_dirty = True
                if incoming_ver:
                    session.step_version = incoming_ver

            # Focus policy (Anti-Focus-Stealing):
            focus_switched = False
            should_auto_pop = False

            if (source == "hook" and next_state == "think") or ctx.is_user_input or not self.active_conv_id:
                if self.active_conv_id != conv_id:
                    focus_switched = True
                self.active_conv_id = conv_id
                self.active_input_at = now
                session.unread_done = False

            # Deduplicate repeated fresh completion notifications for the same completed step
            completion_sig = f"{session.turn_seq}:{session.step_version}:{next_state}"
            emit_fresh = False
            if next_state in DONE_STATES:
                if is_fresh_completion and completion_sig != session.last_completed_sig:
                    session.last_completed_sig = completion_sig
                    emit_fresh = True

                recent_other_active = (
                    self.active_conv_id != conv_id
                    and (
                        (now - self.active_input_at < self.FOCUS_LOCK_SEC)
                        or (now - self.user_pinned_at < self.FOCUS_LOCK_SEC)
                        or (
                            self.sessions.get(self.active_conv_id) is not None
                            and self.sessions[self.active_conv_id].work_state in ACTIVE_STATES
                        )
                    )
                )
                if recent_other_active:
                    if emit_fresh:
                        session.unread_done = True
                    should_auto_pop = False
                else:
                    if self.active_conv_id != conv_id:
                        self.active_conv_id = conv_id
                        focus_switched = True
                    session.unread_done = False
                    should_auto_pop = emit_fresh

                if cached is not None:
                    reused_cache = True
                else:
                    summary, suggs = gen(ctx)
                    cached = CachedSuggestionEntry(
                        conv_id=conv_id,
                        step_version=session.step_version,
                        turn_id=session.turn_id,
                        summary=summary,
                        suggestions=suggs,
                        source_mode="local",
                        generated_at=now,
                    )
                    self.suggestion_cache[conv_id] = cached
                    self.suggestion_cache.move_to_end(conv_id)
                    cache_dirty = True

            if self._evict_overflow_locked():
                cache_dirty = True
            if cache_dirty:
                self._save_persisted_cache_locked()

            snap = self.get_active_snapshot_locked(cache_reused=reused_cache)
            return {
                "conv_id": conv_id,
                "state": next_state,
                "popped_cache": popped_cache,
                "cache_hit": reused_cache,
                "cache_reused": reused_cache,
                "emit_fresh": emit_fresh,
                "focus_switched": focus_switched,
                "should_auto_pop": should_auto_pop,
                "snapshot": snap,
            }

    def select_session(
        self,
        conv_id: str,
        generator_fn: Callable[[TaskContext], tuple[str, list[PromptSuggestion]]] | None = None,
    ) -> dict:
        """Switch active task view; returns cached suggestions immediately with zero re-querying."""
        target_id = (conv_id or "").strip()
        with self._lock:
            if not target_id or target_id not in self.sessions:
                snap = self.get_active_snapshot_locked(cache_reused=False)
                snap["found"] = False
                return snap

            self.active_conv_id = target_id
            self.user_pinned_at = time.time()
            sess = self.sessions[target_id]
            sess.unread_done = False

            cached = self.suggestion_cache.get(target_id)
            if cached is not None:
                self.suggestion_cache.move_to_end(target_id)
                snap = self.get_active_snapshot_locked(cache_reused=True)
                snap["found"] = True
                return snap

            # Never generated for this session yet -> compute once and cache
            gen = generator_fn or generate_local_suggestions
            eff_ver = self._effective_version_locked(sess, sess.step_version)
            sess.step_version = eff_ver
            summary, suggs = gen(sess.context)
            self.suggestion_cache[target_id] = CachedSuggestionEntry(
                conv_id=target_id,
                step_version=eff_ver,
                turn_id=sess.turn_id,
                summary=summary,
                suggestions=suggs,
                source_mode="local",
                generated_at=time.time(),
            )
            self._save_persisted_cache_locked()
            snap = self.get_active_snapshot_locked(cache_reused=False)
            snap["found"] = True
            return snap

    def get_or_compute_suggestions(
        self,
        conv_id: str | None = None,
        mode: str = "local",
        force: bool = False,
        local_fn: Callable[[TaskContext], tuple[str, list[PromptSuggestion]]] | None = None,
        codex_fn: Callable[[TaskContext], tuple[str, list[PromptSuggestion]] | tuple[str, list[PromptSuggestion], str]] | None = None,
    ) -> tuple[str, list[PromptSuggestion], str, bool, bool, bool]:
        """Return (summary, suggestions, actual_source, cache_reused, found, stale)."""
        l_fn = local_fn or generate_local_suggestions
        c_fn = codex_fn or generate_ai_suggestions_with_status

        inflight_key: tuple[str, str, str] | None = None
        leader_entry: _InflightEntry | None = None

        with self._lock:
            explicit = (conv_id or "").strip()
            if explicit and explicit not in self.sessions:
                return "", [], mode, False, False, False

            target_id = explicit or self.active_conv_id
            sess = self.sessions.get(target_id) if target_id else None
            if sess is None:
                # No active session yet -> snapshot empty context and compute outside lock
                ctx_snapshot = TaskContext()
                target_id = ""
                expected_ver = ""
                expected_turn = 0
                existing_inflight = None
            else:
                eff_ver = self._effective_version_locked(sess, sess.step_version)
                cached = self.suggestion_cache.get(target_id)
                cache_ok = (
                    not force
                    and cached is not None
                    and cached.step_version == eff_ver
                    and (
                        mode == "local"
                        or (mode in {"ai", "gemini"} and cached.source_mode in AI_SUCCESS_SOURCES)
                        or (mode == "codex" and cached.source_mode == "codex")
                    )
                )
                if cache_ok and cached is not None:
                    self.suggestion_cache.move_to_end(target_id)
                    return cached.summary, list(cached.suggestions), cached.source_mode, True, True, False

                inflight_mode = "ai" if mode in {"ai", "gemini"} else mode
                inflight_key = (target_id, eff_ver, inflight_mode)
                existing_inflight = self._inflight.get(inflight_key)
                if existing_inflight is None:
                    leader_entry = _InflightEntry(event=threading.Event())
                    self._inflight[inflight_key] = leader_entry
                expected_ver = eff_ver
                expected_turn = sess.turn_seq
                ctx_snapshot = TaskContext(**asdict(sess.context))

        if existing_inflight is not None:
            existing_inflight.event.wait(timeout=65.0)
            if existing_inflight.result is not None:
                return existing_inflight.result

        try:
            actual_source = "local"
            if mode in AI_MODES:
                res = c_fn(ctx_snapshot)
                if len(res) == 3:
                    summary, suggs, actual_source = res  # type: ignore[misc]
                else:
                    summary, suggs = res  # type: ignore[misc]
                    actual_source = "codex" if mode == "codex" else "gemini"
            else:
                summary, suggs = l_fn(ctx_snapshot)

            if not target_id:
                return summary, list(suggs), actual_source, False, True, False

            with self._lock:
                cur_sess = self.sessions.get(target_id)
                if cur_sess is None:
                    out = (summary, list(suggs), actual_source, False, False, True)
                else:
                    cur_ver = self._effective_version_locked(cur_sess, cur_sess.step_version)
                    # Stale write guard: discard ONLY if task advanced turn or changed step_version while computing
                    if cur_ver != expected_ver or cur_sess.turn_seq != expected_turn:
                        out = (summary, list(suggs), actual_source, False, True, True)
                    else:
                        cur_sess.step_version = expected_ver
                        self.suggestion_cache[target_id] = CachedSuggestionEntry(
                            conv_id=target_id,
                            step_version=expected_ver,
                            turn_id=cur_sess.turn_id,
                            summary=summary,
                            suggestions=list(suggs),
                            source_mode=actual_source,
                            generated_at=time.time(),
                        )
                        self.suggestion_cache.move_to_end(target_id)
                        self._evict_overflow_locked()
                        self._save_persisted_cache_locked()
                        out = (summary, list(suggs), actual_source, False, True, False)
        except Exception:
            fb_summary, fb_suggs = l_fn(ctx_snapshot)
            out = (fb_summary, list(fb_suggs), "local_fallback", False, True, False)

        if leader_entry is not None and inflight_key is not None:
            with self._lock:
                if self._inflight.get(inflight_key) is leader_entry:
                    self._inflight.pop(inflight_key, None)
            leader_entry.result = out
            leader_entry.event.set()
        return out

    def get_context(self, conv_id: str | None = None) -> TaskContext:
        with self._lock:
            target = (conv_id or "").strip() or self.active_conv_id
            sess = self.sessions.get(target)
            return sess.context if sess else TaskContext()

    def list_session_pills(self, limit: int | None = None) -> list[dict]:
        with self._lock:
            items = list(self.sessions.values())
            items.sort(
                key=lambda s: (
                    1 if s.conv_id == self.active_conv_id else 0,
                    1 if s.unread_done else 0,
                    s.updated_at,
                ),
                reverse=True,
            )
            sliced = items if limit is None else items[:limit]
            pills = []
            for s in sliced:
                cached = self.suggestion_cache.get(s.conv_id)
                pills.append(
                    {
                        "convId": s.conv_id,
                        "title": s.title,
                        "state": s.work_state,
                        "unreadDone": s.unread_done,
                        "cached": cached is not None,
                        "cacheMode": cached.source_mode if cached else "",
                        "stepVersion": s.step_version,
                        "isActive": s.conv_id == self.active_conv_id,
                        "updatedAt": s.updated_at,
                    }
                )
            return pills

    def get_active_snapshot_locked(self, cache_reused: bool = False) -> dict:
        self.snapshot_seq += 1
        sess = self.sessions.get(self.active_conv_id)
        if sess is None and self.sessions:
            self.active_conv_id = next(reversed(self.sessions))
            sess = self.sessions[self.active_conv_id]

        if sess is None:
            summary, suggs = self._local_generator(TaskContext())
            return {
                "snapshotSeq": self.snapshot_seq,
                "state": "idle",
                "activeConversationId": "",
                "activeTitle": "",
                "activeStepVersion": "",
                "summary": summary,
                "suggestions": [asdict(s) for s in suggs],
                "suggestionSource": "local",
                "hasCache": False,
                "cacheReused": False,
                "cacheHit": False,
                "context": {
                    "conversationId": "",
                    "lastUserInput": "",
                    "recentTools": [],
                    "touchedFiles": [],
                },
                "sessions": [],
            }

        cached = self.suggestion_cache.get(sess.conv_id)
        if cached is not None:
            summary = cached.summary
            suggs = cached.suggestions
            src_mode = cached.source_mode
            has_cache = True
        elif sess.work_state in ACTIVE_STATES:
            summary = f"「{sess.title}」执行中，完成后自动生成并缓存建议"
            suggs = []
            src_mode = "pending"
            has_cache = False
        else:
            summary, suggs = self._local_generator(sess.context)
            src_mode = "local"
            has_cache = False

        return {
            "snapshotSeq": self.snapshot_seq,
            "state": sess.work_state,
            "activeConversationId": sess.conv_id,
            "activeTitle": sess.title,
            "activeStepVersion": sess.step_version,
            "summary": summary,
            "suggestions": [asdict(s) for s in suggs],
            "suggestionSource": src_mode,
            "hasCache": has_cache,
            "cacheReused": cache_reused,
            "cacheHit": cache_reused,
            "context": {
                "conversationId": sess.conv_id,
                "lastUserInput": sess.context.last_user_input,
                "recentTools": list(sess.context.recent_tools),
                "touchedFiles": list(sess.context.touched_files),
            },
            "sessions": self.list_session_pills(limit=None),
        }

    def get_active_snapshot(self) -> dict:
        with self._lock:
            return self.get_active_snapshot_locked(cache_reused=False)
