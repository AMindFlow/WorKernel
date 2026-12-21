---
summary: 记录 WorKernel 的长期定位、范围边界、核心领域术语、技术栈基线、架构模块地图与文档权属。
read_when:
  - 首次了解 WorKernel 的目标、职责边界或核心安全与运行时术语
  - 规划跨模块架构改动或确认与姊妹仓库 ManaKit 的职责分工
  - 更新项目长期定位、技术栈基线或顶层目录地图
---

# 项目概述

> 本文件仅记录长期稳定的项目事实，保持精简，不记录短期进展或临时任务状态。完整立项设计快照见 [coco_workernel_design_v2.2.1.md](../requirements/sources/coco_workernel_design_v2.2.1.md)。

## 项目名片

- **项目名称**：`WorKernel`（`Work` + `Kernel`，隶属 `CoCo` 体系）
- **项目类型**：`local multi-agent work runtime kernel`
- **核心简介**：面向 macOS 的纯确定性多 Agent 工作运行时内核，提供物理工位围栏、三箱洁净室验证裁判、零残留进程树管控与本地挂载云盘 `00~99` Obsidian Vault 账本同步。

## 项目目标与价值

- **物理拆散运动员与裁判**：让 `Tests & Oracles`、`Business Coding` 与 `CI & Tooling` 三轨在物理隔离工位并行推进，测试不偷看实现、实现不面向私有验收用例硬编码作弊。
- **零 LLM 控制面底座**：将状态机门禁、凭证代办、进程树回收、崩溃恢复与双云账本沉淀为 100% 确定性系统内核，供 `Codex`、`Antigravity (AGY)` 等任意宿主通过 CLI / MCP 原生接入。
- **有意义断点跨设备交接**：本机私有进程态与密钥严格锁在 `~/.agents/.coco/workernel/`（`0700`），可跨机交接的结构化证据与单向派生 `CURRENT.md` 写入用户可配置的本地挂载云盘 Obsidian Vault。

## 范围边界

- **范围内**：
  - macOS 本地守护进程 `workerneld`、CLI `workernel` 与 MCP Server `workernel-mcp`。
  - 五主体模式感知 TCB、`1c` 物理工位隔离（私有裸库 + `git worktree` + Seatbelt + `LOCAL_PEERPID` + `SEALING` 收获校验 + Secure Enclave 硬件签名审批）。
  - 三模式 Subagent 治理（`native_tamed` / `workernel_managed` / `native_trusted`）。
  - 三箱洁净室验证（`Box-1` 离线构建 -> `Box-2A` 受信 Oracle 控制器 -> `Box-2B` Worker 测试箱）与四元组脱敏失败反馈。
  - SQLite `WAL` 状态机、`CLOCK_CONTINUOUS_TIME` 单调时钟租约、macOS `kqueue` 零残留 Runner 与 `_workernel/` `RENAME_EXCL` 双云账本写入器。
- **范围外**：
  - 通用工程规范模板、`manakit vault init/check` CLI 及宿主插件/Hooks 安装包（归属姊妹仓库 `AMindFlow/ManaKit`）。
  - 第一期之外的 Linux / Windows 平台内核适配。
  - 任何 GUI 桌面壳层、提示词评测或模型温度/路由硬编码策略。

## 领域术语

| 术语 | 定义 |
| --- | --- |
| `Control-Plane Fence` | 无论何种隔离模式均常驻生效的围栏，禁止非守护进程读写 `~/.agents/.coco/` 或直写 `<repo>/.git/**`。 |
| `Lease Token` | 进程代际绑定的内存/临时文件能力令牌，经 Unix Socket `LOCAL_PEERPID` 实时反查进程树归属，崩溃后按心跳与连续单调时钟续期。 |
| `SEALING Harvest` | 提交或封存候选前冻结写权限，守护进程校验 `M1 == M2` 与 `content(M1) == C_sealed` 后写入私有 `sealed/<attempt_id>/`。 |
| `3-Box Cleanroom` | `Box-1` 构建产物哈希锁定、`Box-2A` 仅运行受信私有 Oracle、`Box-2B` 隔离运行 Worker 测试套件的三段洁净室裁判流水线。 |
| `Logical Action Key` | 外部副作用幂等主键；落入 `UNKNOWN` 态后强制只读对账（`reconcile`），严禁静默清除或盲目重放。 |

## 技术姿态与架构地图

- **技术栈基线**：`Python 3.12+ / asyncio / SQLite / macOS Seatbelt & LocalAuthentication / pytest & hypothesis`
- **计划核心模块**：
  - `workernel/fence/`：Seatbelt profile 渲染、`LOCAL_PEERPID` 身份鉴别、Secure Enclave / Keychain 硬件签名桥与 `SEALING` 快照收获。
  - `workernel/runner/`：会话隔离启动（`setsid/setpgid`）、`kqueue EVFILT_PROC` 监控、零残留回收与受管无头派发。
  - `workernel/cleanroom/`：`Box-1/2A/2B` 三箱执行器、四元组失败反馈净化器与 `coco-ui-probe` 探针桥。
  - `workernel/kernel/`：确定性状态机、SQLite `WAL + BEGIN IMMEDIATE` 存储、幂等锁与 `CLOCK_CONTINUOUS_TIME` 租约调度。
  - `workernel/vault/`：`00~99` Obsidian Vault `_workernel/` JCS 原子写入器（`RENAME_EXCL`）、`lease_epoch` 护栏与 `CURRENT.md` 派生器。
  - `workernel/interfaces/`：`workernel` CLI 与 `workernel-mcp` 薄适配层。

## 文档权属

- 项目路线图（阶段进度表）：[项目路线图](roadmap.md)
- 项目动态基线：[当前状态](current-state.md)
- 需求入口与原始快照索引：[需求总览](../requirements/overview.md)
- 规格文档目录：[规格目录规则](../specs/AGENTS.md)
- 开发与交付流程：[SDD 流程](../workflow/sdd.md)、[GitHub Flow](../workflow/git.md)
- 代理治理规范：`docs/.agent/conventions/`
