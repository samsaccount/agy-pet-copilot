"""Tail-watcher for multiple concurrent Antigravity transcript.jsonl files."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.config import DEFAULT_BRAIN_DIR

VALID_WORK_STATES = {"idle", "think", "tool", "wait", "success", "error"}

_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\][^\s\"'<>|`]+?\.[A-Za-z0-9]{1,8}|[a-zA-Z0-9_.-]+[/\\][^\s\"'<>|`]+?\.[A-Za-z0-9]{1,8})"
)


@dataclass
class TaskContext:
    """Snapshot of one Antigravity conversation state and context."""

    conversation_id: str = ""
    transcript_path: str = ""
    work_state: str = "idle"
    last_user_input: str = ""
    last_assistant_reply: str = ""
    recent_tools: list[str] = field(default_factory=list)
    touched_files: list[str] = field(default_factory=list)
    has_error: bool = False
    error_detail: str = ""
    termination_reason: str = ""
    completion_summary: str = ""
    step_version: str = ""
    turn_id: str = ""
    is_user_input: bool = False
    updated_at: float = 0.0


def _read_tail_entries(file_path: Path, max_bytes: int = 32768) -> list[dict]:
    """Read and parse complete JSON lines from the tail of a transcript file."""
    try:
        size = file_path.stat().st_size
        if size <= 0:
            return []
        read_len = min(size, max_bytes)
        with file_path.open("rb") as fh:
            if size > read_len:
                fh.seek(size - read_len)
            raw = fh.read(read_len)
        text = raw.decode("utf-8", errors="ignore")
        lines = text.splitlines()
        if size > read_len and lines:
            lines = lines[1:]
        entries: list[dict] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict):
                    entries.append(obj)
            except json.JSONDecodeError:
                continue
        return entries
    except OSError:
        return []


_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_WRAPPER_TAG_RE = re.compile(r"<(?:ADDITIONAL_METADATA|SYSTEM_MESSAGE)>.*?</(?:ADDITIONAL_METADATA|SYSTEM_MESSAGE)>", re.DOTALL)


def clean_user_input(raw: str) -> str:
    """Strip Antigravity XML envelope tags (<USER_REQUEST>, <ADDITIONAL_METADATA>, etc.)."""
    text = (raw or "").strip()
    if not text:
        return ""
    m = _USER_REQ_RE.search(text)
    if m:
        return m.group(1).strip()
    cleaned = _WRAPPER_TAG_RE.sub("", text).strip()
    return cleaned


def _extract_text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = [_extract_text(item) for item in value]
        return "\n".join(p for p in parts if p).strip()
    if isinstance(value, dict):
        for key in ("text", "content", "message", "userMessage"):
            if key in value:
                txt = _extract_text(value[key])
                if txt:
                    return txt
    return ""


def _extract_paths(text: str, limit: int = 6) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _PATH_RE.findall(text):
        cleaned = match.rstrip(".,;:)]}")
        norm = cleaned.replace("\\", "/")
        if norm not in seen and "system_generated" not in norm:
            seen.add(norm)
            found.append(cleaned)
            if len(found) >= limit:
                break
    return found


def _stable_entry_id(entry: dict) -> str:
    step_idx = entry.get("step_index", "")
    l_type = str(entry.get("type", ""))
    l_status = str(entry.get("status", ""))
    if step_idx != "" and step_idx is not None:
        return f"s{step_idx}:{l_type}:{l_status}"
    digest = hashlib.sha1(json.dumps(entry, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    return f"h{digest}:{l_type}:{l_status}"


def parse_transcript_context(
    file_path: Path,
    conversation_id: str = "",
    tail_bytes: int = 32768,
) -> tuple[TaskContext, str, bool]:
    """Parse transcript tail into TaskContext + (step_key, is_active_turn_entry)."""
    entries = _read_tail_entries(file_path, max_bytes=tail_bytes)
    ctx = TaskContext(
        conversation_id=conversation_id or infer_conv_id(file_path),
        transcript_path=str(file_path),
        updated_at=time.time(),
    )
    if not entries:
        return ctx, "", False

    # Slice from the last USER_INPUT so context stays focused on the current turn.
    last_user_idx = -1
    for idx, entry in enumerate(entries):
        if str(entry.get("type", "")) == "USER_INPUT":
            last_user_idx = idx
    turn_entries = entries[last_user_idx:] if last_user_idx >= 0 else entries[-10:]
    if last_user_idx >= 0:
        u_entry = entries[last_user_idx]
        u_step = u_entry.get("step_index")
        u_ts = str(u_entry.get("created_at") or "")
        u_clean = clean_user_input(_extract_text(u_entry.get("content") or u_entry.get("text") or ""))
        u_hash = hashlib.sha1(f"{u_ts}:{u_clean[:120]}".encode("utf-8")).hexdigest()[:10]
        ctx.turn_id = f"u{u_step}" if u_step is not None and u_step != "" else f"uh_{u_hash}"

    tools: list[str] = []
    files: list[str] = []
    for entry in turn_entries:
        etype = str(entry.get("type", ""))
        status = str(entry.get("status", ""))
        content = _extract_text(entry.get("content") or entry.get("text") or "")

        if etype == "USER_INPUT" and content:
            ctx.last_user_input = clean_user_input(content)[:600]
        elif etype == "PLANNER_RESPONSE":
            tcalls = entry.get("tool_calls")
            if isinstance(tcalls, list):
                for tc in tcalls:
                    if isinstance(tc, dict):
                        name = str(tc.get("name") or "").strip()
                        if name and name not in tools:
                            tools.append(name)
                        args_blob = json.dumps(tc.get("args", tc.get("arguments", "")), ensure_ascii=False)
                        for p in _extract_paths(args_blob):
                            if p not in files:
                                files.append(p)
            if content and not tcalls:
                ctx.last_assistant_reply = content[:800]
        elif etype == "GENERIC":
            if status in {"ERROR", "INVALID"}:
                ctx.has_error = True
                ctx.error_detail = content[:300]
            elif content:
                for p in _extract_paths(content):
                    if p not in files:
                        files.append(p)

    ctx.recent_tools = tools[-8:]
    ctx.touched_files = files[:6]

    last = entries[-1]
    l_type = str(last.get("type", ""))
    l_status = str(last.get("status", ""))
    l_calls = last.get("tool_calls") if isinstance(last.get("tool_calls"), list) else []
    stable_ver = _stable_entry_id(last)
    ctx.step_version = stable_ver
    step_key = f"{file_path}:{stable_ver}"

    if l_type == "USER_INPUT":
        ctx.work_state = "think"
        ctx.is_user_input = True
    elif l_type == "PLANNER_RESPONSE":
        has_ask = any("ask_question" in str(tc.get("name", "")) for tc in l_calls if isinstance(tc, dict))
        if has_ask:
            ctx.work_state = "wait"
        elif l_calls:
            ctx.work_state = "tool"
        elif l_status == "RUNNING":
            ctx.work_state = "think"
        elif l_status == "DONE":
            ctx.work_state = "success" if not ctx.has_error else "error"
            ctx.termination_reason = "NO_TOOL_CALL"
    elif l_type == "GENERIC":
        if l_status in {"ERROR", "INVALID"}:
            ctx.work_state = "error"
        elif l_status == "RUNNING":
            ctx.work_state = "tool"
        elif l_status == "DONE":
            ctx.work_state = "think"

    return ctx, step_key, l_type in {"USER_INPUT", "PLANNER_RESPONSE", "GENERIC"}


def infer_conv_id(file_path: Path) -> str:
    parts = file_path.parts
    if ".system_generated" in parts:
        idx = parts.index(".system_generated")
        if idx > 0:
            return parts[idx - 1]
    return file_path.parent.name


def scan_recent_transcripts(
    brain_dir: Path = DEFAULT_BRAIN_DIR,
    max_conversations: int = 12,
    max_age_sec: float = 3600.0,
) -> list[tuple[Path, float]]:
    """Return up to max_conversations recent transcript.jsonl files sorted newest first."""
    if not brain_dir.exists():
        return []
    now = time.time()
    found: list[tuple[Path, float]] = []
    try:
        for child in brain_dir.iterdir():
            if not child.is_dir():
                continue
            candidate = child / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                st = candidate.stat()
                if max_age_sec <= 0 or (now - st.st_mtime) <= max_age_sec:
                    found.append((candidate, st.st_mtime))
            except OSError:
                continue
    except OSError:
        return []
    found.sort(key=lambda item: item[1], reverse=True)
    return found[:max_conversations]


def find_latest_transcript(brain_dir: Path = DEFAULT_BRAIN_DIR) -> tuple[Path | None, float]:
    """Find the most recently modified Antigravity transcript.jsonl."""
    recent = scan_recent_transcripts(brain_dir, max_conversations=1, max_age_sec=0.0)
    return recent[0] if recent else (None, 0.0)


@dataclass
class _ConvTrack:
    conv_id: str
    last_step_key: str = ""
    last_step_version: str = ""
    last_state: str = "idle"
    was_active: bool = False
    last_hook_at: float = 0.0
    hook_epoch: int = 0
    last_ctx: TaskContext = field(default_factory=TaskContext)


class TranscriptWatcher:
    """Background daemon polling multiple concurrent Antigravity transcript.jsonl files."""

    def __init__(
        self,
        brain_dir: Path = DEFAULT_BRAIN_DIR,
        poll_interval_sec: float = 0.8,
        on_state_change: Callable[[str, TaskContext, bool], None] | None = None,
    ) -> None:
        self.brain_dir = brain_dir
        self.poll_interval_sec = poll_interval_sec
        self.on_state_change = on_state_change

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._tracks: dict[str, _ConvTrack] = {}

    @property
    def current_context(self) -> TaskContext:
        with self._lock:
            if not self._tracks:
                return TaskContext()
            newest = max(self._tracks.values(), key=lambda t: t.last_ctx.updated_at)
            return newest.last_ctx

    def mark_hook_event(self, work_state: str, ctx: TaskContext) -> None:
        """Record an authoritative hook event so polling yields briefly for this conversation only."""
        conv_id = (ctx.conversation_id or "").strip() or "default"
        with self._lock:
            tr = self._tracks.get(conv_id)
            if tr is None:
                tr = _ConvTrack(conv_id=conv_id)
                self._tracks[conv_id] = tr
            tr.last_hook_at = time.time()
            tr.hook_epoch += 1
            tr.last_state = work_state
            if ctx.step_version:
                tr.last_step_version = ctx.step_version
                if ctx.transcript_path:
                    tr.last_step_key = f"{ctx.transcript_path}:{ctx.step_version}"
            tr.last_ctx = ctx
            tr.was_active = work_state in {"think", "tool", "wait"}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="TranscriptWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def poll_once(self) -> None:
        now = time.time()
        recent = scan_recent_transcripts(self.brain_dir, max_conversations=12, max_age_sec=3600.0)
        for path, mtime in recent:
            conv_id = infer_conv_id(path)
            with self._lock:
                tr = self._tracks.get(conv_id)
                if tr is None:
                    tr = _ConvTrack(conv_id=conv_id)
                    self._tracks[conv_id] = tr
                if now - tr.last_hook_at < 3.0:
                    continue
                read_epoch = tr.hook_epoch

            age = now - mtime
            if age > 40.0:
                with self._lock:
                    if tr.hook_epoch != read_epoch:
                        continue
                    prev_state = tr.last_state
                    if prev_state == "idle" and tr.last_ctx.conversation_id:
                        continue
                ctx, step_key, _ = parse_transcript_context(path, conversation_id=conv_id)
                ctx.work_state = "idle"
                with self._lock:
                    if tr.hook_epoch != read_epoch:
                        continue
                    tr.last_step_key = step_key
                    tr.last_step_version = ctx.step_version
                    tr.was_active = False
                    changed = prev_state != "idle" or not tr.last_ctx.conversation_id
                    tr.last_state = "idle"
                    tr.last_ctx = ctx
                if changed and self.on_state_change:
                    self.on_state_change("idle", ctx, False)
                continue

            ctx, step_key, _ = parse_transcript_context(path, conversation_id=conv_id)
            with self._lock:
                if tr.hook_epoch != read_epoch:
                    continue
                is_new_step = bool(step_key and step_key != tr.last_step_key)
                tr.last_step_key = step_key
                was_active = tr.was_active

            if ctx.work_state in {"think", "tool", "wait"}:
                with self._lock:
                    if tr.hook_epoch != read_epoch:
                        continue
                    tr.was_active = True
                self._emit_if_changed(tr, ctx.work_state, ctx, is_fresh_completion=False, read_epoch=read_epoch)
            elif ctx.work_state in {"success", "error"}:
                if is_new_step and was_active and age < 20.0:
                    with self._lock:
                        if tr.hook_epoch != read_epoch:
                            continue
                        tr.was_active = False
                    self._emit_if_changed(tr, ctx.work_state, ctx, is_fresh_completion=True, read_epoch=read_epoch)
                elif age > 10.0:
                    self._emit_if_changed(tr, "idle", ctx, is_fresh_completion=False, read_epoch=read_epoch)
            elif age > 25.0:
                self._emit_if_changed(tr, "idle", ctx, is_fresh_completion=False, read_epoch=read_epoch)

    def _emit_if_changed(
        self,
        tr: _ConvTrack,
        state: str,
        ctx: TaskContext,
        is_fresh_completion: bool,
        read_epoch: int,
    ) -> None:
        ctx.work_state = state
        with self._lock:
            if tr.hook_epoch != read_epoch or (time.time() - tr.last_hook_at < 3.0):
                return
            prev_state = tr.last_state
            prev_ver = tr.last_step_version
            had_ctx = bool(tr.last_ctx.conversation_id)
            tr.last_state = state
            tr.last_step_version = ctx.step_version
            tr.last_ctx = ctx
            if not is_fresh_completion and had_ctx and state == prev_state and ctx.step_version == prev_ver:
                return
        if self.on_state_change:
            self.on_state_change(state, ctx, is_fresh_completion)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.poll_once()
            except Exception:
                pass
            self._stop_event.wait(self.poll_interval_sec)
