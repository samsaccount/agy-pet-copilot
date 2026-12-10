"""End-to-end unit & integration tests for tool-agy-pet-copilot."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENV_SITE = PROJECT_ROOT / ".venv" / "Lib" / "site-packages"
if VENV_SITE.exists() and str(VENV_SITE) not in sys.path:
    sys.path.insert(0, str(VENV_SITE))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import DEFAULT_ASSETS_DIR  # noqa: E402
from app.local_server import PetStateHub, create_http_server  # noqa: E402
from app.prompt_engine import generate_local_suggestions, optimize_prompt_local  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
