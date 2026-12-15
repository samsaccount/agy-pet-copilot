"""End-to-end unit & integration tests for tool-agy-pet-copilot."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENV_SITE = PROJECT_ROOT / ".venv" / "Lib" / "site-packages"
if VENV_SITE.exists() and str(VENV_SITE) not in sys.path:
    sys.path.insert(0, str(VENV_SITE))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import APP_VERSION, DEFAULT_ASSETS_DIR, PetPrefs  # noqa: E402
from app.local_server import PetStateHub, create_http_server  # noqa: E402
from app.prompt_engine import (  # noqa: E402
    PromptSuggestion,
    _build_gemini_account_env,
    _parse_gemini_json_output,
    filter_builtin_prompts,
    generate_ai_suggestions_with_status,
    generate_local_suggestions,
    list_prompt_scenes,
    load_builtin_prompts,
    optimize_prompt_ai,
    optimize_prompt_local,
)
from app.session_store import SessionQueueManager  # noqa: E402
from app.sprite_engine import SpriteEngine, slice_webp_sheet  # noqa: E402
from app.transcript_watcher import TaskContext, TranscriptWatcher, parse_transcript_context  # noqa: E402


class TestCorePipeline(unittest.TestCase):
    def test_transcript_parser_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "conv-1" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            lines = [
                {
                    "step_index": 1,
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>\n帮我重构登录表单界面\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-11T03:00:00+08:00.\n</ADDITIONAL_METADATA>",
                },
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "src/LoginView.vue"}}],
                },
                {"step_index": 3, "type": "GENERIC", "status": "DONE", "content": "Edited src/LoginView.vue"},
                {"step_index": 4, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "已完成登录表单修改"},
            ]
            tp.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")

            ctx, step_key, active = parse_transcript_context(tp)
            self.assertTrue(active)
            self.assertIn("PLANNER_RESPONSE", step_key)
            self.assertEqual(ctx.conversation_id, "conv-1")
            self.assertEqual(ctx.last_user_input, "帮我重构登录表单界面")
            self.assertEqual(ctx.work_state, "success")
            self.assertIn("edit_file", ctx.recent_tools)
            self.assertTrue(any("LoginView.vue" in f for f in ctx.touched_files))

            summary, suggs = generate_local_suggestions(ctx)
            self.assertIn("重构登录表单", summary)
            self.assertEqual(len(suggs), 3)
            self.assertTrue(all(s.prompt for s in suggs))

    def test_prompt_optimizer_local(self) -> None:
        ctx = TaskContext(last_user_input="修复列表卡顿", touched_files=["app/pet_window.py"])
        refined = optimize_prompt_local("帮我加个报错提示和自动重试", ctx)
        self.assertIn("核心目标", refined)
        self.assertIn("pet_window.py", refined)
        self.assertIn("完成标准", refined)

    def test_http_server_and_hook_script(self) -> None:
        hub = PetStateHub()
        server = create_http_server(hub, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Health check
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                health = json.loads(r.read().decode("utf-8"))
                self.assertTrue(health["ok"])

            # 2. Invoke the bundled Antigravity hook script against running server
            hook_script = PROJECT_ROOT / "hooks" / "notify_pet.mjs"
            self.assertTrue(hook_script.exists(), f"Missing hook script: {hook_script}")
            env = dict(os.environ, AGY_PET_PORT=str(port))
            payload = json.dumps(
                {
                    "hookEventName": "Stop",
                    "terminationReason": "NO_TOOL_CALL",
                    "lastUserInput": "完成桌宠接口测试",
                    "conversationId": "conv-hook-test",
                },
                ensure_ascii=False,
            )
            proc = subprocess.run(
                ["node", str(hook_script)],
                input=payload.encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=5,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout.decode("utf-8").strip(), "{}")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
                st = json.loads(r.read().decode("utf-8"))
                self.assertEqual(st["state"], "success")
                self.assertEqual(len(st["suggestions"]), 3)

            # 3. Optimize endpoint
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/optimize",
                data=json.dumps({"text": "把按钮改好看点", "mode": "local"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2) as r:
                opt = json.loads(r.read().decode("utf-8"))
                self.assertTrue(opt["ok"])
                self.assertIn("核心目标", opt["optimized"])

            # 4. Built-in prompt library endpoint
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/prompts", timeout=2) as r:
                lib = json.loads(r.read().decode("utf-8"))
                self.assertTrue(lib["ok"])
                self.assertEqual(lib["count"], 20)
                self.assertEqual(len(lib["scenes"]), 6)

            q_url = (
                f"http://127.0.0.1:{port}/api/prompts?scene="
                + urllib.parse.quote("架构优化")
                + "&q=100"
            )
            with urllib.request.urlopen(q_url, timeout=2) as r:
                filtered = json.loads(r.read().decode("utf-8"))
                self.assertEqual(filtered["count"], 1)
                self.assertEqual(filtered["prompts"][0]["title"], "100倍妄想式极限优化")
        finally:
            server.shutdown()
            server.server_close()

        # 4. Hook script fails open cleanly when pet server is offline
        env_down = dict(os.environ, AGY_PET_PORT="19999", AGY_PET_AUTOSTART="0")
        proc_down = subprocess.run(
            ["node", str(hook_script)],
            input=b'{"hookEventName":"PreInvocation","invocationNum":0}',
            capture_output=True,
            env=env_down,
            timeout=5,
        )
        self.assertEqual(proc_down.returncode, 0)
        self.assertEqual(proc_down.stdout.decode("utf-8").strip(), "{}")

    def test_sprite_sheet_slicer_real_asset(self) -> None:
        sheet = DEFAULT_ASSETS_DIR / "sheets" / "idle_0.webp"
        if sheet.exists():
            frames = slice_webp_sheet(sheet, cols=8, rows=6, target_size=(300, 200))
        else:
            from PIL import Image

            with tempfile.TemporaryDirectory() as td:
                synth = Path(td) / "synthetic_8x6.webp"
                Image.new("RGBA", (480, 240), (120, 90, 220, 255)).save(synth, format="WEBP")
                frames = slice_webp_sheet(synth, cols=8, rows=6, target_size=(300, 200))
        self.assertEqual(len(frames), 48)
        self.assertEqual((frames[0].width(), frames[0].height()), (300, 200))

        self.assertEqual(SpriteEngine.detect_hit_zone(0.58, 0.35), "hairpin")
        self.assertEqual(SpriteEngine.detect_hit_zone(0.50, 0.24), "ahoge")
        self.assertEqual(SpriteEngine.detect_hit_zone(0.60, 0.80), "tail")

    def test_builtin_prompt_library_schema(self) -> None:
        items = load_builtin_prompts()
        self.assertEqual(len(items), 20)
        scenes = list_prompt_scenes(items)
        self.assertEqual(scenes, ["需求对齐", "架构优化", "审查排错", "学习调研", "方案决策", "深度复盘"])

        titles = [item.title for item in items]
        self.assertEqual(len(titles), len(set(titles)), "Duplicate prompt titles found")

        for item in items:
            self.assertTrue(item.title, "Missing title")
            self.assertTrue(item.scene, f"Missing scene on {item.title}")
            self.assertTrue(item.reason, f"Missing reason on {item.title}")
            self.assertTrue(item.source, f"Missing source on {item.title}")
            self.assertIn("【", item.prompt, f"Missing placeholder start on {item.title}")
            self.assertIn("】", item.prompt, f"Missing placeholder end on {item.title}")

        # Verify deduplicated merges retain both sources
        merged_100x = next(i for i in items if i.title == "100倍妄想式极限优化")
        self.assertIn("土豆姐", merged_100x.source)
        self.assertIn("卡兹克", merged_100x.source)

        self.assertEqual(len(filter_builtin_prompts(items, scene="架构优化")), 4)
        self.assertEqual(len(filter_builtin_prompts(items, query="钢人")), 1)

    def test_prompt_library_visible_and_selectable_in_pet_ui(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from app.pet_window import PetWindow

        app = QApplication.instance() or QApplication([])
        hub = PetStateHub()
        sprites = SpriteEngine(DEFAULT_ASSETS_DIR, muted=True)
        pet = PetWindow(hub=hub, sprite_engine=sprites, prefs=PetPrefs(), enable_tray=False, demo_bubble=False)
        try:
            # 1. Existing dynamic suggestions remain intact on Tab 0
            self.assertEqual(pet.bubble.stack.currentIndex(), 0)
            self.assertEqual(pet.bubble.cards_container.count(), 3)

            # 2. Open library via the pet's normal UI entry
            pet.open_prompt_library()
            app.processEvents()
            self.assertTrue(pet.bubble.isVisible())
            self.assertEqual(pet.bubble.stack.currentIndex(), 2)
            self.assertTrue(pet.bubble.tab_lib_btn.isChecked())
            self.assertEqual(len(pet.bubble._lib_cards), 20)

            # 3. Filter by scene pill and search box
            pet.bubble._scene_buttons["方案决策"].click()
            app.processEvents()
            self.assertEqual(len(pet.bubble._lib_cards), 3)

            pet.bubble.lib_search.setText("钢人")
            app.processEvents()
            self.assertEqual(len(pet.bubble._lib_cards), 1)
            card = pet.bubble._lib_cards[0]
            self.assertEqual(card._item.title, "双向钢人论证")

            # 4. Click card -> copies full prompt with placeholder to clipboard
            QTest.mouseClick(card, Qt.MouseButton.LeftButton)
            app.processEvents()
            clip_text = app.clipboard().text()
            self.assertIn("双向钢人论证", clip_text)
            self.assertIn("【写清问题、两个选项、目标和现实约束】", clip_text)

            # 5. Filter another prompt & click "润色" -> loads into Optimizer Tab 1
            pet.bubble._scene_buttons["全部"].click()
            pet.bubble.lib_search.setText("100倍")
            app.processEvents()
            self.assertEqual(len(pet.bubble._lib_cards), 1)
            pet.bubble._lib_cards[0].edit_btn.click()
            app.processEvents()
            self.assertEqual(pet.bubble.stack.currentIndex(), 1)
            self.assertIn("100倍", pet.bubble.raw_input.toPlainText())
        finally:
            pet.shutdown()
            sprites.shutdown()

    def test_concurrent_watcher_and_session_cache_queue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            brain = root / "brain"
            cache_file = root / "session_cache.json"

            # Prepare two concurrent conversations A and B
            ta = brain / "conv-a" / ".system_generated" / "logs" / "transcript.jsonl"
            tb = brain / "conv-b" / ".system_generated" / "logs" / "transcript.jsonl"
            ta.parent.mkdir(parents=True, exist_ok=True)
            tb.parent.mkdir(parents=True, exist_ok=True)

            def write_jsonl(p: Path, rows: list[dict]) -> None:
                p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

            write_jsonl(ta, [{"step_index": 1, "type": "USER_INPUT", "content": "优化登录接口"}])
            write_jsonl(tb, [{"step_index": 1, "type": "USER_INPUT", "content": "修复图表样式"}])

            gen_calls: list[str] = []

            def counting_gen(ctx: TaskContext) -> tuple[str, list[PromptSuggestion]]:
                gen_calls.append(f"{ctx.conversation_id}:{ctx.step_version}")
                return generate_local_suggestions(ctx)

            hub = PetStateHub(cache_path=cache_file, local_generator=counting_gen)
            watcher = TranscriptWatcher(brain_dir=brain, on_state_change=hub.update_from_watcher)
            hub.attach_watcher(watcher)

            # Poll 1: both A and B are active
            watcher.poll_once()
            self.assertEqual(len(hub.store.sessions), 2)
            self.assertEqual(len(gen_calls), 0)

            # Complete A and B
            write_jsonl(
                ta,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "优化登录接口"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "完成A"},
                ],
            )
            write_jsonl(
                tb,
                [
                    {"step_index": 1, "type": "USER_INPUT", "content": "修复图表样式"},
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "完成B"},
                ],
            )
            watcher.poll_once()
            self.assertEqual(len(gen_calls), 2)  # generated once for A, once for B

            # Switch back and forth A -> B -> A: ZERO additional generator calls!
            s_a1 = hub.select_session("conv-a")
            self.assertTrue(s_a1["cacheHit"])
            s_b1 = hub.select_session("conv-b")
            self.assertTrue(s_b1["cacheHit"])
            s_a2 = hub.select_session("conv-a")
            self.assertTrue(s_a2["cacheHit"])
            self.assertEqual(len(gen_calls), 2)

            # Verify persisted cache reloads cleanly across restart
            reloaded = SessionQueueManager(cache_path=cache_file)
            self.assertIn("conv-a", reloaded.suggestion_cache)
            self.assertIn("conv-b", reloaded.suggestion_cache)

            # Now ONLY task A updates with a new turn -> A must pop out of cache AND disk, B stays cached!
            hub.handle_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "conversationId": "conv-a",
                    "lastUserInput": "给登录接口加限流",
                }
            )
            self.assertNotIn("conv-a", hub.store.suggestion_cache)
            self.assertIn("conv-b", hub.store.suggestion_cache)

            reloaded_after_pop = SessionQueueManager(cache_path=cache_file)
            self.assertNotIn("conv-a", reloaded_after_pop.suggestion_cache)
            self.assertIn("conv-b", reloaded_after_pop.suggestion_cache)

            # Complete A's new turn -> generates ONLY for A's new turn (total=3)
            res_stop_a = hub.handle_hook_payload(
                {
                    "hookEventName": "Stop",
                    "terminationReason": "NO_TOOL_CALL",
                    "conversationId": "conv-a",
                    "lastUserInput": "给登录接口加限流",
                }
            )
            self.assertFalse(res_stop_a["cacheReused"])
            self.assertEqual(len(gen_calls), 3)
            self.assertIn("conv-a", hub.store.suggestion_cache)

    def test_anti_focus_stealing_and_stale_async_guard(self) -> None:
        store = SessionQueueManager(cache_path=None)
        # Task A starts then Task B starts (B becomes active user focus)
        store.on_task_event("think", TaskContext(conversation_id="conv-a", last_user_input="任务A"), source="hook")
        store.on_task_event("think", TaskContext(conversation_id="conv-b", last_user_input="任务B"), source="hook")
        self.assertEqual(store.active_conv_id, "conv-b")

        # Task A finishes in background while Task B is still running/active -> must NOT steal focus!
        res_a_done = store.on_task_event(
            "success",
            TaskContext(conversation_id="conv-a", last_user_input="任务A", step_version="s2:PLANNER_RESPONSE:DONE"),
            is_fresh_completion=True,
            source="hook",
        )
        self.assertFalse(res_a_done["should_auto_pop"])
        self.assertEqual(store.active_conv_id, "conv-b")
        self.assertTrue(store.sessions["conv-a"].unread_done)

        # Stale async write guard: start slow Codex generation for A at v1, mutate A to v2 mid-flight
        entered = threading.Event()
        release = threading.Event()

        def slow_codex(ctx: TaskContext) -> tuple[str, list[PromptSuggestion]]:
            entered.set()
            release.wait(timeout=3.0)
            return "STALE_CODEX", [PromptSuggestion(title="过时建议", tag="AI", prompt="stale")]

        holder: dict = {}

        def run_slow() -> None:
            holder["out"] = store.get_or_compute_suggestions("conv-a", mode="codex", codex_fn=slow_codex)

        t = threading.Thread(target=run_slow)
        t.start()
        self.assertTrue(entered.wait(timeout=2.0))

        # Meanwhile task A starts a new turn -> pops cache and advances version
        store.on_task_event("think", TaskContext(conversation_id="conv-a", last_user_input="任务A新一轮"), source="hook")
        release.set()
        t.join(timeout=3.0)

        # Stale Codex result must NOT overwrite cache for conv-a, and caller sees stale=True
        self.assertNotIn("conv-a", store.suggestion_cache)
        self.assertTrue(holder["out"][5])

    def test_codex_review_regressions_step_progression_and_draft_isolation(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.pet_window import PetWindow

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tp = root / "brain" / "conv-real" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                "\n".join(
                    [
                        json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "排查缓存问题"}),
                        json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "status": "RUNNING", "tool_calls": [{"name": "read_file"}]}),
                    ]
                ),
                encoding="utf-8",
            )

            hub = PetStateHub(cache_path=None)
            watcher = TranscriptWatcher(brain_dir=root / "brain", on_state_change=hub.update_from_watcher)
            hub.attach_watcher(watcher)

            # Hook without conversationId MUST infer conv-real from transcriptPath (not "default")
            res = hub.handle_hook_payload({"hookEventName": "PreToolUse", "transcriptPath": str(tp)})
            self.assertEqual(res["conversationId"], "conv-real")
            self.assertNotIn("default", hub.store.sessions)

            # Cache during step 2, then watcher sees tool step 3 -> must invalidate step 2 cache!
            hub.select_session("conv-real")
            self.assertIn("conv-real", hub.store.suggestion_cache)
            # Clear hook suppression to simulate normal polling
            watcher._tracks["conv-real"].last_hook_at = 0.0
            tp.write_text(
                "\n".join(
                    [
                        json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "排查缓存问题"}),
                        json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "status": "RUNNING", "tool_calls": [{"name": "edit_file"}]}),
                    ]
                ),
                encoding="utf-8",
            )
            watcher.poll_once()
            self.assertNotIn("conv-real", hub.store.suggestion_cache)

        # Fallback status does not masquerade as "codex", and unknown explicit ID returns found=False
        store = SessionQueueManager(cache_path=None)
        store.on_task_event("success", TaskContext(conversation_id="conv-x", last_user_input="测试回退"), source="hook")
        out_fb = store.get_or_compute_suggestions(
            "conv-x",
            mode="codex",
            codex_fn=lambda ctx: (*generate_local_suggestions(ctx), "local_fallback"),
        )
        self.assertEqual(out_fb[2], "local_fallback")
        self.assertEqual(store.suggestion_cache["conv-x"].source_mode, "local_fallback")

        out_unknown = store.get_or_compute_suggestions("missing-id")
        self.assertFalse(out_unknown[4])

        # UI: per-session optimizer drafts, stale snapshot sequence guard, and >3 overflow menu
        app = QApplication.instance() or QApplication([])
        ui_hub = PetStateHub(cache_path=None)
        sprites = SpriteEngine(DEFAULT_ASSETS_DIR, muted=True)
        pet = PetWindow(hub=ui_hub, sprite_engine=sprites, prefs=PetPrefs(), enable_tray=False, demo_bubble=False)
        try:
            for idx in range(5):
                ui_hub.handle_hook_payload(
                    {
                        "hookEventName": "Stop",
                        "terminationReason": "NO_TOOL_CALL",
                        "conversationId": f"c-{idx}",
                        "lastUserInput": f"并发任务{idx}",
                    }
                )
            app.processEvents()
            # 5 sessions: 3 pill buttons + 1 overflow "▾ +2" button
            self.assertEqual(len(pet.bubble._session_buttons), 3)
            self.assertEqual(len(ui_hub.store.list_session_pills(limit=None)), 5)

            # Draft isolation across task switch + stale optimizer reply guard
            ui_hub.select_session("c-0")
            app.processEvents()
            pet.bubble.raw_input.setPlainText("任务0草稿")
            pet.bubble.set_optimized_result("任务0结果", conv_id="c-0", req_seq=0)

            ui_hub.select_session("c-1")
            app.processEvents()
            self.assertEqual(pet.bubble.raw_input.toPlainText(), "")
            pet.bubble.raw_input.setPlainText("任务1草稿")
            # Late reply for c-0 must NOT overwrite c-1 editor
            pet.bubble.set_optimized_result("迟到的任务0结果", conv_id="c-0", req_seq=99)
            self.assertEqual(pet.bubble.opt_output.toPlainText(), "")

            # Switch back to c-0 -> sees saved c-0 output
            ui_hub.select_session("c-0")
            app.processEvents()
            self.assertEqual(pet.bubble.raw_input.toPlainText(), "任务0草稿")
            self.assertEqual(pet.bubble.opt_output.toPlainText(), "迟到的任务0结果")

            # Stale snapshot sequence guard
            cur_seq = pet._last_snapshot_seq
            stale_snap = ui_hub.get_snapshot()
            stale_snap["snapshotSeq"] = cur_seq - 1
            stale_snap["activeConversationId"] = "c-4"
            pet._handle_state_snapshot(stale_snap, False)
            self.assertEqual(pet.bubble._active_conv_id, "c-0")
        finally:
            pet.shutdown()
            sprites.shutdown()

    def test_concurrent_http_and_ui_task_pills(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.pet_window import PetWindow

        gen_count = 0

        def counted_local(ctx: TaskContext) -> tuple[str, list[PromptSuggestion]]:
            nonlocal gen_count
            gen_count += 1
            return generate_local_suggestions(ctx)

        app = QApplication.instance() or QApplication([])
        hub = PetStateHub(cache_path=None, local_generator=counted_local)
        server = create_http_server(hub, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        sprites = SpriteEngine(DEFAULT_ASSETS_DIR, muted=True)
        pet = PetWindow(hub=hub, sprite_engine=sprites, prefs=PetPrefs(), enable_tray=False, demo_bubble=False)
        try:
            # Run A -> finish A, then start B, finish A again -> B stays active, A has unread dot
            hub.handle_hook_payload(
                {"hookEventName": "PreInvocation", "invocationNum": 0, "conversationId": "conv-a", "lastUserInput": "任务Alpha"}
            )
            hub.handle_hook_payload(
                {"hookEventName": "PreInvocation", "invocationNum": 0, "conversationId": "conv-b", "lastUserInput": "任务Beta"}
            )
            hub.handle_hook_payload(
                {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "conversationId": "conv-a", "lastUserInput": "任务Alpha"}
            )
            app.processEvents()
            before_switch_count = gen_count

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/sessions", timeout=2) as r:
                s_data = json.loads(r.read().decode("utf-8"))
                self.assertEqual(s_data["activeConversationId"], "conv-b")
                self.assertEqual(len(s_data["sessions"]), 2)

            pet.show_bubble_pop(burst=False)
            app.processEvents()
            self.assertIn("conv-a", pet.bubble._session_buttons)
            self.assertIn("conv-b", pet.bubble._session_buttons)
            self.assertEqual(pet.bubble._session_buttons["conv-a"].property("unread"), "true")

            # Click conv-a pill in UI -> switches cards with ZERO new generator calls and clears unread
            pet.bubble._session_buttons["conv-a"].click()
            app.processEvents()
            self.assertEqual(gen_count, before_switch_count)
            self.assertIn("任务Alpha", pet.bubble.summary_lbl.text())
            self.assertEqual(pet.bubble._session_buttons["conv-a"].property("unread"), "false")
        finally:
            pet.shutdown()
            sprites.shutdown()
            server.shutdown()
            server.server_close()

    def test_plugin_manifest_and_bundle_integrity(self) -> None:
        manifest_path = PROJECT_ROOT / "plugin.json"
        self.assertTrue(manifest_path.exists(), "Missing plugin.json at repo root")
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        allowed_keys = {
            "name",
            "displayName",
            "version",
            "description",
            "logo",
            "author",
            "homepage",
            "repository",
            "suggestedPrompts",
            "disabled",
        }
        self.assertTrue(set(data.keys()).issubset(allowed_keys), f"Unexpected keys: {set(data.keys()) - allowed_keys}")
        self.assertEqual(data["name"], "agy-pet-copilot")
        self.assertEqual(data["version"], APP_VERSION)
        self.assertEqual(len(data["suggestedPrompts"]), 3)
        self.assertTrue((PROJECT_ROOT / data["logo"]).exists(), "Missing logo asset")

        hooks_cfg = json.loads((PROJECT_ROOT / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("agy-pet-copilot-sync", hooks_cfg)
        sync_hooks = hooks_cfg["agy-pet-copilot-sync"]
        for event_name in ("SessionStart", "PreInvocation", "Stop"):
            self.assertIn(event_name, sync_hooks, f"Missing hook event: {event_name}")

        mcp_cfg = json.loads((PROJECT_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("mcpServers", mcp_cfg)
        self.assertIn("agy-pet-copilot", mcp_cfg["mcpServers"])

        for rel_js in ("hooks/notify_pet.mjs", "hooks/pet_launcher.mjs", "mcp/server.mjs"):
            js_path = PROJECT_ROOT / rel_js
            self.assertTrue(js_path.exists(), f"Missing JS file: {rel_js}")
            proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, timeout=5)
            self.assertEqual(proc.returncode, 0, f"{rel_js}: {proc.stderr}")

        skill_md = (PROJECT_ROOT / "skills" / "agy-pet-copilot" / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---"))
        self.assertIn("name: agy-pet-copilot", skill_md)

    def test_autostart_launcher_rules_and_mcp_stdio(self) -> None:
        launcher_url = (PROJECT_ROOT / "hooks" / "pet_launcher.mjs").as_uri()
        with tempfile.TemporaryDirectory() as td:
            app_root = Path(td)
            data_dir = app_root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            (app_root / "run.py").write_text("# stub\n", encoding="utf-8")
            fake_pyw = app_root / "pythonw.exe"
            fake_pyw.write_text("", encoding="utf-8")
            (app_root / "runtime.json").write_text(
                json.dumps({"appRoot": str(app_root), "pythonwExe": str(fake_pyw)}),
                encoding="utf-8",
            )

            script = (
                f"import {{ shouldAutoStart, checkDesktopHost, resolvePetRuntime }} from {json.dumps(launcher_url)};\n"
                "import fs from 'node:fs';\n"
                "import path from 'node:path';\n"
                f"const appRoot = {json.dumps(str(app_root))};\n"
                "const rt = resolvePetRuntime(appRoot);\n"
                "if (!rt || !rt.pythonwExe) throw new Error('resolvePetRuntime failed');\n"
                "const cleanEnv = {};\n"
                "const r0 = shouldAutoStart(appRoot, { env: cleanEnv, requireDesktopHost: false, lsAddr: '127.0.0.1:1001', nowMs: 100000 });\n"
                "fs.writeFileSync(path.join(appRoot, 'data', 'prefs.json'), JSON.stringify({ auto_start: false }));\n"
                "const rPref = shouldAutoStart(appRoot, { env: cleanEnv, requireDesktopHost: false, lsAddr: '127.0.0.1:1001', nowMs: 100000 });\n"
                "fs.writeFileSync(path.join(appRoot, 'data', 'prefs.json'), JSON.stringify({ auto_start: true }));\n"
                "fs.writeFileSync(path.join(appRoot, 'data', 'autostart_state.json'), JSON.stringify({\n"
                "  manualExit: true, manualExitAt: 90000, manualExitLsAddr: '127.0.0.1:1001', lastSpawnAt: 10000\n"
                "}));\n"
                "const rSame = shouldAutoStart(appRoot, { env: cleanEnv, requireDesktopHost: false, lsAddr: '127.0.0.1:1001', nowMs: 100000 });\n"
                "const rNewSession = shouldAutoStart(appRoot, { env: cleanEnv, requireDesktopHost: false, lsAddr: '127.0.0.1:2002', nowMs: 100000 });\n"
                "fs.writeFileSync(path.join(appRoot, 'data', 'autostart_state.json'), JSON.stringify({\n"
                "  manualExit: false, lastSpawnAt: 98000\n"
                "}));\n"
                "const rDebounce = shouldAutoStart(appRoot, { env: cleanEnv, requireDesktopHost: false, lsAddr: '127.0.0.1:2002', nowMs: 100000 });\n"
                "const hCast = checkDesktopHost({ env: { AGENT_CAST_ACTIVE: '1' }, desktopRunning: true, cliAncestor: false });\n"
                "const hCodex = checkDesktopHost({ env: { CODEX_THREAD_ID: 't-123' }, desktopRunning: true, cliAncestor: false });\n"
                "const hNoDesk = checkDesktopHost({ env: cleanEnv, desktopRunning: false, cliAncestor: false });\n"
                "const hCliAnc = checkDesktopHost({ env: cleanEnv, desktopRunning: true, cliAncestor: true });\n"
                "const hDeskOk = checkDesktopHost({ env: cleanEnv, desktopRunning: true, cliAncestor: false });\n"
                "const hOverride = checkDesktopHost({ env: { AGENT_CAST_ACTIVE: '1', AGY_PET_ALLOW_CLI_LAUNCH: '1' }, desktopRunning: false, cliAncestor: true });\n"
                "console.log(JSON.stringify({ r0, rPref, rSame, rNewSession, rDebounce, hCast, hCodex, hNoDesk, hCliAnc, hDeskOk, hOverride }));\n"
            )
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"AGY_PET_AUTOSTART", "CI", "AGENT_CAST_ACTIVE", "CODEX_THREAD_ID", "CODEX_CI", "CODEX_SANDBOX"}
            }
            proc = subprocess.run(
                ["node", "--input-type=module", "-e", script],
                capture_output=True,
                text=True,
                env=env,
                timeout=8,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = json.loads(proc.stdout.strip())
            self.assertEqual(res["r0"]["reason"], "ok")
            self.assertEqual(res["rPref"]["reason"], "pref_disabled")
            self.assertEqual(res["rSame"]["reason"], "manual_exit_same_session")
            self.assertEqual(res["rNewSession"]["reason"], "ok")
            self.assertEqual(res["rDebounce"]["reason"], "debounced")
            self.assertEqual(res["hCast"]["reason"], "dispatched_cli_env")
            self.assertEqual(res["hCodex"]["reason"], "dispatched_cli_env")
            self.assertEqual(res["hNoDesk"]["reason"], "antigravity_desktop_not_running")
            self.assertEqual(res["hCliAnc"]["reason"], "cli_ancestor_agy")
            self.assertEqual(res["hDeskOk"]["reason"], "ok")
            self.assertEqual(res["hOverride"]["reason"], "override")

        # Verify stdio MCP server against a live HTTP server
        hub = PetStateHub()
        hub.handle_hook_payload(
            {
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "conversationId": "conv-mcp-test",
                "lastUserInput": "验证 MCP 自动启动",
            }
        )
        server = create_http_server(hub, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            mcp_script = PROJECT_ROOT / "mcp" / "server.mjs"
            req_lines = "\n".join(
                [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "get_pet_sessions", "arguments": {}},
                        }
                    ),
                ]
            ) + "\n"
            env_mcp = dict(os.environ, AGY_PET_PORT=str(port), AGY_PET_AUTOSTART="0", PLUGIN_ROOT=str(PROJECT_ROOT))
            proc = subprocess.run(
                ["node", str(mcp_script)],
                input=req_lines.encode("utf-8"),
                capture_output=True,
                env=env_mcp,
                timeout=8,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="ignore"))
            out_lines = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
            by_id = {item["id"]: item for item in out_lines}
            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "agy-pet-copilot")
            tool_names = [tool["name"] for tool in by_id[2]["result"]["tools"]]
            self.assertEqual(tool_names, ["show_pet_bubble", "get_pet_sessions"])
            payload = json.loads(by_id[3]["result"]["content"][0]["text"])
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["activeConversationId"], "conv-mcp-test")

            # Verify notify_pet.mjs ignores dispatched CLI / agent-cast sessions cleanly
            hook_script = PROJECT_ROOT / "hooks" / "notify_pet.mjs"
            env_cli = dict(os.environ, AGY_PET_PORT=str(port), AGENT_CAST_ACTIVE="1")
            cli_payload = json.dumps(
                {
                    "hookEventName": "Stop",
                    "terminationReason": "NO_TOOL_CALL",
                    "conversationId": "conv-cli-ignored",
                    "lastUserInput": "headless agy cli call",
                }
            )
            proc_cli = subprocess.run(
                ["node", str(hook_script)],
                input=cli_payload.encode("utf-8"),
                capture_output=True,
                env=env_cli,
                timeout=5,
            )
            self.assertEqual(proc_cli.returncode, 0)
            self.assertEqual(proc_cli.stdout.decode("utf-8").strip(), "{}")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/sessions", timeout=2) as r:
                sess_after = json.loads(r.read().decode("utf-8"))
                self.assertEqual(sess_after["activeConversationId"], "conv-mcp-test")
                self.assertEqual([s["convId"] for s in sess_after["sessions"]], ["conv-mcp-test"])
        finally:
            server.shutdown()
            server.server_close()

    def test_gemini_cli_default_and_account_quota_env(self) -> None:
        raw_env = {
            "GEMINI_API_KEY": "secret-key",
            "GOOGLE_API_KEY": "secret-google",
            "GOOGLE_GENAI_USE_VERTEXAI": "true",
            "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/sa.json",
            "PATH": "C:\\Windows",
        }
        acc_env = _build_gemini_account_env(raw_env)
        for blocked in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ):
            self.assertNotIn(blocked, acc_env)
        self.assertEqual(acc_env["PATH"], "C:\\Windows")

        opt_in = _build_gemini_account_env({**raw_env, "AGY_PET_GEMINI_USE_API_KEY": "1"})
        self.assertEqual(opt_in["GEMINI_API_KEY"], "secret-key")

        self.assertEqual(_parse_gemini_json_output('{"response": "ok", "error": null}'), "ok")
        with self.assertRaises(RuntimeError):
            _parse_gemini_json_output('{"response": "", "error": "quota exceeded"}')

        ctx = TaskContext(conversation_id="conv-gem", last_user_input="优化启动逻辑", touched_files=["run.py"])
        gemini_json = json.dumps(
            {
                "summary": "Gemini 完成分析",
                "suggestions": [
                    {"title": "补单测", "tag": "测试", "prompt": "补充边界测试"},
                    {"title": "跑冒烟", "tag": "验证", "prompt": "运行离屏冒烟"},
                    {"title": "更新文档", "tag": "文档", "prompt": "同步更新 README"},
                ],
            },
            ensure_ascii=False,
        )
        with mock.patch("app.prompt_engine._run_gemini_prompt", return_value=gemini_json):
            summary, items, src = generate_ai_suggestions_with_status(ctx, backend="gemini")
            self.assertEqual(src, "gemini")
            self.assertEqual(summary, "Gemini 完成分析")
            self.assertEqual(len(items), 3)

        with mock.patch("app.prompt_engine._run_gemini_prompt", return_value="请优先补齐并发测试。"):
            self.assertEqual(optimize_prompt_ai("帮我补测试", ctx, backend="gemini"), "请优先补齐并发测试。")

        with (
            mock.patch("app.prompt_engine._run_gemini_prompt", side_effect=RuntimeError("not logged in")),
            mock.patch("app.prompt_engine._find_codex_cmd", return_value="codex.cmd"),
            mock.patch("app.prompt_engine._run_codex_prompt", return_value=gemini_json),
        ):
            _, _, src_codex = generate_ai_suggestions_with_status(ctx, backend="gemini")
            self.assertEqual(src_codex, "codex")

        with (
            mock.patch("app.prompt_engine._run_gemini_prompt", side_effect=RuntimeError("not logged in")),
            mock.patch("app.prompt_engine._find_codex_cmd", return_value=None),
        ):
            _, items_fb, src_fb = generate_ai_suggestions_with_status(ctx, backend="gemini")
            self.assertEqual(src_fb, "local_fallback")
            self.assertEqual(len(items_fb), 3)

        # Verify SessionQueueManager caches "gemini" and reuses for mode="ai" without re-calling
        store = SessionQueueManager(cache_path=None)
        store.on_task_event(
            next_state="success",
            ctx=TaskContext(conversation_id="conv-q", last_user_input="测试缓存", step_version="v1"),
            is_fresh_completion=True,
            source="watcher",
        )
        ai_calls = 0

        def fake_gemini_gen(_ctx: TaskContext):
            nonlocal ai_calls
            ai_calls += 1
            return "Gemini 账号建议", [PromptSuggestion("标题", "Gemini", "提示词")], "gemini"

        _, _, s1, hit1, found1, _ = store.get_or_compute_suggestions("conv-q", mode="ai", codex_fn=fake_gemini_gen)
        _, _, s2, hit2, found2, _ = store.get_or_compute_suggestions("conv-q", mode="ai", codex_fn=fake_gemini_gen)
        self.assertTrue(found1 and found2)
        self.assertEqual((s1, hit1), ("gemini", False))
        self.assertEqual((s2, hit2), ("gemini", True))
        self.assertEqual(ai_calls, 1)


if __name__ == "__main__":
    unittest.main()
