# Agy Pet Copilot

> Floating desktop pet & multi-session prompt copilot plugin for **Antigravity** (`v0.4.0`, MIT License).  
> 一个随 Antigravity 自动无感启动（零 `cmd` 黑框）的 Windows 透明置顶 AI 副驾桌宠 + Antigravity 官方插件：默认调用 **Gemini CLI（已登录 Google 账号额度）** 生成下一步深度建议与润色提示词，支持多并发任务隔离、按更新弹出缓存队列与 20 条内置提示词库。

---

## 核心特性

1. **多并发任务隔离 + 防抢焦点**
   * 自动监听 `PreInvocation` / `Stop` Hooks 与各对话的 `transcript.jsonl`，每个 `conversationId` 独立保存状态、建议和润色草稿，互不串台。
   * 当你正在某个任务上发消息、点选任务胶囊或在气泡里打字润色时，启动 **15 秒防抢焦点锁**；后台其他任务跑完时只在顶部任务栏亮未读红点与轻提示，绝不强行切走你的画面。
2. **版本化「按更新弹出」建议缓存队列**
   * 提示词建议按 `对话 ID + 步骤版本 + 轮次号` 做版本号绑定并持久化到 `data/session_cache.json`（多端口启动自动隔离为 `session_cache_<port>.json`）。
   * 在多个并发任务间来回切换时，**直接复用队列缓存，零重复查询**；只有当某一个任务真正推进到下一轮或新步骤时，才把那一个任务移出旧缓存并刷新。
3. **顶部任务胶囊与折叠菜单**
   * 气泡顶部展示最近并发任务胶囊（默认展示 3 个，第 4 个起自动收入 `▾ +N` 折叠菜单，支持追踪最多 20 个近期任务）。
4. **内置基础提示词库（6 大场景 · 20 条）**
   * 气泡内切到 **「📚 提示词库」** 即可按场景筛选/关键词搜索「需求对齐、架构优化、审查排错、学习调研、方案决策、深度复盘」，待填部分用 `【...】` 标明，支持一键填入润色器或复制。
5. **默认接入 Gemini CLI 账号额度 + 平滑兜底**
   * 任务完成时的建议生成默认走本地极速规则引擎（零延迟）；点击 **「✨ Gemini 深度建议」** 或 **「✨ Gemini 深度润色」** 时，默认通过无交互 `gemini -p ... -o json` 调用本机 **Gemini CLI**，并自动屏蔽 `GEMINI_API_KEY` / `GOOGLE_API_KEY` 等 API Key 环境变量，**严格消耗你已登录的 Google 账号额度，避免意外产生 API 账单**（右键菜单 `🤖 默认 AI 引擎` 也可切换为 `Codex CLI` 或 `仅本地规则`）。
   * 若本机尚未安装或未登录 Gemini CLI，会自动尝试备选 `codex` CLI，最终平滑降级到本地规则（`local_fallback`），任何情况下都不卡顿报错。
6. **真透明悬浮置顶桌宠**
   * 独立 PySide6 透明窗口（拖拽、双屏鼠标所在屏幕自动定位、防遮挡、8×6 WebP 序列帧与 6 分区触控反馈）。

---

## 环境要求

- **操作系统**：Windows 10 / 11
- **Python**：`>=3.11, <3.14`（推荐 `Python 3.12`）
- **Node.js**：用于运行 Antigravity 生命周期 Hook（`hooks/notify_pet.mjs`）与内置 MCP 服务（`mcp/server.mjs`）
- **可选 AI 引擎（推荐 Gemini CLI）**：
  ```powershell
  npm install -g @google/gemini-cli
  gemini   # 首次运行选择 "Login with Google" 即可使用个人 Google 账号额度
  ```
- **Python 依赖**：见 [requirements.txt](requirements.txt)（`PySide6-Essentials`、`Pillow`）

---

## 安装与接入 Antigravity 插件

### 方式 A：直接克隆到 Antigravity 插件目录（推荐）

```powershell
git clone https://github.com/samsaccount/agy-pet-copilot.git "$env:USERPROFILE\.gemini\config\plugins\agy-pet-copilot"
cd "$env:USERPROFILE\.gemini\config\plugins\agy-pet-copilot"
.\install.ps1
```

### 方式 B：克隆到任意目录并自动同步插件

```powershell
git clone https://github.com/samsaccount/agy-pet-copilot.git
cd .\agy-pet-copilot
.\install.ps1
```

`install.ps1` 会自动完成：
1. 检测 Python `3.11–3.13` 并创建 `.venv` 安装依赖；
2. 按需拉取示例雪碧图与音效素材（可加 `-SkipAssets` 跳过）；
3. 若当前不在 `~/.gemini/config/plugins/agy-pet-copilot`，自动把 `plugin.json`、`hooks.json`、`hooks/notify_pet.mjs`、`skills/agy-pet-copilot/SKILL.md` 和 `assets/logo.svg` 同步到 Antigravity 插件目录（可加 `-SkipPluginSync` 跳过）。

完成后，在 Antigravity 的 Customizations 页面确认启用 **`agy-pet-copilot`**（热加载即时生效）。

---

## 零黑框伴随 Antigravity 自动启动

装好一次后，**以后打开 Antigravity 桌宠会自动静默拉起，再也不用手动双击 `start.bat`，也不会闪出黑色控制台窗口**：

- **双通道伴随启动**：Antigravity 加载插件时会自动拉起内置 MCP 服务（`mcp/server.mjs`），并在 `SessionStart` / `PreInvocation` / `Stop` 时触发 Hook（`hooks/notify_pet.mjs`）；两者都会通过纯 Node 启动器（`hooks/pet_launcher.mjs`）直接以无窗口模式拉起 `pythonw.exe run.py`，**完全不经过 `cmd.exe` 或批处理黑框**。
- **可控可退出**：右键桌宠可随时开关 **「🚀 随 Antigravity 自动启动」**；当你手动点击 **「🚪 退出桌宠」** 后，当前这次 Antigravity 会话内不会强行反复拉起，直到你重启 Antigravity 或手动呼出。
- **内置 MCP 工具**：在对话中也可通过 MCP 工具 `show_pet_bubble` / `get_pet_sessions` 直接唤醒桌宠或查看并发任务队列。
- **手动静默兜底**：双击根目录 **`start_silent.vbs`** 同样零黑框启动；需要排错日志时再用 `.\start.bat --console --demo-bubble`。

---

## 本地 HTTP API（默认 `127.0.0.1:19831`）

可通过环境变量 `AGY_PET_PORT` 或启动参数 `--port` 覆盖端口：

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /health` | 存活探测与当前快照 |
| `GET /api/state` | 获取当前焦点任务的上下文与建议 |
| `GET /api/sessions` | 获取所有并发任务队列（只读，不触发生成） |
| `POST /api/hook-event` | 接收 Antigravity `PreInvocation` / `Stop` Hook 事件 |
| `POST /api/select-session` | 切换当前焦点对话并加 15s 防抢焦点锁 |
| `POST /api/suggest` | 获取或刷新指定任务的下一步建议（`local` / `ai` / `gemini` / `codex`） |
| `POST /api/optimize` | 润色一段输入提示词（`local` / `ai` / `gemini` / `codex`） |
| `GET /api/prompts?scene=...&q=...` | 按场景和关键词检索内置 20 条提示词库 |
| `POST /api/show` | 唤起或聚焦桌面气泡 |

---

## 插件目录结构

```text
agy-pet-copilot/
├── plugin.json                      # Antigravity 插件清单
├── hooks.json                       # SessionStart / PreInvocation / Stop Hook
├── mcp_config.json                  # Antigravity MCP 服务配置（随宿主自动拉起）
├── hooks/
│   ├── notify_pet.mjs               # 轻量 fail-open Hook 转发 + 自动拉起
│   └── pet_launcher.mjs             # 零黑框 pythonw.exe 直接拉起与防抖控制
├── mcp/server.mjs                   # 轻量 stdio MCP 服务（show_pet_bubble / get_pet_sessions）
├── skills/agy-pet-copilot/SKILL.md  # Antigravity Agent Skill 说明
├── assets/logo.svg                  # 插件矢量图标
├── app/                             # PySide6 桌宠、状态队列、Watcher 与 HTTP 服务
├── tests/test_core.py               # 核心单测与集成测试
├── install.ps1                      # Windows 一键初始化、runtime.json 与插件同步
├── fetch_hakimi_assets.ps1          # 按需拉取第三方示例动画与音效脚本
├── start_silent.vbs                 # 手动无黑框静默启动脚本
├── start.bat                        # 带控制台调试 / 冒烟测试入口
└── .github/workflows/ci.yml         # Windows CI 自动校验与测试
```

---

## 运行测试

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests -v
node --check hooks/notify_pet.mjs
```

---

## 第三方素材声明与开源协议

- **代码协议**：本项目自身代码、插件配置与内置提示词库结构基于 [MIT License](LICENSE) 开源。
- **动画与音效素材声明**：本项目仓库**不包含**第三方角色动画与音频二进制文件。示例素材引用自上游开源项目 [`hillarybeasley8876-dot/antigravity-hakimi-theme`](https://github.com/hillarybeasley8876-dot/antigravity-hakimi-theme)，仅在用户主动运行 `install.ps1` 或 `fetch_hakimi_assets.ps1` 时于本地按需拉取；你也可以随时将遵循相同 `manifest.json` 结构的自定义角色包放入 `assets/` 并用 `--assets-dir` 指定加载。
