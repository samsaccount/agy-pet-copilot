# Changelog

All notable changes to **Agy Pet Copilot** are documented in this file.

## [0.3.0] - 2026-12-11

### Added
- **Zero-Click Silent Auto-Start with Antigravity**: Added plugin MCP server (`mcp_config.json`, `mcp/server.mjs`), `SessionStart` hook (`hooks.json`, `hooks/notify_pet.mjs`), and pure Node zero-console spawner (`hooks/pet_launcher.mjs`) that launches `pythonw.exe run.py` with `windowsHide: true` and `stdio: "ignore"` — completely eliminating manual `start.bat` clicks and Windows `cmd` console flashes.
- **MCP Companion Tools**: Exposed `show_pet_bubble` and `get_pet_sessions` via the plugin's stdio MCP server.
- **Smart Auto-Start Guard & Silent Manual Launcher**: Added `🚀 随 Antigravity 自动启动` toggle in the pet context menu (`PetPrefs.auto_start`), same-session manual exit suppression (`data/autostart_state.json`), and `start_silent.vbs` for zero-console standalone launch.

## [0.2.0] - 2026-12-11

### Added
- **Official Antigravity Plugin Bundle**: Added `plugin.json`, `hooks.json`, `hooks/notify_pet.mjs`, `skills/agy-pet-copilot/SKILL.md`, `assets/logo.svg`, `install.ps1`, `LICENSE` (MIT), and GitHub Actions CI.
- **Multi-Session Isolation & Versioned Cache Queue** (`app/session_store.py`): Tracks up to 20 concurrent conversations with persistent atomic cache (`data/session_cache.json`, isolated per `--port`), keyed by conversation + step version + turn ID. Switching sessions reuses cached suggestions without re-querying; entries are popped only when that conversation genuinely updates.
- **Anti-Focus-Stealing & Task Pills UI** (`app/bubble_widget.py`, `app/pet_window.py`): 15s focus lock on Hook `PreInvocation`, user transcript input, session pin, and bubble typing; top task pills (first 3 visible + `▾ +N` overflow menu); per-conversation prompt optimizer drafts and `codex` in-flight dedup.
- **Built-in Prompt Library** (`app/builtin_prompts.json`): Added 20 curated, deduplicated reusable prompts across 6 scenes with placeholders (`【...】`), plus the `📚 提示词库` bubble tab and `GET /api/prompts`.

### Fixed
- Resolved 16 adversarial review findings from Codex (`codex` CLI review): multi-port cache isolation, pop-on-update persistence, same-state step progression tracking, stale async/Qt snapshot sequence guards, accurate `codex` vs `local_fallback` attribution, pending status while tasks are running, and `404` on unknown session IDs.

## [0.1.0] - 2026-12-10

### Added
- Initial Windows transparent always-on-top desktop pet using PySide6 + Pillow 8×6 sprite sheet animation and physics (`app/pet_window.py`, `app/sprite_engine.py`).
- Dual-channel Antigravity listener (`PreInvocation` / `Stop` hooks + `transcript.jsonl` polling) and floating suggestion/optimizer bubble (`app/local_server.py`, `app/transcript_watcher.py`, `app/prompt_engine.py`).
