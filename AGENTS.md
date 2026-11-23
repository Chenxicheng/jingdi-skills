# 仓库规则

## 核心

- 本仓库用于创建、试用、评估和迭代 Skill。
- Skill 只存放于 `skills/<name>/`，目录名与 frontmatter `name` 一致；项目不在 `.agents/skills/`、`.claude/skills/` 中放置 Skill。
- 创建 Skill 默认使用中文；技术术语、代码、命令、文件名、标识符和代码注释使用英文。
- 每个 Skill 独立且自包含；依赖其他 Skill 时写明「调用 Skill tool：`<name>`」，被依赖的 Skill 必须是 model-invoked。
- 密钥、token、私钥和机器专属凭据不得进入仓库。
- 文档中禁止出现用户姓名或昵称。

## Writing Style

适用于 Skill 编写与评审。

- 语句清晰明确：能一句话说明白的，只写一句。
- 用词准确：用模型训练中已有的词汇代替一句话，可用英文，如 `progressive disclosure` 代替「按需再读取详细内容」。

## 调用方式

每个 Skill 二选一，Claude Code 与 Codex 两端一致：

- model-invoked：不设 `disable-model-invocation` 与 Codex `policy`；description 按场景列出触发条件，每个场景写一次，关键词前置。
- user-invoked：设 `disable-model-invocation: true`，并在 `agents/openai.yaml` 设 `policy.allow_implicit_invocation: false`；description 为一句给人看的摘要。

## 规模上限

- `SKILL.md` 不超过 200 行；引用文档不超过 500 行；script 代码不超过 800 行。
- 超出上限时按场景拆分：所有场景都需要的留在 `SKILL.md`，仅部分场景需要的下沉到 `references/`，以引用指引挂载。

## 评估

- 运行 `skill-creator` 评估时：用例存放于 `evals/<name>/evals.json`；运行产物写入 `evals/<name>/runs/`（gitignored），取代其默认的 `<name>-workspace/`。

## 验证

- 改动 `skills/` 后运行 `scripts/check-skills.py`；exit 0 才算完成。

## 计划

- 写计划前读 `docs/plans/README.md`；计划存放于 `docs/plans/`。

## 术语

- 修改 Skill 前读 `GLOSSARY.md`，沿用其中术语。
