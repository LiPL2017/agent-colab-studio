---
name: codex
description: Use when collaborating with OpenAI Codex CLI to conduct peer code review, architecture validation, design/plan auditing, or multi-turn technical discussions.
---

# Collaborating with Codex CLI (双 Agent 联合核对与审查)

## Overview

本技能规范了主 Agent（如 Antigravity / Gemini CLI）与本地安装的 **OpenAI Codex CLI** 进行自动化协同、交叉代码审查（Peer Code Review）、架构方案论证和多轮递归讨论的标准作业流程。

**核心收益**：
- 消除单模型偏见，提供第二视角（Second Opinion）的交叉验证；
- 自动化执行“提问 $\to$ 独立审查 $\to$ 返回反馈 $\to$ 修正落地 $\to$ 最终复验（Pass/No Pass）”的严密工程闭环。

---

## 核心三大铁律 (The 3 Golden Rules)

### 1. 文件中转法则 (Scratchpad File I/O)
**严禁直接在命令行参数中拼接多行复杂中文 Prompt！**
Windows 环境会对引号、反斜杠、中文标点产生转义破坏。
- **输入**：统一将提示词写入 `<scratch>/codex_roundX_prompt.md`；
- **输出**：落盘至 `<scratch>/codex_roundX_output.md` 或直接由 Python 脚本提取；
- **传输**：通过 Python 标准库 `subprocess.run(..., input=content, encoding='utf-8')` 安全管道传递。

### 2. 沙箱非交互免挂起门禁 (Non-Interactive Sandbox Bypass)
在 Windows 环境下，Codex CLI 默认采用 `elevated` 沙箱策略。非交互脚本执行工具调用（如 `exec_command`）时若缺乏终端交互，会**静默无限期挂起等待人工审批（Approval Hang）**。
- **必须添加标志**：`--dangerously-bypass-approvals-and-sandbox`；
- 确保 Codex 可以无阻碍执行代码审查、文件读取与 `git diff` 等分析操作。

### 3. 按当前会话 1:1 绑定 Codex Session (`--session-file` + `Auto`)
**严禁跨会话盲目复用全局最新的 Codex 会话！** 每次调用必须传入当前会话专属的 `--session-file "<scratch>/codex_session.json"`（默认 `--mode Auto`）：
- **当前会话首次调用**：`<scratch>/codex_session.json` 不存在 $\to$ 自动以 `New` 模式创建全新的 Codex 会话，并将 `session_id` 写入该文件；
- **当前会话后续调用**：自动读取 `<scratch>/codex_session.json` 中的 `session_id`，以 `codex exec resume <session_id> -` 原地续写**同一个 Codex 会话**；
- **新开主会话**：新的 `<scratch>` 目录没有 `codex_session.json` $\to$ 自动重建全新的 Codex 会话，彻底杜绝跨会话、跨项目串上下文。

---

## 统一 Python 工具箱 (`scripts/codex_peer.py`)

技能目录下提供了纯 Python 实现的专用工具箱，开箱即用，抹平跨平台与编码细节：

```bash
# 脚本绝对路径：
# C:\Users\User\.gemini\config\skills\codex\scripts\codex_peer.py
```

### 命令 1：一键运行并打印回复 (`run`)
一键向 Codex 提交 Prompt，等待执行并直接在控制台输出 Assistant 最终回复：

```bash
python "C:\Users\User\.gemini\config\skills\codex\scripts\codex_peer.py" run \
  --prompt-file "<scratch>/codex_prompt.md" \
  --session-file "<scratch>/codex_session.json" \
  --repo-path "<workspace_path>" \
  --reasoning-effort high
```
- `--mode`：默认 `Auto`（首次自动 `New` 并绑定，后续自动 `Resume` 同一会话）；也支持显式指定 `Resume`、`Fork` 或 `New`；
- `--repo-path`：默认取当前工作目录（`cwd`），也可显式传入目标仓库路径；
- 自动确保 Windows 控制台以 UTF-8 编码输出中文，杜绝乱码。

### 命令 2：提交并保存至文件 (`invoke`)
提交 Prompt 并将 Codex 回复落盘到指定 Markdown 文件：

```bash
python "C:\Users\User\.gemini\config\skills\codex\scripts\codex_peer.py" invoke \
  --prompt-file "<scratch>/codex_prompt.md" \
  --output-file "<scratch>/codex_output.md" \
  --session-file "<scratch>/codex_session.json" \
  --repo-path "<workspace_path>"
```

### 命令 3：提取回复内容 (`read`)
随时提取当前会话绑定的 Codex 回复或输出文件：

```bash
# 读取当前会话绑定的 Codex 回复
python "C:\Users\User\.gemini\config\skills\codex\scripts\codex_peer.py" read \
  --session-file "<scratch>/codex_session.json"

# 读取指定输出文件
python "C:\Users\User\.gemini\config\skills\codex\scripts\codex_peer.py" read --file "<output_file.md>"

# 读取指定会话 ID 并以 JSON 结构化输出
python "C:\Users\User\.gemini\config\skills\codex\scripts\codex_peer.py" read --session-id "<uuid>" --json
```

---

## 异常排查手册 (Troubleshooting)

| 症状 | 根本原因 | 解决方案 |
|---|---|---|
| `Error: stdin is not a terminal` | 在非交互环境下调用了 `codex resume` 等需要 TUI 的子命令 | 改用 `codex_peer.py run` 或 `invoke`，底层通过 `codex exec resume` 管道传输。 |
| `Not inside a trusted directory` | 执行目录不在 Git 仓库内或未被信任 | 传入 `--repo-path <repo_path>`。 |
| 命令执行长时间停留在 `exec` 不动 | Elevated 沙箱在没有 TUI 时等待确认命令执行 | 必须显式携带 `--dangerously-bypass-approvals-and-sandbox`（`codex_peer.py` 已内置）。 |
| `failed to refresh available models: request timed out` | 代理网络延迟或临时网络抖动 | Codex 本身自带重试或回退元数据，若不影响模型回复可忽略；若完全卡死检查 `127.0.0.1:1080` 代理。 |
| 思考响应耗时较长（> 60s） | `reasoning_effort` 为 `high` | 属正常深度推理过程；若需加速可加 `--reasoning-effort low`。 |
