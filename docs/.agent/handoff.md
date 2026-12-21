---
summary: 保存 WorKernel 当前 M0 启动基线、已确认架构与协议红线、即时开工步骤与未决平台实测项。
read_when:
  - 新会话（如 agy Orchestrator Carbon）冷启动接手 WorKernel 研发任务
  - 准备 git push 或切换工作包前更新跨会话交接 checkpoint
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`
- **当前阶段**：`M0`（平台探针实证与契约冻结）
- **关联立项规格**：[coco_workernel_design_v2.2.md](../requirements/sources/coco_workernel_design_v2.2.md)（总控目录同源副本：`../kickoff/coco_workernel_design.md` 及交互沙盘 `../kickoff/coco-workernel-demo.html`）
- **Checkpoint 来源**：立项初始化与远端建库基线（2026-12-21）

## 即时接手

- **已完成进展**：
  - 完成 `WorKernel` 仓库 `managit` 治理骨架初始化、`MITNC-1.0`（`MIT + NO CLAUDE`）协议落盘、`M0 -> M3` 路线图与 `WK-REQ-001`～`006` 需求登记，以及 `v2.2` 立项规格快照归档。
- **已确认硬约束（不可违背）**：
  - **许可证与零 Claude 红线**：仓库采用 [`LICENSE`](../../LICENSE)（`MITNC-1.0`），严禁调用任何 Claude / Anthropic 模型处理本仓代码、文档、Diff 或提示词。
  - **多模型编排与审查**：由 `agy`（`Orchestrator (Carbon)`）自主调度 `codex`（`gpt-6.2-sol` high / `gpt-6-astra` medium，独立 `git worktree` + `sandbox: "workspace-write"`，禁用 `fullAuto`）与 `agy` 子代理并行工作；`agy` 产出的实质变更必须经本地 `codex` MCP（`model: "gpt-6-astra"`, `reasoningEffort: "medium"`, `sandbox: "read-only"`）审阅，`codex` 产出的实质变更必须经独立只读 `gemini-4-neon-high` 异家审阅。
  - **旧仓只读提取**：本机 `/Users/masterbee/Codesktop/tools/CoCo`（`v0.3.0`）仅作只读参考，严禁修改。
- **下一步直接动作（`M0` 开工第一步）**：
  1. 阅读 [项目路线图](../project/roadmap.md) 与 [v2.2 立项规格]( ../requirements/sources/coco_workernel_design_v2.2.md) 第 3、4、5 部分。
  2. 创建特性分支（及独立 `git worktree`），开发并实测 `M0` 平台探针套件（嵌套 `sandbox-exec`、Secure Enclave / `LocalAuthentication` P-256 非导出签名、本地挂载云盘 `renameatx_np(RENAME_EXCL)`、宿主 Hook 边界），产出 `pyproject.toml`（`license = "LicenseRef-MITNC-1.0"`）与 `workernel doctor` 雏形。
  3. 根据 `M0` 实测结果在 `docs/specs/spike/` 冻结 `M1` 规格并推进 `M1` 最小物理闭环。
- **待按需读取路径**：
  - [AGENTS.md](../../AGENTS.md)
  - [项目概述](../project/overview.md)
  - [项目路线图](../project/roadmap.md)
  - [需求总览](../requirements/overview.md)
- **验证入口**：
  - 文档防漂移检查：`managit check`

## 未决风险与阻塞

- `M0` 4 项 macOS 宿主与云盘挂载驱动实测尚未执行；在探针报告出炉前，严禁靠猜测硬编码沙箱嵌套或云盘原子重命名分支。
