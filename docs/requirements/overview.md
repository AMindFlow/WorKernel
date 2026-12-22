---
summary: 汇总 WorKernel 完整需求登记表、里程碑归属、规格关联映射及不可变原始立项设计快照索引。
read_when:
  - 新增、梳理、拆分或追溯 WorKernel 需求与 GitHub Issue
  - 查找 WK-REQ 需求编号与里程碑阶段、维度规格或原始立项材料的对应关系
  - 检索 docs/requirements/sources/ 下的不可变立项规格快照
---

# 需求总览

> 本文件承载 `WorKernel` 完整需求登记入口与 `docs/requirements/sources/` 索引。具体实现契约与验收条件在各阶段 `docs/specs/` 维度规格中细化；阶段顺序见 [项目路线图](../project/roadmap.md)，流程见 [SDD 流程](../workflow/sdd.md)。

## 需求登记表

| 需求 / 规格编号 | 概要 | 所属阶段 | 状态 | GitHub Issue | 关联规格 | 原始快照 |
| --- | --- | --- | --- | --- | --- | --- |
| `WK-REQ-001` | 五主体模式感知 TCB、常驻控制面围栏、`1c` 物理工位隔离（私有裸库 + 三轨 `git worktree` + `LOCAL_PEERPID` 租约令牌 + `SEALING` 收获校验） | `M0`–`M1` | 已完成 | [#1](https://github.com/AMindFlow/WorKernel/issues/1) | [fence-and-leases.md](../specs/official/fence-and-leases.md) | [v2.2.1 立项规格](sources/coco_workernel_design_v2.2.1.md) |
| `WK-REQ-002` | 三模式原生 Subagent 治理（`native_tamed` / `workernel_managed` / `native_trusted`）、TOCTOU 防护与 Track-A 回执防泄密自动升档 | `M0`、`M1`、`M3` | 已完成 | [#2](https://github.com/AMindFlow/WorKernel/issues/2) | [subagent-modes.md](../specs/official/subagent-modes.md)、[cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md) | [v2.2.1 立项规格](sources/coco_workernel_design_v2.2.1.md) |
| `WK-REQ-003` | 三箱洁净室验证裁判（`Box-1` 离线构建、`Box-2A` 受信私有 Oracle 控制器、`Box-2B` Worker 测试箱）与闭合四元组有界失败反馈 | `M2` | 已完成 | [#3](https://github.com/AMindFlow/WorKernel/issues/3) | [cleanroom-referee.md](../specs/official/cleanroom-referee.md) | [v2.2.1 立项规格](sources/coco_workernel_design_v2.2.1.md) |
| `WK-REQ-004` | 纯确定性 SQLite `WAL` 状态机、`CLOCK_CONTINUOUS_TIME` 单调时钟租约恢复、macOS `setsid/kqueue/SIGKILL` 零残留 Runner 与代办网关 | `M1` | 已完成 | [#4](https://github.com/AMindFlow/WorKernel/issues/4) | [kernel-and-runner.md](../specs/official/kernel-and-runner.md) | [v2.2.1 立项规格](sources/coco_workernel_design_v2.2.1.md) |
| `WK-REQ-005` | Secure Enclave / `LocalAuthentication` 硬件与交互式 TTY 审批签发 CLI（`workernel approval.sign`）、双模 `00~99` Obsidian Vault `_workernel/` `RENAME_EXCL` 账本写入、`vault.propose` 受控知识提案、`lease_epoch` 自锁与按需惰性 `LOCAL_ONLY` 隐私分流 | `M0`、`M2`、`M3.5` | 已完成 | [#5](https://github.com/AMindFlow/WorKernel/issues/5) | [vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md)、[human-interactive-approval.md](../specs/official/human-interactive-approval.md)、[vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md) | [v2.2.2 立项规格](sources/coco_workernel_design_v2.2.2.md) |
| `WK-REQ-006` | `workernel` CLI / `workernel-mcp` 12 操作完整 JSON Schema 1:1 对等契约、`wave.dispatch` 端到端工位物化与受管 Worker 编排、`workernel doctor` 平台能力探针、本机一键入口安装与双宿主端到端验收 | `M0`、`M3`、`M3.5` | 已完成 | [#6](https://github.com/AMindFlow/WorKernel/issues/6) | [platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)、[cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md)、[wave-runtime-orchestration.md](../specs/official/wave-runtime-orchestration.md)、[vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md) | [v2.2.2 立项规格](sources/coco_workernel_design_v2.2.2.md) |

## 原始需求快照索引（`sources/`）

`docs/requirements/sources/` 保存经用户确认并通过冷启动架构复审的不可变原始立项规格，默认不整目录读取，仅在任务命中对应章节时按需查阅。

| 文件 | 来源与日期 | 适用范围 | 备注 |
| --- | --- | --- | --- |
| [coco_workernel_design_v2.2.2.md](sources/coco_workernel_design_v2.2.2.md) | `CoCo (WorKernel + ManaKit)` 项目启动规格说明书 `v2.2.2`（2026-12-22，当前权威快照） | 新增 §2.5 第 5 条四层双速知识同步律与 `vault.propose` 受控提案通道，对齐 M3.5 人类首次试用收口 | 权威不可变快照，替代 `v2.2.1` |
| [coco_workernel_design_v2.2.1.md](sources/coco_workernel_design_v2.2.1.md) | `CoCo (WorKernel + ManaKit)` 项目启动规格说明书 `v2.2.1`（2026-12-21，历史快照） | 修订 `local_private_vault_path` 为用户可配置、默认 `~/Documents/CoCo/Vault` 且按需惰性创建 | 已被 `v2.2.2` 替代，保留历史只读 |
| [coco_workernel_design_v2.2.md](sources/coco_workernel_design_v2.2.md) | `CoCo (WorKernel + ManaKit)` 项目启动规格说明书 `v2.2`（2026-12-21，历史快照） | 原始冷启动基线 | 已被 `v2.2.1` 替代，保留历史只读 |
