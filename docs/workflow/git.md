---
summary: 定义 GitHub Flow 分支策略、分支命名与提交格式、两段式推送/合入门禁、可配置 PR Review 与 Merge Policy 降级链路。
read_when:
  - 创建或命名分支、切分 PR、组织 worktree 并行开发或合并到 main
  - 编写提交信息、执行推送前自检或处理交接文档收口
  - 配置或执行 PR Review 降级审查，或按 Merge Policy 推进合入
  - 调整仓库分支保护或 PR 验收发布流程
---

# GitHub Flow

遵循 [GitHub Flow](https://docs.github.com/en/get-started/using-github/github-flow)。

`main` 是默认分支，所有改动走 PR；采用双轨合并策略：默认使用 `Merge commit`（`--no-ff`）保留清晰的阶段提交历史与 PR 边界（主线概览可通过 `git log --first-parent main` 查看），仅对单一目的、过程琐碎的小改动 PR 可选 `Squash and merge`。

**禁止**直推或强推 `main`。

## 分支命名与提交信息

- **分支命名**：采用 `<type>/<short-slug>`（小写字母、数字与连字符），常用 `<type>` 为 `feat`、`fix`、`docs`、`refactor`、`chore`（例如 `feat/user-auth`、`fix/link-check`、`docs/git-conventions`）。
- **提交信息**：采用精简 Conventional Commits 格式 `<type>: <简明摘要>`，常用类型包括 `feat`、`fix`、`docs`、`refactor`、`test`、`chore`。

## 两段式门禁（推送前左移 + 合入前确认）

1. **推送前门禁（Pre-push Gate）**：
   - 优先在本地 `git fetch origin main`，需要时先在 feature 分支合入最新 `origin/main`；
   - 在本地跑通 `managit check` 与受影响的构建/测试，不推送明显损坏的提交；
   - 日常开发或提审推送前，以单独提交 `docs: update handoff for <short-sha>` 更新对应交接文档（`<short-sha>` 为本批待推送最后一个工作提交短哈希，本地多轮中间提交无需逐次更新）；
   - 当本轮属于已获批准的**合并前最终收口推送**时，先将长期结论沉淀到 `docs/specs/` 或 [current-state.md](../project/current-state.md)，并移除分支临时交接文件（`docs/.agent/handoffs/<branch-or-workpack>.md`）且不再重建，避免临时交接文件进入 `main` 工作树。
2. **合入前门禁（Pre-merge Gate）**：
   - 确认 PR 审阅意见已闭环，高风险变更已完成人工风险复核，且均对应当前 HEAD SHA；
   - 确认分支临时交接文件已从待合入提交中移除；
   - 确认必需检查与 CI 基于**最新 `main`** 全部通过（若审阅或等待期间 `main` 已前进，须按下方 Merge Policy 重新对齐并复验后再合入）。

## 审阅方式配置与降级链路

- **当前项目审阅配置**：`Local Codex GPT-6 Astra medium read-only review (codex MCP: model=gpt-6-astra, reasoningEffort=medium, sandbox=read-only) + cross-family AGY gemini-4-neon-high read-only review for Codex-authored diffs`（用户可按项目实际环境在此处及根 `AGENTS.md` 中修改，例如：`@codex review`、独立子代理审查、外部代理如 Claude Code / Codex CLI `/review`、其他 PR Review Bot 或纯人工审阅）。
- **在线审阅与降级阶梯**：
  1. 若配置为在线 PR 审阅（默认在 PR 发布评论 `@codex review` 触发）：发起后最多等待 10 分钟，失败或无响应可重发一次，总计 20 分钟未成功则进入降级审查。
  2. **降级审查（独立子代理 / 外部代理 / 本地 CLI）**：在线审阅不可用、超时或未配置时，降级采用本地 `codex cli /review`、当前环境的独立只读子代理，或用户指定的外部代理执行审查；降级审查须遵守 [验证与风险分级规则](../.agent/conventions/validation.md) 中的独立性与最小上下文披露边界（新会话，仅传入规格、固定 SHA diff 与原始产物，不传入实现者主观结论）。
  3. **超时跳过记录**：若总计 30 分钟仍无法完成自动审阅，则跳过自动审阅，在 PR 描述或评论中如实记录超时、尝试过的降级方式及对应提交 SHA 后继续推进（高风险变更仍须满足人工风险复核门禁）。
- **意见闭环**：审阅触发后在审阅线程或 PR 评论逐项回复处理结果。P0 和影响主体功能的意见必须修复并复验；其他意见可附影响和证据交人工决定。

## 合入策略配置与降级阶梯（Merge Policy）

- **当前项目合入策略**：`auto (Merge Queue if enabled, fallback: update-branch + verified PR merge)`（用户可按托管平台与并发度在此处及根 `AGENTS.md` 中调整）。
- **三层能力阶梯（`auto` 模式下按环境自动探测降级，并在交付报告中如实记录实际路径）**：
  1. **L1 `merge-queue`（原生合并队列）**：远端仓库已启用 GitHub Merge Queue / GitLab Merge Trains 且 CI 已配置 `merge_group`（或等效队列触发器）时，满足合入前门禁后通过 `gh pr merge --auto` / `gh mq` 或平台等效命令入队。
  2. **L2 `pr-update-and-merge`（对齐主线后 PR 合入，通用默认降级）**：未启用 Merge Queue（例如 GitHub Free 私有库、Gitea、Bitbucket）时，合入前检查 `origin/main` 是否前进；若分叉先更新 PR 分支（`gh pr update-branch` 或本地合入 `origin/main` 后推送），待最新 SHA 必需检查全绿后按双轨策略执行 `gh pr merge --merge`（或 `--squash`）或网页合入。
  3. **L3 `local-verify-and-merge`（本地集成验证合入）**：无远端 CI 或尚未配置远端仓库的本地阶段，在特性分支合入最新 `main` 并跑通全量本地验证后，经 PR 手动合入或（仅限无远端且获用户明确授权时）以 `--no-ff` 合入 `main` 并记录偏差；配置远端后恢复 PR 流程。

## 并行开发约定

- 为可独立审阅和验收的工作包分别建 Issue、远程分支与 PR，链接规格编号、前置 PR 与验收证据；并行开发各用独立 worktree。
- 强关联改动在 PR 中说明边界；产品发布可汇总多个相关 PR，用候选提交统一构建、自测并请求人工验收后再合入。
