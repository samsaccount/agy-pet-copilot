"""Lightweight localhost HTTP server receiving Antigravity hooks & UI requests."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from app.config import APP_NAME, APP_VERSION, DEFAULT_AI_BACKEND, DEFAULT_HOST, DEFAULT_PORT
from app.prompt_engine import (
    PromptSuggestion,
    filter_builtin_prompts,
    generate_ai_suggestions_with_status,
    generate_codex_suggestions_with_status,
    generate_local_suggestions,
    list_prompt_scenes,
    load_builtin_prompts,
    optimize_prompt_ai,
    optimize_prompt_codex,
    optimize_prompt_local,
)
from app.session_store import SessionQueueManager
from app.transcript_watcher import (
    TaskContext,
    TranscriptWatcher,
    clean_user_input,
    infer_conv_id,
    parse_transcript_context,
)


class PetStateHub:
    """Thread-safe shared state between HTTP endpoints, transcript watcher, and Qt UI."""

    def __init__(
        self,
        cache_path: Path | None = None,
        local_generator: Callable[[TaskContext], tuple[str, list[PromptSuggestion]]] | None = None,
        codex_generator: Callable[[TaskContext], tuple[str, list[PromptSuggestion]] | tuple[str, list[PromptSuggestion], str]] | None = None,
        ai_backend: str = DEFAULT_AI_BACKEND,
    ) -> None:
        self.local_generator = local_generator or generate_local_suggestions
        self._custom_codex_generator = codex_generator
        self.codex_generator = codex_generator or generate_codex_suggestions_with_status
        self.ai_backend = (ai_backend or DEFAULT_AI_BACKEND).strip().lower()
        self.store = SessionQueueManager(cache_path=cache_path, local_generator=self.local_generator)
        self.builtin_prompts = load_builtin_prompts()
        self.watcher: TranscriptWatcher | None = None
        self.on_state_snapshot: Callable[[dict, bool], None] | None = None
        self.on_show_request: Callable[[], None] | None = None
        self.last_ls_addr: str = os.environ.get("AGY_PET_LS_ADDR", "").strip()

    def attach_watcher(self, watcher: TranscriptWatcher) -> None:
        self.watcher = watcher

    def touch_user_activity(self) -> None:
        self.store.touch_user_activity()

    def get_snapshot(self) -> dict:
        snap = self.store.get_active_snapshot()
        return {
            "ok": True,
            "app": APP_NAME,
            "version": APP_VERSION,
            "aiBackend": self.ai_backend,
            **snap,
        }

    def update_from_watcher(self, state: str, ctx: TaskContext, is_fresh_completion: bool) -> None:
        res = self.store.on_task_event(
            next_state=state,
            ctx=ctx,
            is_fresh_completion=is_fresh_completion,
            source="watcher",
            generator_fn=self.local_generator,
        )
        self._notify_snapshot(res)

    def handle_hook_payload(self, payload: dict) -> dict:
        ls_addr = str(payload.get("lsAddress") or "").strip()
        if ls_addr:
            self.last_ls_addr = ls_addr

        hook_name = str(payload.get("hookEventName") or payload.get("event") or "").strip()
        if hook_name == "SessionStart":
            return {"accepted": True, "event": "SessionStart"}
        transcript_raw = str(payload.get("transcriptPath") or "").strip()
        explicit_conv_id = str(payload.get("conversationId") or "").strip()
        inferred_conv_id = infer_conv_id(Path(transcript_raw)) if transcript_raw else ""
        conv_id = explicit_conv_id or inferred_conv_id or "default"
        last_input = clean_user_input(str(payload.get("lastUserInput") or ""))
        term_reason = str(payload.get("terminationReason") or "").strip()

        ctx = TaskContext(
            conversation_id=conv_id,
            transcript_path=transcript_raw,
            last_user_input=last_input[:600],
            termination_reason=term_reason,
        )

        if transcript_raw:
            tp = Path(transcript_raw)
            if tp.exists():
                parsed, _, _ = parse_transcript_context(tp, conversation_id=explicit_conv_id or inferred_conv_id)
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

        if self.watcher is not None:
            self.watcher.mark_hook_event(next_state, ctx)

        res = self.store.on_task_event(
            next_state=next_state,
            ctx=ctx,
            is_fresh_completion=is_completion,
            source="hook",
            generator_fn=self.local_generator,
        )
        self._notify_snapshot(res)
        return {
            "accepted": True,
            "conversationId": res["conv_id"],
            "state": next_state,
            "poppedCache": res["popped_cache"],
            "cacheHit": res["cache_reused"],
            "cacheReused": res["cache_reused"],
        }

    def select_session(self, conv_id: str) -> dict:
        snap = self.store.select_session(conv_id, generator_fn=self.local_generator)
        enriched = {
            "ok": bool(snap.get("found", True)),
            "app": APP_NAME,
            "version": APP_VERSION,
            **snap,
            "eventConvId": snap.get("activeConversationId", ""),
            "eventState": snap.get("state", "idle"),
            "isFreshCompletion": False,
        }
        if enriched["ok"] and self.on_state_snapshot:
            self.on_state_snapshot(enriched, False)
        return enriched

    def _resolve_ai_generator(self, mode: str):
        if self._custom_codex_generator is not None:
            return self._custom_codex_generator
        m = (mode or "ai").strip().lower()
        if m == "codex":
            return generate_codex_suggestions_with_status
        if m == "gemini":
            return lambda ctx: generate_ai_suggestions_with_status(ctx, backend="gemini")
        return lambda ctx: generate_ai_suggestions_with_status(ctx, backend=self.ai_backend)

    def refresh_suggestions(
        self,
        mode: str = "local",
        conv_id: str | None = None,
        force: bool = False,
    ) -> dict:
        summary, items, actual_src, cache_reused, found, stale = self.store.get_or_compute_suggestions(
            conv_id=conv_id,
            mode=mode,
            force=force,
            local_fn=self.local_generator,
            codex_fn=self._resolve_ai_generator(mode),
        )
        snap = self.get_snapshot()
        target_id = (conv_id or "").strip() or snap.get("activeConversationId", "")
        result = {
            "ok": found and not stale,
            "found": found,
            "stale": stale,
            "conversationId": target_id,
            "summary": summary,
            "source": actual_src,
            "cacheHit": cache_reused,
            "cacheReused": cache_reused,
            "suggestions": [asdict(s) for s in items],
            "snapshot": snap,
        }
        if found and not stale and self.on_state_snapshot:
            snap_to_emit = dict(snap)
            snap_to_emit["eventConvId"] = target_id
            snap_to_emit["eventState"] = snap.get("state", "idle")
            snap_to_emit["isFreshCompletion"] = False
            snap_to_emit["cacheReused"] = cache_reused
            snap_to_emit["cacheHit"] = cache_reused
            self.on_state_snapshot(snap_to_emit, False)
        return result

    def optimize_prompt(self, text: str, mode: str = "local", conv_id: str | None = None) -> str:
        ctx = self.store.get_context(conv_id)
        m = (mode or "local").strip().lower()
        if m == "codex":
            return optimize_prompt_codex(text, ctx)
        if m == "gemini":
            return optimize_prompt_ai(text, ctx, backend="gemini")
        if m == "ai":
            return optimize_prompt_ai(text, ctx, backend=self.ai_backend)
        return optimize_prompt_local(text, ctx)

    def _notify_snapshot(self, res: dict) -> None:
        if not self.on_state_snapshot:
            return
        snap = {
            "ok": True,
            "app": APP_NAME,
            "version": APP_VERSION,
            "aiBackend": self.ai_backend,
            **res["snapshot"],
            "eventConvId": res["conv_id"],
            "eventState": res["state"],
            "isFreshCompletion": bool(res["emit_fresh"]),
            "poppedCache": res["popped_cache"],
        }
        self.on_state_snapshot(snap, bool(res["should_auto_pop"]))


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
            elif path == "/api/sessions":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "activeConversationId": hub.store.active_conv_id,
                        "sessions": hub.store.list_session_pills(limit=None),
                    },
                )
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
            elif path == "/api/select-session":
                conv_id = str(body.get("conversationId") or "")
                snap = hub.select_session(conv_id)
                code = 200 if snap.get("ok") else 404
                self._send_json(code, snap)
            elif path == "/api/suggest":
                mode = str(body.get("mode") or "local")
                conv_id = body.get("conversationId")
                force = bool(body.get("force", False))
                res = hub.refresh_suggestions(
                    mode=mode,
                    conv_id=str(conv_id) if conv_id else None,
                    force=force,
                )
                code = 404 if not res.get("found") else 200
                self._send_json(code, res)
            elif path == "/api/optimize":
                text = str(body.get("text") or "")
                mode = str(body.get("mode") or "local")
                conv_id = body.get("conversationId")
                optimized = hub.optimize_prompt(
                    text,
                    mode=mode,
                    conv_id=str(conv_id) if conv_id else None,
                )
                self._send_json(200, {"ok": True, "optimized": optimized})
            else:
                self._send_json(404, {"ok": False, "error": "not_found"})

    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), Handler)
