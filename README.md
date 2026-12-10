# tool-agy-pet-copilot

Windows 透明置顶悬浮桌宠 + Antigravity 下一步提示词优化助手（v0.1.0 样品）。

## 核心能力
- **真透明悬浮置顶**：独立 Windows 透明窗口（可拖拽到桌面任意位置、自动防遮挡，不依赖注入 Antigravity）。
- **双通道状态感知**：
  1. 官方 Antigravity 插件 `agy-pet-copilot`（`PreInvocation` / `Stop` Hooks）毫秒级通知；
  2. 后台增量监听 `~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl` 兜底。
- **任务完成自动弹优化提示词气泡**：
  - 本地极速规则引擎生成 3 条结合本轮上下文的下一步建议（零 API 消耗）；
  - 可选点击 **「✨ GPT 深度建议」** 调用本机 `codex exec` 产出定制提示词。
- **内置提示词润色器**：把随手输入的一句大白话结构化/深度润色成高质量指令，一键复制回填 Antigravity。
- **动态交互**：8×6 WebP 序列帧切片 + 跨状态溶解过渡 + 眨眼呼吸 + 6 分区触控 + 拖拽倾斜与落地弹跳 + 四角星粒子。
  > 说明：当前样品暂用 `antigravity-hakimi-theme` 的雪碧图与音效作为动画模型，后续可直接替换为自研 Gemini 娘角色图组。

## 环境要求
- Windows 10 / 11
- Python `>=3.11, <3.14`（实测 `Python 3.12.10`）
- 依赖见 `requirements.txt`（`PySide6-Essentials`、`Pillow`）

## 启动方式
- 双击 `start.bat` 无黑框后台启动桌宠
- 调试启动（带控制台日志）：`start.bat --console --demo-bubble`
- 查看全部 CLI 参数：`py -3.12 run.py --help`
