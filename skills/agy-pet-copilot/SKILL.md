---
name: agy-pet-copilot
description: Inspect and interact with the local Agy Pet Copilot desktop companion over localhost HTTP (`127.0.0.1:19831` by default): check concurrent Antigravity tasks, query or switch the active session's cached next-step prompt suggestions, run the prompt optimizer, search the 20-item built-in prompt library, or troubleshoot/start the Windows desktop pet.
---

# Agy Pet Copilot Skill

Use this skill when the user asks about their floating **Agy Pet Copilot** companion, concurrent task status/suggestions, cached prompt queue, built-in prompt library, prompt optimization, or installation/launch troubleshooting.

## Local HTTP API (`http://127.0.0.1:${AGY_PET_PORT:-19831}`)

The desktop pet exposes a localhost-only HTTP server (`AGY_PET_PORT` defaults to `19831`). Every endpoint accepts and returns UTF-8 JSON.

| Method & Path | Purpose | Notes |
| :--- | :--- | :--- |
| `GET /health` | Liveness check + active snapshot | Returns `{"ok": true, ...}` |
| `GET /api/state` | Active conversation snapshot & cached suggestions | Includes `activeConversationId`, `sessions`, `suggestions`, `suggestionSource`, `cacheReused`, `hasCache` |
| `GET /api/sessions` | List all tracked concurrent conversations | Read-only; does **not** trigger suggestion generation |
| `POST /api/select-session` | Switch active task & acquire 15s anti-focus-steal pin | Body: `{"conversationId": "<id>"}` (`404` if unknown) |
| `POST /api/suggest` | Fetch cached or generate next-step suggestions | Body: `{"mode": "local"\|"ai"\|"gemini"\|"codex", "conversationId": "<id>", "force": false}` (`404` if unknown) |
| `POST /api/optimize` | Polish a rough prompt using local rules or AI CLI | Body: `{"text": "...", "mode": "local"\|"ai"\|"gemini"\|"codex", "conversationId": "<id>"}` |
| `GET /api/prompts?scene=<scene>&q=<query>` | Search the built-in 20-prompt library (6 scenes) | `scene=全部` returns all scenes |
| `POST /api/show` | Bring the desktop pet and bubble into view | Empty JSON body `{}` |

### Quick PowerShell Queries

```powershell
$port = if ($env:AGY_PET_PORT) { $env:AGY_PET_PORT } else { 19831 }
$base = "http://127.0.0.1:$port"

# Check status and concurrent task queue
Invoke-RestMethod "$base/api/sessions"

# Optimize a draft prompt locally for the active task
Invoke-RestMethod -Method Post "$base/api/optimize" `
  -ContentType "application/json" `
  -Body '{"text":"帮我排查并发更新覆盖问题","mode":"local"}'
```

## Concurrent Task & Cache Queue Rules

1. Each `conversationId` keeps its own task state, suggestions, and optimizer draft.
2. Suggestions are keyed by `conversationId + step_version + turn_id + turn_seq`. Switching tasks via `POST /api/select-session` reuses cached entries without re-querying (`cacheReused: true`), and only pops that conversation's cache entry when that specific task advances to a new turn or step version.
3. While a task is still running (`work_state` in active states) and has no completed-turn cache yet, `suggestionSource` is `"pending"`. Wait for `Stop` / completion before forcing generation unless the user explicitly asks.

## Installation & Launch (Windows Companion)

If `GET /health` fails (connection refused), you can either call the MCP tool `show_pet_bubble` (which starts it silently and opens the bubble) or set up auto-start:

1. From the plugin directory (`~/.gemini/config/plugins/agy-pet-copilot` or a cloned repo), run one-time setup:
   ```powershell
   .\install.ps1
   ```
   This sets up `.venv`, optionally fetches sample sprite/audio assets via `fetch_hakimi_assets.ps1`, syncs the Antigravity hook + MCP + skill bundle, and writes gitignored `runtime.json`.
2. **Automatic silent launch with Antigravity**: Once enabled, Antigravity's plugin MCP server (`mcp/server.mjs`) and `SessionStart`/`PreInvocation`/`Stop` hooks automatically spawn `pythonw.exe run.py` cleanly in the background with **zero cmd window**.
   - Right-click the pet -> **「🚀 随 Antigravity 自动启动」** toggles this behavior (`prefs.json`).
   - Manually choosing **「🚪 退出桌宠」** suppresses auto-respawn for that same Antigravity session until Antigravity restarts (or `show_pet_bubble` / manual launch is invoked).
3. **Manual launch**:
   - Silent floating desktop mode (no black window): double-click `start_silent.vbs`
   - Console diagnostic mode: `start.bat --console --demo-bubble`
   - Self-check without GUI window: `$env:QT_QPA_PLATFORM="offscreen"; cmd /c "start.bat --console --smoke-test"`

## Troubleshooting

- **Hooks not reaching the pet**: Verify `agy-pet-copilot` is enabled in Antigravity Customizations and `AGY_PET_PORT` matches if you launched `run.py --port <PORT>`.
- **Default AI backend is Gemini CLI (logged-in Google account quota)**: Set up with `npm install -g @google/gemini-cli` then run `gemini` once and choose **Login with Google**. The pet strips `GEMINI_API_KEY` / `GOOGLE_API_KEY` / `GOOGLE_GENAI_USE_VERTEXAI` / `GOOGLE_APPLICATION_CREDENTIALS` by default so Gemini CLI strictly uses your Google account OAuth quota rather than paid API keys. Right-click the pet -> **「🤖 默认 AI 引擎」** to switch between `gemini`, `codex`, and `local`.
- **No `gemini` or `codex` CLI installed/logged in**: `"ai"` falls back to `codex` (if present) and then local rules (`suggestionSource: "local_fallback"`) without breaking the UI.
- **Note on GUI desktop isolation**: In headless or sandboxed agent sessions, launching `start.bat` runs in an isolated session rather than the user's interactive desktop; instruct the user to double-click `start.bat` directly when they want the live desktop window.
