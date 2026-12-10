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

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENV_SITE = PROJECT_ROOT / ".venv" / "Lib" / "site-packages"
if VENV_SITE.exists() and str(VENV_SITE) not in sys.path:
    sys.path.insert(0, str(VENV_SITE))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import DEFAULT_ASSETS_DIR, PetPrefs  # noqa: E402
from app.local_server import PetStateHub, create_http_server  # noqa: E402
from app.prompt_engine import (  # noqa: E402
    filter_builtin_prompts,
    generate_local_suggestions,
    list_prompt_scenes,
    load_builtin_prompts,
    optimize_prompt_local,
)
from app.sprite_engine import SpriteEngine, slice_webp_sheet  # noqa: E402
from app.transcript_watcher import TaskContext, parse_transcript_context  # noqa: E402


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

            # 2. Invoke the Antigravity hook script against running server
            hook_script = Path.home() / ".gemini" / "config" / "plugins" / "agy-pet-copilot" / "hooks" / "notify_pet.mjs"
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
        env_down = dict(os.environ, AGY_PET_PORT="19999")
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
        self.assertTrue(sheet.exists(), f"Missing hakimi sprite asset: {sheet}")
        frames = slice_webp_sheet(sheet, cols=8, rows=6, target_size=(300, 200))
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


if __name__ == "__main__":
    unittest.main()
