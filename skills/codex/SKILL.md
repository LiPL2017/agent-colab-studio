---
name: codex
description: Use when collaborating with OpenAI Codex CLI for (1) peer code review, architecture validation, and design/plan auditing to catch hidden issues, or (2) refining user requirements into clear specs and delegating rigorous implementation to Codex, then translating and filtering its output for the user.
---

# Collaborating with Codex CLI (双 Agent 评审与委派协同)

## Overview

本技能规范了主 Agent（如 Antigravity / Gemini CLI）与本地安装的 **OpenAI Codex CLI** 进行自动化协同的标准作业流程，覆盖两大高频场景：
1. **评审抓漏模式（Review）**：交叉代码审查、架构/设计评审，利用第二视角抓出遗漏与隐藏问题；
2. **需求翻译 + 严谨落地模式（Delegate）**：主 Agent 梳理完善用户诉求并委派 Codex 执行，借重其偏保守、重边界的工程防御能力，同时由主 Agent 消化翻译其晦涩输出。

---

## 双模式路由与协作规范 (Modes & Routing)

主 Agent 必须根据用户意图自动匹配模式（若用户显式指定模式或 `low / medium / high` 档位，以用户指定为准）：

| 模式 | 自动触发意图 | 默认 `--reasoning-effort` | 核心职责分工 |
|---|---|---|---|
| **模式 A：评审抓漏 (Review)** | 评审、Review、审查、检查方案/代码遗漏、抓隐藏 Bug | `high` | 主 Agent 指定审查范围 $\to$ Codex 深度抓漏 $\to$ 主 Agent 翻译分级 |
| **模式 B：委派落地 (Delegate)** | 整理需求交给 Codex 实现/修改/重构、借用 Codex 严谨落地 | `medium`（极简改动用 `low`，核心并发/状态机升 `high`） | 主 Agent 轻探查+写任务单 $\to$ Codex 深度读码与落地 $\to$ 主 Agent 汇总回报 |

### 模式 A：评审抓漏规范
1. **精准指路**：在 Prompt 中直接给出 `git diff` 范围、关键文件路径或设计文档路径，避免 Codex 全仓无目标搜索。
2. **强制三级输出**：要求 Codex 按以下三级清单输出，禁止长篇散文：
   - **`Blocker`**：必改缺陷（逻辑错误、数据不一致、并发/安全隐患、破坏性回归）；
   - **`Defense`**：值得采纳的工程防御（边界兜底、空值/异常处理、幂等与容错）；
   - **`Overkill`**：过度防御或风格吹毛求疵。
3. **主 Agent 消化与翻译**：严禁把 Codex 晦涩原文原样转给用户；必须提炼为清晰中文结论，并逐条标注 **「建议采纳」** 或 **「过度防御，可暂忽略」**。

### 模式 B：需求翻译 + 严谨落地规范
1. **轻探查，防重复读代码**：主 Agent 只负责对齐用户诉求、明确验收标准、定位入口文件/模块边界，**不要逐行通读全部实现代码**，把深度读码与修改彻底留给 Codex，减少双边重复 Token。
2. **标准任务单（4 要素）**：写入 `prompt_file` 时固定包含：
   - **目标与验收标准**：改完后什么行为/测试算通过；
   - **涉及范围与禁区**：允许修改的模块/文件，以及不可破坏的既有行为；
   - **防御原则**：鼓励合理的边界校验与错误处理，但**禁止无关重构或过度设计**；
   - **回报格式**：要求 Codex 完成后只输出 `修改文件清单` + `核心变更点` + `额外补充的防御点` + `验证命令与结果`。
3. **主 Agent 消化与翻译**：向用户用通俗中文汇报改了什么、Codex 额外补了哪些防御（是否合理、是否需要收敛）以及验证结果。

### 通用防烧 Token 护栏
- **最多 2 轮自动收敛**：同一任务在主 Agent 与 Codex 之间最多自动往返 2 轮（首轮执行/审查 + 1 轮针对性复核）。若仍有分歧，主 Agent 立即将分歧整理成明确选项交由用户拍板，禁止双 Agent 来回拉锯空转。
- **无缝串联**：同一任务内可直接从模式 B 切到模式 A（例如实现后让 Codex 复审），借助 `--session-file` 自动复用同一会话上下文，无需重述背景。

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

技能目录下提供了纯 Python 实现的专用工具箱，开箱即用，抹平跨平台与编码细节。下文 `<skill_dir>` 指当前 `SKILL.md` 所在的目录（执行时由 Agent 自动解析为实际路径，切勿写死本机用户名路径）：

```bash
# 脚本相对路径：
# <skill_dir>/scripts/codex_peer.py
```

### 命令 1：一键运行并打印回复 (`run`)
一键向 Codex 提交 Prompt，等待执行并直接在控制台输出 Assistant 最终回复：

```bash
python "<skill_dir>/scripts/codex_peer.py" run \
  --prompt-file "<scratch>/codex_prompt.md" \
  --session-file "<scratch>/codex_session.json" \
  --repo-path "<workspace_path>" \
  --reasoning-effort high # 模式 A 用 high；模式 B 默认用 medium（简单改动用 low）
```
- `--mode`：默认 `Auto`（首次自动 `New` 并绑定，后续自动 `Resume` 同一会话）；也支持显式指定 `Resume`、`Fork` 或 `New`；
- `--repo-path`：默认取当前工作目录（`cwd`），也可显式传入目标仓库路径；
- 自动通过 `CODEX_HOME` 或 `~/.codex/sessions` 定位会话目录，并通过 `CODEX_BIN` / `PATH` 自动定位 `codex` 可执行文件；
- 自动确保 Windows 控制台以 UTF-8 编码输出中文，杜绝乱码。

### 命令 2：提交并保存至文件 (`invoke`)
提交 Prompt 并将 Codex 回复落盘到指定 Markdown 文件：

```bash
python "<skill_dir>/scripts/codex_peer.py" invoke \
  --prompt-file "<scratch>/codex_prompt.md" \
  --output-file "<scratch>/codex_output.md" \
  --session-file "<scratch>/codex_session.json" \
  --repo-path "<workspace_path>"
```

### 命令 3：提取回复内容 (`read`)
随时提取当前会话绑定的 Codex 回复或输出文件：

```bash
# 读取当前会话绑定的 Codex 回复
python "<skill_dir>/scripts/codex_peer.py" read \
  --session-file "<scratch>/codex_session.json"

# 读取指定输出文件
python "<skill_dir>/scripts/codex_peer.py" read --file "<output_file.md>"

# 读取指定会话 ID 并以 JSON 结构化输出
python "<skill_dir>/scripts/codex_peer.py" read --session-id "<uuid>" --json
```

---

## 异常排查手册 (Troubleshooting)

| 症状 | 根本原因 | 解决方案 |
|---|---|---|
| `Error: stdin is not a terminal` | 在非交互环境下调用了 `codex resume` 等需要 TUI 的子命令 | 改用 `codex_peer.py run` 或 `invoke`，底层通过 `codex exec resume` 管道传输。 |
| `Not inside a trusted directory` | 执行目录不在 Git 仓库内或未被信任 | 传入 `--repo-path <repo_path>`。 |
| 命令执行长时间停留在 `exec` 不动 | Elevated 沙箱在没有 TUI 时等待确认命令执行 | 必须显式携带 `--dangerously-bypass-approvals-and-sandbox`（`codex_peer.py` 已内置）。 |
| `failed to refresh available models: request timed out` | 代理网络延迟或临时网络抖动 | Codex 本身自带重试或回退元数据，若不影响模型回复可忽略；若完全卡死检查本地代理配置。 |
| 思考响应耗时较长（> 60s） | `reasoning_effort` 为 `high` | 属正常深度推理过程；若需加速可加 `--reasoning-effort low`。 |
