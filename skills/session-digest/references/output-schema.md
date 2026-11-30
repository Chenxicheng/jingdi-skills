# Result Contract 与 JSONL

## Result Contract

stdout 返回一行 JSON。成功时 `ok:true`，`data.path` 是可读取的 JSONL 路径，`data` 的其余字段与 `meta` 行一致（除 `type`）。来源读取失败或有坏行时，仍可返回已扫描的记录，详见 `data.sources`。

脚本用 `ok:false`、`data:null` 和包含 `message`、`nextStep` 的 `error` 报告失败。

## 输出选项

- 默认写入临时 JSONL。`--out PATH` 指定输出路径，可原子替换旧摘要。开启打码时使用无敏感文本的路径。
- `--no-redact` 关闭默认打码，用于排查误伤。

## 项目归属

按各 Agent 记录的 Session 工作目录识别项目。Git 子目录和 linked worktree 按仓库归组。非 Git、已删除或来自其他平台的目录按记录路径匹配。

Codex 缺少初始目录时取首个记录的 `turn_context.cwd`。Claude Code 的编码目录名只用于展示。缺少可靠工作目录的 Session 仍可按时间查询。

按名称查询时，先从会话来源查找项目名，再应用 `--session`。同名时 `error.nextStep` 列候选路径，未命中时可用已知路径重试。

Git 元数据外置且日志只记录了 linked worktree 时，用主 checkout 的绝对路径查询整个仓库。

## 时间归属

无偏移的输入时间沿用系统时区。Turn 按用户原话的时间归属，跨午夜的回复随原 Turn 输出。Subagent 并入父 Session，omp 只提取当前分支。

Claude Code 保留主 Session 的历史用户输入，按 `parentUuid` 关联回复。压缩摘要只用于连接历史。

Codex 优先按原生父 Turn ID 归属子任务。缺少 ID 时按唯一匹配的时间窗口归属。只能确认父 Session 时，活动计入 `unassignedActivity`。

AIPro 用 `agent-run.put` 和 `task_start`／`task_complete` 记录子任务，子 transcript 补充活动。同一任务取最早的有效 `task_start`，缺少时用原生创建时间。沿 `parentCallId` 追到根 Turn，计入该 Turn 的工具次数。无法定位根 Turn 时按子任务开始时间筛选，活动记入父 Session 的 `unassignedActivity`。

## 会话位置

- Claude Code 使用 `CLAUDE_CONFIG_DIR/projects`，默认 `~/.claude/projects`。
- Codex 从 `CODEX_HOME` 下的 `sessions` 和 `archived_sessions` 读取，默认 `~/.codex`。
- omp 从 `PI_CODING_AGENT_SESSION_DIR` 或当前 profile 的 `sessions` 读取，同时包含 GC 的 gzip 归档和 `custom-session-files` 注册的会话。目录跟随 `PI_CONFIG_DIR`、默认 profile 的 `PI_CODING_AGENT_DIR` 或已启用的 XDG 路径。
- AIPro 从 `~/.aipro/transcripts` 读取主、子会话。`storage/session` 提供标题和工作目录，`sessions` 提供子任务派发关系。`sources.aipro.files` 统计 transcript 文件。

## JSONL

第一行是 `meta`。Session 按 `activeFrom` 升序排列。每组先写一行 `session`，再写该会话的 `turn`（仅 `prompts` 和 `turns`）。

时间字段使用带本地偏移的 ISO-8601。默认先打码，再截断。超长文本追加 `…[+N]`，N 为截掉的字符数。

---

## meta

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | `"meta"` | 固定值 |
| `schemaVersion` | int | 当前为 `1` |
| `level` | string | `index` / `prompts` / `turns` |
| `since` | ISO-8601 \| null | 区间左端（含），仅按项目查时为 `null` |
| `until` | ISO-8601 \| null | 区间右端（不含），仅按项目查时为 `null` |
| `projectPath` | string（可选） | `--project` 解析后的项目目录绝对路径 |
| `timezone` | string | 系统时区名，如 `Asia/Shanghai` |
| `counts.sessions` | int | 输出的 Session 总数 |
| `counts.turns` | int | 输出的 Turn 总数（index 级为 0） |
| `counts.redactions` | int | 输出字段截断前的打码次数；同值出现在不同字段时分别计数 |
| `sources.claude-code` | object | 见 Source 对象 |
| `sources.codex` | object | 见 Source 对象 |
| `sources.omp` | object | 见 Source 对象 |
| `sources.aipro` | object | 见 Source 对象 |

### Source 对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `status` | string | `ok` / `absent`（目录不存在）/ `error` |
| `scanned` | bool（可选） | 下钻时，未选来源标为 `false`。此时 `status` 仅反映会话目录是否存在，`files` 和 `skippedLines` 为 0 |
| `files` | int | 成功读取的 Session 文件数，含 subagent；标题索引不计入 |
| `skippedLines` | int | 跳过的坏行数，含字段结构无法解析的记录 |
| `errors` | string[] | 读取失败的文件路径列表 |

---

## session

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | `"session"` | 固定值 |
| `agent` | string | `claude-code` / `codex` / `omp` / `aipro` |
| `id` | string | agent 原始 Session ID |
| `title` | string | Session 标题（从会话文件或索引取） |
| `recap` | string \| null | omp 专有；来自 `history.db`；其他 agent 无此字段 |
| `project` | string | git 仓库根目录名；非 git 目录时取 cwd 目录名；worktree 归并到主仓库 |
| `cwd` | string | Session 的工作目录绝对路径 |
| `branch` | string \| null | Git 分支。Claude Code 取最后一个匹配 Turn 的 `gitBranch`，Codex 取 `session_meta.git.branch`，其余来源或缺失时为 `null` |
| `startedAt` | ISO-8601 \| null | Session 第一条记录的时间戳 |
| `status` | string（可选） | AIPro 最新会话的 `session_end.reason`，缺少结束记录时为 `unknown` |
| `endedAt` | ISO-8601 \| null（可选） | AIPro 最新结束事件的时间 |
| `lastEventAt` | ISO-8601 \| null（可选） | AIPro 主 transcript 的最后活动时间，覆盖整个 Session |
| `activeFrom` | ISO-8601 | 匹配 Turn 的最早时间。只有待归属子任务时取最早开始时间，AIPro 任务时间均未知时取 Session 开始时间 |
| `activeTo` | ISO-8601 | 匹配 Turn 的最晚时间。只有待归属子任务时取最晚开始时间，AIPro 任务时间均未知时取 Session 开始时间 |
| `turnCount` | int | 匹配的 Turn 数 |
| `firstPrompt` | string | 首个匹配 Turn 的用户原话，≤200 字。`turnCount` 为 0 时为空字符串 |
| `skills` | string[] | 匹配 Turn 与待归属子任务的 Skill 名去重列表 |
| `filesChanged` | string[] | 匹配 Turn 与待归属子任务的改动文件去重列表。cwd 下转为相对路径，主目录下可用 `~` 缩写 |
| `commits` | string[] | 匹配 Turn 与待归属子任务的 commit 列表，格式 `[branch sha] subject` |
| `mergedPullRequests` | object[]（可选） | 匹配 Turn 与待归属子任务的 PR 合并去重列表，每项包含 `repository`（字符串）和 `number`（整数）。目前从 Codex 记录的 GitHub 合并操作结果提取 |
| `subagentCount` | int | 折叠进本 Session 的 subagent 数量 |
| `unassignedActivity` | object（可选） | 可确认父 Session、无法定位父 Turn 的 Codex 或 AIPro 子任务活动。包含 `filesChanged`、`commits`、`skills`、`mergedPullRequests` 和 `subagentCount`，已计入 Session 汇总。AIPro 在 `turns` 级另含 `subagents` 和 `tools` |

---

## turn

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | `"turn"` | 固定值 |
| `agent` | string | 同 session.agent |
| `sessionId` | string | 对应 session.id |
| `at` | ISO-8601 | 用户原话的时间戳 |
| `prompt` | string | 用户原话，≤500 字；已去除注入上下文、工具结果、agent 提问回答等 |
| `reply` | string | **仅 `turns` 级**；Turn 内最后一段助手正文，≤1000 字。Codex 优先取最终回复，只有进度消息时留空 |
| `tools` | object | **仅 `turns` 级**；各工具调用次数，如 `{"Bash": 3, "Edit": 1}` |
| `filesChanged` | string[] | **仅 `turns` 级**；本 Turn 改动的文件（含 subagent 产出）；路径规则同 session |
| `commits` | string[] | **仅 `turns` 级**；本 Turn 的 commit 列表 |
| `mergedPullRequests` | object[]（可选） | **仅 `turns` 级**；本 Turn 内确认成功的 PR 合并，格式同 Session |
| `subagents` | object[]（可选） | **仅 AIPro `turns` 级**，见 Subagent 对象 |

### Subagent 对象

| 字段 | 说明 |
|---|---|
| `taskId`、`parentCallId`、`parentTaskId` | 本任务 ID、派发工具调用 ID、上级任务 ID。未知的父级字段为 `null` |
| `agent`、`depth` | 子 Agent 类型和原生深度，缺失时为 `null` |
| `status` | 子任务状态，缺失时为 `unknown` |
| `startedAt`、`endedAt`、`durationMs` | 开始、结束与耗时毫秒。时间来自子任务事件或原生状态，未知时为 `null` |
| `description`、`outputPreview` | 任务描述和结果摘要，各保留最多 500 字并附截断标记 |
| `transcriptAvailable` | 是否读到有效的子 transcript 记录 |
| `tools`、`filesChanged`、`commits`、`skills` | 该任务自身的工具调用及活动 |

---

## 去噪规则摘要

| Agent | 保留的用户原话 | 剔除 |
|---|---|---|
| Claude Code | 主 Session 的用户文本 | 压缩摘要、元数据、sidechain、工具结果、AskUserQuestion 回答、已知注入标签及中断标记 |
| Codex | `response_item` 中 `role=user` 且非纯包装消息的 `input_text` | 整段为 `<tag>…</tag>` 的包装消息、`# AGENTS.md instructions` 开头的消息、`<send_user_message_question_reply>` |
| omp | 当前分支的用户文本，兼容字符串、文本块和 v1 线性日志 | `custom` / `custom_message`、`synthetic:true`、`attribution=agent` |
| AIPro | 主 transcript 的 `user_message` | 子 Agent 提示、内部 Session 消息 |

Claude Code、omp 和 AIPro 用工具调用 ID 配对结果，只记录确认成功的编辑和可识别的 Git 提交。Shell 直接写入可能漏记。
