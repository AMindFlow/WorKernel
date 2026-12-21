---
summary: 记录项目当前所处阶段、里程碑基线、长期验证入口与阶段性风险，日常续作指向 handoff。
read_when:
  - 了解项目当前所处阶段（Phase）、里程碑基线或阶段性风险
  - 查找当前项目已确认的构建、静态检查或测试命令入口
  - 阶段或里程碑切换后同步项目现状基线
---

# 当前状态

> 本文件采用缓更新策略，主要在阶段/里程碑切换、验证入口变更或阶段性风险调整时更新，不重复 [项目概述](overview.md) 中的长期信息。日常在途进度与最新断点请直接从活跃交接文档切入（主线见 [跨会话交接文档](../.agent/handoff.md)，特性分支/并行 worktree 见 `docs/.agent/handoffs/<branch-or-workpack>.md`）。

## 基线状态

- **当前阶段**：项目骨架已初始化（路线图保持模板状态，待用户补充较完整的愿景与需求后再拆解阶段）。
- **默认分支**：`main`（遵循 GitHub Flow；配置远端仓库后所有改动走 PR）。

## 阶段焦点

- 在用户提供较完整的愿景与核心需求后，共同设计并确认 [项目路线图](roadmap.md)（在此之前保持模板状态，不自动划分模糊 Phase）。
- 按确认后的当前阶段在 [需求总览](../requirements/overview.md) 登记首批需求，并在 `docs/specs/spike/` 编写首批规格。
- 细化 [项目概述](overview.md) 中的范围边界、领域术语与模块架构。

## 未决决策与已知风险

- 立项路线图（[项目路线图](roadmap.md)）与首批需求（[需求总览](../requirements/overview.md)）尚未填充确认。
- 技术栈若仍为 `TBD`，须在首批正式开发前由用户确认并同步更新根 `AGENTS.md` 与 [项目概述](overview.md)。
- 仓库尚无业务代码、自动化业务测试及 CI 流水线；尚未配置 Git 远端时，本地推进须遵循用户授权边界，可通过 `managit remote setup` 或手动配置远端后按 [GitHub Flow](../workflow/git.md) 恢复完整 PR 流程。

## 验证入口

- 文档元数据、相对链接与篇幅预算检查：`managit check`
- 业务构建、Lint 与单元测试：暂无（仓库尚无业务代码）。

## 下一步建议阅读

- 立项阶段优先：[项目概述](overview.md) 与 [项目路线图](roadmap.md)
- 跨会话即时续作：主线任务见 [交接文档](../.agent/handoff.md)，特性分支 / 并行 worktree 见 `docs/.agent/handoffs/<branch-or-workpack>.md`
- 需求与待办入口：[需求总览](../requirements/overview.md)
