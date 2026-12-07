# 输出契约

## Result Contract

stdout 返回一行 JSON。以 `ok` 判断查询结果，`ok:false` 时退出码仍可为 `0`。

- `ok:true` 时从 `data.path` 读取 JSONL。`data` 的其余字段对应首行 `meta` 中除 `type` 之外的字段。
- `ok:false` 时 `data` 为 `null`，读 `error.message` 和 `error.nextStep`。

默认写到临时文件。用 `--out PATH` 在会话存储目录外写新文件或原子替换同版摘要。默认打码时使用无敏感文本的路径，`--no-redact` 可关闭打码。

## JSONL

首行是 `meta`，随后按 `activeFrom` 升序输出各 `session`。`prompts` 和 `turns` 级在每条 `session` 后输出该会话的 `turn`。

按各 Session 的本地日志统计。Claude Code 分支中复制的历史计入该分支，Codex 分支引用的历史保留在原 Session。

时间用带本地偏移的 ISO-8601，精确到秒。文本先打码，再按字段保留指定字符数。截断时另附 `…[+N]`，`N` 为省略的字符数。

## meta

| 字段 | 说明 |
|---|---|
| `type` / `schemaVersion` | `"meta"` / `1` |
| `level` | `index`、`prompts` 或 `turns` |
| `since` / `until` | 时间筛选区间 `[since, until)`，仅按项目查时均为 `null` |
| `projectPath`（可选） | `--project` 解析后的绝对路径 |
| `timezone` | 输出时区 |
| `counts.sessions` / `counts.turns` | 实际写出的 Session 和 Turn 行数，`index` 的 `counts.turns` 为 `0` |
| `counts.redactions` | 输出字段截断前的打码次数，按每次替换计数 |
| `sources` | 按来源键控的对象，键为 `claude-code`、`codex`、`omp`、`aipro` |

### Source

| 字段 | 说明 |
|---|---|
| `status` | `ok`、`absent`（来源目录不存在）或 `error` |
| `scanned`（可选） | `false` 表示来源被跳过，`files` 和 `skippedLines` 均为 `0`。按项目名下钻可能扫描其他来源以消歧 |
| `files` | 成功检查的会话日志文件数，含子会话和命中索引的日志 |
| `skippedLines` / `errors` | 跳过的坏行数 / 出错文件的路径数组 |

Codex 和 Claude Code 在 `~/.cache/session-digest/` 保存可重建的文件索引，内容限于会话元数据、候选时间和坏行数。索引不可用时直接读取日志。

## session

| 字段 | 说明 |
|---|---|
| `type` / `agent` / `id` | `"session"` / 来源键 / Session ID。下钻使用原始 ID，输出的 `id` 可能已打码 |
| `title` / `recap` | 会话标题 / omp 专有摘要，缺失摘要为 `null` |
| `project` / `cwd` | 项目名 / 记录的工作目录。`cwd` 可为空，Claude Code 也可能填推断的展示路径 |
| `branch` | Git 分支或 `null`。Claude Code 取最后一个匹配 Turn 的分支，Codex 取会话分支 |
| `startedAt` | 会话起始时间或 `null` |
| `activeFrom` / `activeTo` | 匹配 Turn 的最早和最晚时间。无匹配 Turn 时取未归属子任务的开始时间范围，AIPro 子任务时间均未知时取会话起始时间 |
| `turnCount` / `firstPrompt` | 匹配的 Turn 数 / 首个匹配 Turn 的用户文本，保留前 200 字符，零 Turn 时为空 |
| `skills` / `filesChanged` / `commits` | Skill 名、改动路径和 commit 字符串数组。路径优先相对 `cwd`，其次用 `~/`，其余保留原路径。commit 格式为 `[branch sha] subject` |
| `mergedPullRequests`（可选） | 已确认合并的 PR 数组，元素含 `repository`（字符串）和 `number`（整数） |
| `subagentCount` | 纳入本 Session 的子任务数 |
| `unassignedActivity`（可选） | Codex 或 AIPro 未归属 Turn 的子任务活动，已计入 Session 汇总。含 `skills`、`filesChanged`、`commits`、`mergedPullRequests` 和 `subagentCount`。AIPro 时间匹配用任务开始时间，项目匹配可纳入开始时间未知的任务。AIPro `turns` 级另含 `subagents` 和 `tools` |
| `status` / `endedAt`（AIPro） | 默认值为 `"unknown"` 和 `null`。会话开始、用户消息、会话结束三类事件中，最新一条为结束时填入原因（若有）和时间 |
| `lastEventAt`（AIPro） | 主 transcript 中最新的有效事件时间或 `null`，覆盖整个 Session |

项目按可靠的 Session 工作目录匹配，Git 子目录和 linked worktree 按仓库归组。按名称查询时先消歧，再应用 `--session`。同名时从 `error.nextStep` 选绝对路径。

`filesChanged` 和 `commits` 来自可识别的工具活动。Codex 优先采用已完成的原生文件变更，旧格式用 patch 请求推断。Shell 直接写入可能漏记。

## turn

| 字段 | 说明 |
|---|---|
| `type` / `agent` / `sessionId` | `"turn"` / 来源键 / 所属 Session ID |
| `at` / `prompt` | 用户消息时间 / 用户文本，保留前 500 字符 |

以下字段仅在 `turns` 级输出。

| 字段 | 说明 |
|---|---|
| `reply` | 助手正文，保留前 1000 字符。Codex 只有进度消息时为空 |
| `tools` | 工具名到调用次数的映射 |
| `filesChanged` / `commits` | 本 Turn 及其子任务的改动路径和 commit，格式同 Session |
| `mergedPullRequests`（可选） | 本 Turn 确认合并的 PR，格式同 Session |
| `subagents`（可选） | AIPro 归属本 Turn 的子任务数组，见下表 |

时间筛选使用用户消息时间，回复和活动随 Turn 归属。Claude Code 子 Agent 的工具活动按首次派发和成功续派归属。omp 只提取当前分支。

### Subagent

| 字段 | 说明 |
|---|---|
| `taskId` / `parentCallId` / `parentTaskId` | 本任务 ID / 派发工具调用 ID / 上级任务 ID。未知父级为 `null` |
| `agent` / `depth` / `status` | 子 Agent 类型 / 原生深度 / 状态。前两项缺失为 `null`，状态缺失为 `"unknown"` |
| `startedAt` / `endedAt` | 开始 / 结束时间，未知为 `null`。开始取最早有效的开始事件，依次回退到原生创建时间、子 transcript 的首条有效时间 |
| `durationMs` | 毫秒耗时，缺少时间或结束早于开始时为 `null` |
| `description` / `outputPreview` | 任务描述 / 结果摘要，各保留前 500 字符 |
| `transcriptAvailable` | 布尔值，表示读到了有效子 transcript |
| `tools` / `filesChanged` / `commits` / `skills` | 本任务自身的调用次数及活动 |
