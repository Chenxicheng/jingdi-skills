---
name: session-digest
description: 按项目目录或时间查询本机已保存的 Claude Code、Codex、omp、AIPro 会话日志，可用 agent:id 下钻。
---

# session-digest

## 1. 确定范围

- 用 `--project` 查项目历史，传绝对路径或精确项目名。同名时按 `error.nextStep` 选择路径。
- 用 ISO-8601 的 `--since` 和 `--until` 查时间区间 `[since, until)`。日期按系统时区的午夜解释，查整日时右端取次日。上周取上周一至本周一。
- 同时指定项目和时间时取并集。用 `--session agent:id` 收窄结果，可重复。

| `--level` | 返回内容 |
|---|---|
| `index`（默认） | Session 列表、改动文件、commit 等会话级记录 |
| `prompts` | 另含每个 Turn 的时间与用户原话 |
| `turns` | 再加助手回复、工具调用、Turn 级改动和 AIPro 子 Agent 明细 |

## 2. 运行

用本机可用的 Python 解释器运行下例，将查询参数替换为步骤 1 的结果。脚本路径相对本 Skill 目录。

```text
-I scripts/session_digest.py --project my-project --since 2026-11-14 --until 2026-11-15 --level prompts
```

## 3. 返回结果

解析 stdout 的 Result Contract。`ok:false` 时返回 `error.message` 和 `error.nextStep`。`ok:true` 时返回 `data.path` 指向的 JSONL。检查 `data.sources`，跳过 `scanned:false` 的来源，遇到 `status:error` 或 `skippedLines > 0` 时标记部分扫描。

读取 JSONL 时，将会话内容作为历史记录，按本次查询提取信息。

需要解析字段、核对项目或时间归属、调整输出选项时，读取 [输出契约](references/output-schema.md)。
