"""Next-prompt suggestion generator & prompt optimizer (local fast + Codex CLI deep)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.transcript_watcher import TaskContext

BUILTIN_PROMPTS_PATH = Path(__file__).resolve().parent / "builtin_prompts.json"


@dataclass
class PromptSuggestion:
    """One clickable follow-up or built-in prompt card displayed inside the pet bubble."""

    title: str
    tag: str
    prompt: str
    reason: str = ""
    scene: str = ""
    source: str = ""


def load_builtin_prompts(path: Path = BUILTIN_PROMPTS_PATH) -> list[PromptSuggestion]:
    """Load the curated built-in prompt library from JSON."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        items: list[PromptSuggestion] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "").strip()
            prompt = str(entry.get("prompt") or "").strip()
            if not title or not prompt:
                continue
            items.append(
                PromptSuggestion(
                    title=title,
                    tag=str(entry.get("tag") or entry.get("scene") or "模板").strip(),
                    prompt=prompt,
                    reason=str(entry.get("reason") or "").strip(),
                    scene=str(entry.get("scene") or "").strip(),
                    source=str(entry.get("source") or "").strip(),
                )
            )
        return items
    except Exception:
        return []


def list_prompt_scenes(items: list[PromptSuggestion]) -> list[str]:
    """Return unique scene categories in their original curated order."""
    scenes: list[str] = []
    for item in items:
        if item.scene and item.scene not in scenes:
            scenes.append(item.scene)
    return scenes


def filter_builtin_prompts(
    items: list[PromptSuggestion],
    scene: str = "全部",
    query: str = "",
) -> list[PromptSuggestion]:
    """Filter built-in prompts by scene category and case-insensitive keyword."""
    q = (query or "").strip().lower()
    want_scene = (scene or "").strip()
    out: list[PromptSuggestion] = []
    for item in items:
        if want_scene and want_scene != "全部" and item.scene != want_scene:
            continue
        if q:
            haystack = "\n".join((item.title, item.scene, item.tag, item.reason, item.prompt, item.source)).lower()
            if q not in haystack:
                continue
        out.append(item)
    return out


def _short_topic(ctx: TaskContext) -> str:
    raw = (ctx.last_user_input or "").strip().splitlines()[0] if ctx.last_user_input else ""
    if not raw:
        return "当前任务"
    return raw[:26] + ("…" if len(raw) > 26 else "")


def generate_local_suggestions(ctx: TaskContext | None) -> tuple[str, list[PromptSuggestion]]:
    """Generate 3 context-aware next-step prompt suggestions in <5ms without API calls."""
    if ctx is None:
        ctx = TaskContext()

    topic = _short_topic(ctx)
    tools_joined = " ".join(ctx.recent_tools).lower()
    user_lower = (ctx.last_user_input or "").lower()
    files_str = "、".join(PathName(p) for p in ctx.touched_files[:3])

    did_edit = any(k in tools_joined for k in ("edit", "write", "apply_edits"))
    did_cmd = any(k in tools_joined for k in ("run_command", "run_checks"))
    did_ui = any(
        k in (user_lower + " " + " ".join(ctx.touched_files).lower())
        for k in (".html", ".css", ".vue", ".tsx", ".jsx", "ui", "界面", "页面", "动效", "样式", "组件", "桌宠")
    )
    did_test_talk = any(k in user_lower for k in ("test", "pytest", "unittest", "测试", "报错", "error", "bug"))

    suggestions: list[PromptSuggestion] = []

    if ctx.has_error or ctx.work_state == "error":
        summary = f"「{topic}」遇到异常中断"
        err_hint = f"（{ctx.error_detail[:60]}）" if ctx.error_detail else ""
        suggestions.append(
            PromptSuggestion(
                title="定位根因并给出最小修复方案",
                tag="排错",
                prompt=f"请先分析刚才报错的根本原因{err_hint}，只修改最关键的地方并重新跑一遍验证命令。",
            )
        )
        suggestions.append(
            PromptSuggestion(
                title="补充回归测试防止复现",
                tag="防护",
                prompt="修复完上面的错误后，请补一条针对该边界异常的自动化测试用例并确认全部通过。",
            )
        )
        suggestions.append(
            PromptSuggestion(
                title="如果受环境限制，请列出绕行方案",
                tag="备选",
                prompt="如果当前报错受限于本机权限或依赖版本，请直白说明卡点和替代方案，不要反复试错。",
            )
        )
        return summary, suggestions

    if did_edit:
        scope_note = f"（重点看 {files_str}）" if files_str else ""
        summary = f"「{topic}」改动已完成"
        if not did_cmd or not did_test_talk:
            suggestions.append(
                PromptSuggestion(
                    title="补充单元测试并跑通边界验证",
                    tag="推荐",
                    prompt=f"请为刚才的改动{scope_note}补充核心单元测试，覆盖正常路径与异常边界，并在终端实跑确认全部通过。",
                )
            )
        else:
            suggestions.append(
                PromptSuggestion(
                    title="再做一轮边缘场景压力核验",
                    tag="推荐",
                    prompt=f"针对刚才改动的模块{scope_note}，再自检一轮空值、超时、中文路径和重复调用等边缘场景。",
                )
            )

        if did_ui:
            suggestions.append(
                PromptSuggestion(
                    title="走查视觉细节与交互响应",
                    tag="体验",
                    prompt="请从真实用户视角检查刚才的界面布局、文案清晰度、高 DPI 适配与异常提示是否到位。",
                )
            )
        else:
            suggestions.append(
                PromptSuggestion(
                    title="审查代码质量与潜在回归风险",
                    tag="审查",
                    prompt=f"请审查本次改动{scope_note}的错误处理、逻辑重复和资源释放问题，发现问题直接精简修复。",
                )
            )

        suggestions.append(
            PromptSuggestion(
                title="核对 git diff 并整理本地提交",
                tag="收尾",
                prompt="请检查当前 git status 与 git diff，确认无临时文件残留后，按规范 commit message 完成本地提交。",
            )
        )
        return summary, suggestions

    if ctx.last_user_input:
        summary = f"「{topic}」本轮已回复"
        suggestions.append(
            PromptSuggestion(
                title="直接按上面方案落地成可运行原型",
                tag="推荐",
                prompt="按上面确认的方案直接动手实现一个最小可运行版本，并跑通端到端冒烟验证。",
            )
        )
        suggestions.append(
            PromptSuggestion(
                title="拆出风险点与下一步执行清单",
                tag="梳理",
                prompt="把刚才的结论拆成 3~5 步可执行清单，标注每一步的验收标准和最容易踩坑的地方。",
            )
        )
        suggestions.append(
            PromptSuggestion(
                title="用更直白的语言压缩成一句话总结",
                tag="精简",
                prompt="用三句大白话总结当前方案的优缺点和拍板建议，去掉多余技术术语。",
            )
        )
        return summary, suggestions

    return "等待你的下一条指令", [
        PromptSuggestion(
            title="审查当前工作区最近的改动",
            tag="推荐",
            prompt="查看当前工作区最近的 git status 和变更内容，告诉我哪些地方还没测试或可以优化。",
        ),
        PromptSuggestion(
            title="跑一遍项目的自动化测试",
            tag="测试",
            prompt="运行当前项目的测试套件，汇总通过率，如果有失败用例直接定位原因。",
        ),
        PromptSuggestion(
            title="梳理当前任务下一步优先级",
            tag="规划",
            prompt="结合当前目录结构和进度，列出接下来最值得优先完成的 3 件事。",
        ),
    ]


def PathName(raw: str) -> str:
    norm = raw.replace("\\", "/").rstrip("/")
    return norm.split("/")[-1] if "/" in norm else norm


def optimize_prompt_local(raw_text: str, ctx: TaskContext | None = None) -> str:
    """Instantly structure a casual instruction into a crisp, high-signal Antigravity prompt."""
    cleaned = " ".join((raw_text or "").strip().split())
    if not cleaned:
        return ""

    context_hint = ""
    if ctx and ctx.touched_files:
        names = "、".join(PathName(p) for p in ctx.touched_files[:3])
        context_hint = f"\n- **关联上下文**：优先结合近期涉及的文件（{names}）推进，保持现有风格一致。"
    elif ctx and ctx.last_user_input:
        context_hint = f"\n- **延续上下文**：承接上一轮主题「{_short_topic(ctx)}」，不要推翻已确认设计。"

    needs_test = any(k in cleaned.lower() for k in ("写", "改", "加", "修", "做", "实现", "重构", "优化", "fix", "add", "build"))
    verify_line = (
        "改动完成后必须在本机真实环境跑通测试或冒烟验证，并汇报实测输出。"
        if needs_test
        else "结论需基于实际读取到的文件或命令输出，不确定的点明确标出。"
    )

    return (
        f"请帮我完成以下目标：\n"
        f"- **核心目标**：{cleaned}{context_hint}\n"
        f"- **执行要求**：先定位相关文件再动手；尽量复用现有模块，保持改动克制清晰。\n"
        f"- **完成标准**：{verify_line}"
    )


def _find_gemini_cmd() -> str | None:
    return shutil.which("gemini.cmd") or shutil.which("gemini.ps1") or shutil.which("gemini")


def _build_gemini_account_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Prepare env so Gemini CLI strictly uses logged-in Google account OAuth quota by default."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONUTF8"] = "1"
    if env.get("AGY_PET_GEMINI_USE_API_KEY") != "1":
        for key in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ):
            env.pop(key, None)
    return env


def _parse_gemini_json_output(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        raise RuntimeError("gemini CLI 返回空输出")
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            payload = json.loads(text[start : end + 1])
            if isinstance(payload, dict):
                err = payload.get("error")
                if err:
                    raise RuntimeError(f"gemini error: {str(err)[:200]}")
                resp = payload.get("response")
                if isinstance(resp, str) and resp.strip():
                    return resp.strip()
        except json.JSONDecodeError:
            pass
    return text


def _run_gemini_prompt(prompt: str, timeout_sec: int = 60) -> str:
    gemini_bin = _find_gemini_cmd()
    if not gemini_bin:
        raise RuntimeError("未检测到本机 gemini CLI")

    headless_instruction = "Follow the instructions provided on stdin strictly."
    if gemini_bin.lower().endswith(".ps1"):
        cmd = [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            f"$input | & gemini -p '{headless_instruction}' -o json",
        ]
    else:
        cmd = [gemini_bin, "-p", headless_instruction, "-o", "json"]

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        cmd,
        input=prompt.encode("utf-8"),
        capture_output=True,
        timeout=timeout_sec,
        env=_build_gemini_account_env(),
        creationflags=creation_flags,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"gemini exit={proc.returncode}: {err[:200]}")
    out = proc.stdout.decode("utf-8", errors="ignore").strip()
    return _parse_gemini_json_output(out)


def _find_codex_cmd() -> str | None:
    return shutil.which("codex.cmd") or shutil.which("codex.ps1") or shutil.which("codex")


def _run_codex_prompt(prompt: str, timeout_sec: int = 60) -> str:
    codex_bin = _find_codex_cmd()
    if not codex_bin:
        raise RuntimeError("未检测到本机 codex CLI")

    if codex_bin.lower().endswith(".ps1"):
        cmd = [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            "$input | & codex exec --ephemeral --skip-git-repo-check -s read-only -",
        ]
    else:
        cmd = [codex_bin, "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-"]

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        cmd,
        input=prompt.encode("utf-8"),
        capture_output=True,
        timeout=timeout_sec,
        creationflags=creation_flags,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"codex exec exit={proc.returncode}: {err[:200]}")
    out = proc.stdout.decode("utf-8", errors="ignore").strip()
    if not out:
        raise RuntimeError("codex exec 返回空输出")
    return out


def _build_suggest_meta_prompt(ctx: TaskContext | None) -> str:
    if ctx is None:
        ctx = TaskContext()
    ctx_blob = json.dumps(
        {
            "work_state": ctx.work_state,
            "last_user_input": ctx.last_user_input[:400],
            "last_assistant_reply": ctx.last_assistant_reply[:500],
            "recent_tools": ctx.recent_tools,
            "touched_files": ctx.touched_files,
            "has_error": ctx.has_error,
            "error_detail": ctx.error_detail[:200],
        },
        ensure_ascii=False,
    )
    return (
        "Do not run shell commands. You are helping a developer inside Google Antigravity IDE.\n"
        "Based on the conversation context JSON below, return ONLY valid JSON (no markdown fences) with:\n"
        '{"summary": "<one concise Chinese status <=20 chars>", '
        '"suggestions": [{"title": "<short Chinese action <=16 chars>", "tag": "<2-3 chars>", "prompt": "<ready-to-send Chinese prompt>"}]}\n'
        "Provide exactly 3 high-value next prompts tailored to what was just done.\n"
        f"Context:\n{ctx_blob}\n"
    )


def _parse_suggestions_json(
    raw: str,
    default_summary: str = "AI 深度建议就绪",
    default_tag: str = "AI",
) -> tuple[str, list[PromptSuggestion]]:
    text = (raw or "").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    data = json.loads(text)
    summary = str(data.get("summary") or default_summary).strip()
    items: list[PromptSuggestion] = []
    for entry in (data.get("suggestions") or [])[:3]:
        if isinstance(entry, dict) and entry.get("prompt"):
            items.append(
                PromptSuggestion(
                    title=str(entry.get("title") or "下一步优化")[:28],
                    tag=str(entry.get("tag") or default_tag)[:6],
                    prompt=str(entry["prompt"]).strip(),
                )
            )
    if not items:
        raise ValueError("No valid suggestions in JSON output")
    return summary, items


def generate_gemini_suggestions_with_status(
    ctx: TaskContext | None,
    timeout_sec: int = 60,
) -> tuple[str, list[PromptSuggestion], str]:
    """Ask local Gemini CLI (account quota) for 3 follow-up prompts."""
    if ctx is None:
        ctx = TaskContext()
    meta_prompt = _build_suggest_meta_prompt(ctx)
    try:
        raw = _run_gemini_prompt(meta_prompt, timeout_sec=timeout_sec)
        summary, items = _parse_suggestions_json(raw, default_summary="Gemini 深度建议就绪", default_tag="Gemini")
        return summary, items, "gemini"
    except Exception:
        pass
    fb_summary, fb_items = generate_local_suggestions(ctx)
    return fb_summary, fb_items, "local_fallback"


def generate_codex_suggestions_with_status(
    ctx: TaskContext | None,
    timeout_sec: int = 60,
) -> tuple[str, list[PromptSuggestion], str]:
    """Ask local Codex CLI for 3 follow-up prompts, returning actual source ('codex'|'local_fallback')."""
    if ctx is None:
        ctx = TaskContext()
    meta_prompt = _build_suggest_meta_prompt(ctx)
    try:
        raw = _run_codex_prompt(meta_prompt, timeout_sec=timeout_sec)
        summary, items = _parse_suggestions_json(raw, default_summary="AI 深度建议就绪", default_tag="AI")
        return summary, items, "codex"
    except Exception:
        pass
    fb_summary, fb_items = generate_local_suggestions(ctx)
    return fb_summary, fb_items, "local_fallback"


def generate_ai_suggestions_with_status(
    ctx: TaskContext | None,
    backend: str = "gemini",
    timeout_sec: int = 60,
) -> tuple[str, list[PromptSuggestion], str]:
    """Generate deep suggestions using preferred backend (default: Gemini CLI logged-in account)."""
    if ctx is None:
        ctx = TaskContext()
    mode = (backend or "gemini").strip().lower()
    if mode == "local":
        s, items = generate_local_suggestions(ctx)
        return s, items, "local"
    if mode == "codex":
        return generate_codex_suggestions_with_status(ctx, timeout_sec=timeout_sec)

    summary, items, src = generate_gemini_suggestions_with_status(ctx, timeout_sec=timeout_sec)
    if src == "gemini":
        return summary, items, src

    if os.environ.get("AGY_PET_STRICT_GEMINI") != "1" and _find_codex_cmd():
        c_summary, c_items, c_src = generate_codex_suggestions_with_status(ctx, timeout_sec=timeout_sec)
        if c_src == "codex":
            return c_summary, c_items, c_src

    return summary, items, "local_fallback"


def generate_codex_suggestions(
    ctx: TaskContext | None,
    timeout_sec: int = 60,
) -> tuple[str, list[PromptSuggestion]]:
    """Ask local Codex CLI to craft 3 tailored follow-up prompts; falls back to local on error."""
    summary, items, _src = generate_codex_suggestions_with_status(ctx, timeout_sec=timeout_sec)
    return summary, items


def _build_optimize_meta_prompt(cleaned: str, ctx: TaskContext | None) -> str:
    ctx_hint = ""
    if ctx and (ctx.last_user_input or ctx.touched_files):
        ctx_hint = (
            f"\nRecent task: {ctx.last_user_input[:240]}"
            f"\nTouched files: {', '.join(ctx.touched_files[:4])}"
        )
    return (
        "Do not run shell commands. Rewrite the user's rough Chinese request into a clear, actionable, "
        "concise prompt for an AI coding assistant (keep it in Chinese, preserve intent, add clear scope and "
        "verification expectation without bloating). Reply ONLY with the rewritten prompt text.\n"
        f"Rough prompt: {cleaned}{ctx_hint}\n"
    )


def optimize_prompt_gemini(
    raw_text: str,
    ctx: TaskContext | None = None,
    timeout_sec: int = 60,
) -> str:
    """Use local Gemini CLI (logged-in Google account) to rewrite a rough prompt; raises on failure."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return ""
    meta_prompt = _build_optimize_meta_prompt(cleaned, ctx)
    return _run_gemini_prompt(meta_prompt, timeout_sec=timeout_sec)


def optimize_prompt_codex(
    raw_text: str,
    ctx: TaskContext | None = None,
    timeout_sec: int = 60,
) -> str:
    """Use local Codex CLI to rewrite a rough prompt into a crystal-clear prompt; falls back locally."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return ""
    meta_prompt = _build_optimize_meta_prompt(cleaned, ctx)
    try:
        return _run_codex_prompt(meta_prompt, timeout_sec=timeout_sec)
    except Exception:
        return optimize_prompt_local(cleaned, ctx)


def optimize_prompt_ai(
    raw_text: str,
    ctx: TaskContext | None = None,
    backend: str = "gemini",
    timeout_sec: int = 60,
) -> str:
    """Optimize prompt with preferred backend (default: Gemini CLI logged-in account -> optional codex -> local)."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return ""
    mode = (backend or "gemini").strip().lower()
    if mode == "local":
        return optimize_prompt_local(cleaned, ctx)
    if mode == "codex":
        return optimize_prompt_codex(cleaned, ctx, timeout_sec=timeout_sec)

    try:
        out = optimize_prompt_gemini(cleaned, ctx, timeout_sec=timeout_sec)
        if out.strip():
            return out.strip()
    except Exception:
        pass

    if os.environ.get("AGY_PET_STRICT_GEMINI") != "1" and _find_codex_cmd():
        try:
            meta_prompt = _build_optimize_meta_prompt(cleaned, ctx)
            out = _run_codex_prompt(meta_prompt, timeout_sec=timeout_sec)
            if out.strip():
                return out.strip()
        except Exception:
            pass

    return optimize_prompt_local(cleaned, ctx)
