---
summary: 保存当前活跃任务的跨会话交接基线、即时接手 checkpoint 与未决风险。
read_when:
  - 新会话接手正在进行的开发或文档任务
  - 准备 git push 前更新跨会话交接 checkpoint
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，新建分支交接文档可复制 [交接模板](../templates/handoff.md)。

## 基线信息

- **当前分支**：`main`
- **关联工作提交**：初始化基线（待首次开发推进后更新）
- **关联 Issue / PR / 规格**：无（项目初始化完成，尚未进入首个功能工作包）
- **Checkpoint 来源**：初始化模板
- **更新时间**：待首次任务提交后更新

## 即时接手

- **已完成进展**：
  - 已完成 `WorKernel` 治理骨架初始化，包含多代理入口、项目文档基线、SDD 与 GitHub Flow 工作流、11 份代理规范及 `managit check` 文档防漂移门禁。
- **已确认决策**：
  - 根 [AGENTS.md](../../AGENTS.md) 保持英文，项目自有文档默认使用 `中文`。
  - 采用 GitHub Flow（默认分支 `main`）；PR 审阅方式配置为 `Local Codex GPT-6 Astra medium read-only review (codex MCP: model=gpt-6-astra, reasoningEffort=medium, sandbox=read-only) + cross-family AGY gemini-4-neon-high read-only review for Codex-authored diffs`；合入策略配置为 `auto (Merge Queue if enabled, fallback: update-branch + verified PR merge)`。
- **下一步直接动作**：
  - 在用户给出较完整的愿景与需求前，保持 [项目路线图](../project/roadmap.md) 为模板状态（不自动划分模糊 Phase）；待愿景与需求清晰后再共同拆解阶段进度表。
  - 若技术栈尚为 `TBD`，与用户确认技术栈后同步更新 [AGENTS.md](../../AGENTS.md) 与 [项目概述](../project/overview.md)。
  - 按路线图当前阶段在 [需求总览](../requirements/overview.md) 登记首批需求并起草 `docs/specs/spike/` 规格。
- **待按需读取路径**：
  - [AGENTS.md](../../AGENTS.md)
  - [项目概述](../project/overview.md)
  - [项目路线图](../project/roadmap.md)
  - [当前状态](../project/current-state.md)
- **验证入口**：
  - 文档防漂移检查：`managit check`

## 未决风险与阻塞

- 立项路线图（[项目路线图](../project/roadmap.md)）与首批需求尚未确认。
- 仓库尚无业务代码、业务自动化测试及远端 Git 仓库配置。
