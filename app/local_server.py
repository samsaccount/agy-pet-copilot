"""Lightweight localhost HTTP server receiving Antigravity hooks & UI requests."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlparse

from app.config import APP_NAME, APP_VERSION, DEFAULT_HOST, DEFAULT_PORT
from app.prompt_engine import (
    PromptSuggestion,
    filter_builtin_prompts,
    generate_codex_suggestions,
    generate_local_suggestions,
    list_prompt_scenes,
    load_builtin_prompts,
    optimize_prompt_codex,
    optimize_prompt_local,
)
from app.transcript_watcher import TaskContext, clean_user_input, parse_transcript_context
from pathlib import Path


class PetStateHub:
    """Thread-safe shared state between HTTP endpoints, transcript watcher, and Qt UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.work_state = "idle"
        self.context = TaskContext()
        self.summary, self.suggestions = generate_local_suggestions(self.context)
        self.builtin_prompts = load_builtin_prompts()
        self.on_work_event: Callable[[str, str, list[PromptSuggestion], bool], None] | None = None
        self.on_show_request: Callable[[], None] | None = None

    def get_snapshot(self) -> dict:
        with self._lock:
            return {
                "ok": True,
                "app": APP_NAME,
                "version": APP_VERSION,
                "state": self.work_state,
                "summary": self.summary,
                "suggestions": [asdict(s) for s in self.suggestions],
                "context": {
                    "conversationId": self.context.conversation_id,
                    "lastUserInput": self.context.last_user_input,
                    "recentTools": self.context.recent_tools,
                    "touchedFiles": self.context.touched_files,
                },
            }

    def update_from_watcher(self, state: str, ctx: TaskContext, is_fresh_completion: bool) -> None:
        with self._lock:
            self.work_state = state
            self.context = ctx
            if is_fresh_completion or state in {"success", "error"}:
                self.summary, self.suggestions = generate_local_suggestions(ctx)
            summary = self.summary
            suggestions = list(self.suggestions)
            cb = self.on_work_event
        if cb:
            cb(state, summary, suggestions, is_fresh_completion)

    def handle_hook_payload(self, payload: dict) -> dict:
        hook_name = str(payload.get("hookEventName") or payload.get("event") or "").strip()
        transcript_raw = str(payload.get("transcriptPath") or "").strip()
        conv_id = str(payload.get("conversationId") or "").strip()
        last_input = clean_user_input(str(payload.get("lastUserInput") or ""))
        term_reason = str(payload.get("terminationReason") or "").strip()

        ctx = TaskContext(
            conversation_id=conv_id,
            transcript_path=transcript_raw,
            last_user_input=last_input[:600],
            termination_reason=term_reason,
            updated_at=time.time(),
        )

        if transcript_raw:
            tp = Path(transcript_raw)
            if tp.exists():
                parsed, _, _ = parse_transcript_context(tp, conversation_id=conv_id)
                if last_input and not parsed.last_user_input:
                    parsed.last_user_input = last_input[:600]
                parsed.termination_reason = term_reason
                ctx = parsed

        next_state = "idle"
        is_completion = False
        if hook_name == "PreInvocation":
            inv_num = int(payload.get("invocationNum", 0) or 0)
            if inv_num > 0:
                return {"accepted": True, "ignored": "followup_invocation"}
            next_state = "think"
        elif hook_name == "Stop":
            if term_reason in {"ERROR", "MAX_TOKEN_BUDGET_EXCEEDED"} or ctx.has_error:
                next_state = "error"
                ctx.has_error = True
                if payload.get("error"):
                    ctx.error_detail = str(payload["error"])[:300]
            else:
                next_state = "success"
            is_completion = True
        elif hook_name in {"PreToolUse", "PostToolUse"}:
            next_state = "tool"
        else:
            req_state = str(payload.get("state") or "idle")
            next_state = req_state if req_state in {"idle", "think", "tool", "wait", "success", "error"} else "idle"
            is_completion = next_state in {"success", "error"}

        ctx.work_state = next_state
        with self._lock:
            self.work_state = next_state
            self.context = ctx
            if is_completion:
                self.summary, self.suggestions = generate_local_suggestions(ctx)
            summary = self.summary
            suggestions = list(self.suggestions)
            cb = self.on_work_event

        if cb:
            cb(next_state, summary, suggestions, is_completion)
        return {"accepted": True, "state": next_state}

    def refresh_suggestions(self, mode: str = "local") -> tuple[str, list[PromptSuggestion]]:
        with self._lock:
            ctx = self.context
        if mode == "codex":
            summary, suggestions = generate_codex_suggestions(ctx)
        else:
            summary, suggestions = generate_local_suggestions(ctx)
        with self._lock:
            self.summary = summary
            self.suggestions = suggestions
        return summary, suggestions

    def optimize_prompt(self, text: str, mode: str = "local") -> str:
        with self._lock:
            ctx = self.context
        if mode == "codex":
            return optimize_prompt_codex(text, ctx)
        return optimize_prompt_local(text, ctx)


def create_http_server(
    hub: PetStateHub,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> ThreadingHTTPServer:
    """Create the localhost HTTP server bound to 127.0.0.1."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, code: int, data: dict) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 2_000_000:
                return {}
            raw = self.rfile.read(length)
            try:
                obj = json.loads(raw.decode("utf-8", errors="ignore"))
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                return {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if path in {"/health", "/api/state"}:
                self._send_json(200, hub.get_snapshot())
            elif path == "/api/prompts":
                qs = parse_qs(parsed.query)
                scene = (qs.get("scene") or ["全部"])[0]
                query = (qs.get("q") or [""])[0]
                filtered = filter_builtin_prompts(hub.builtin_prompts, scene=scene, query=query)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "count": len(filtered),
                        "scenes": list_prompt_scenes(hub.builtin_prompts),
                        "prompts": [asdict(item) for item in filtered],
                    },
                )
            else:
                self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            body = self._read_json()
            if path == "/api/hook-event":
                res = hub.handle_hook_payload(body)
                self._send_json(200, {"ok": True, **res})
            elif path == "/api/show":
                if hub.on_show_request:
                    hub.on_show_request()
                self._send_json(200, {"ok": True})
            elif path == "/api/suggest":
                mode = str(body.get("mode") or "local")
                summary, items = hub.refresh_suggestions(mode=mode)
                self._send_json(200, {"ok": True, "summary": summary, "suggestions": [asdict(s) for s in items]})
            elif path == "/api/optimize":
                text = str(body.get("text") or "")
                mode = str(body.get("mode") or "local")
                optimized = hub.optimize_prompt(text, mode=mode)
                self._send_json(200, {"ok": True, "optimized": optimized})
            else:
                self._send_json(404, {"ok": False, "error": "not_found"})

    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), Handler)
