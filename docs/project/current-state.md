---
summary: 记录 WorKernel 当前所处里程碑（M2，M0/M1 已完成）、已验证最小物理闭环基线与验证入口。
read_when:
  - 了解 WorKernel 当前所处阶段、M1 已交付内核能力或阶段性平台风险
  - 查找当前仓库已确认的文档检查、探针或测试命令入口
  - 阶段或里程碑切换后同步更新项目现状基线
---

# 当前状态

> 本文件采用缓更新策略，主要在阶段/里程碑切换、验证入口变更或阶段性风险调整时更新，不重复 [项目概述](overview.md) 中的长期信息。日常在途进度请直接从 [跨会话交接文档](../.agent/handoff.md)（或特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`）切入。

## 基线状态

- **当前阶段**：`M2` — 三箱洁净室裁判 + 硬件签名审批 + 双云 Vault 账本（`M0` 与 `M1` 最小物理闭环已完成，`fence-and-leases`、`subagent-modes`、`kernel-and-runner` 三份规格已晋升 `official/`，`M2` 两份规格已冻结于 `docs/specs/spike/`）。
- **默认分支**：`main`（遵循 GitHub Flow；特性开发在独立分支 / `git worktree` 中进行并经交叉审查后合入）。
- **开源/源码可用协议**：`MIT + NO CLAUDE License (MITNC-1.0)`（`pyproject.toml` 已声明 `license = "LicenseRef-MITNC-1.0"`，零第三方运行期依赖）。

## 阶段焦点

- 依据 `docs/specs/spike/{cleanroom-referee,vault-ledger-and-approvals}.md` 落地 `Box-1/2A/2B` 三箱裁判、四元组脱敏反馈、Secure Enclave / P-256 审批回执、`_workernel/` `RENAME_EXCL` 账本、`lease_epoch` 围栏自锁、`UNKNOWN` 只读对账与惰性 `LOCAL_ONLY` 分流。

## 未决决策与已知风险

- **跨阶段待闭环门禁**：`M1` 已闭环 Coalition `SPAWNING` 崩溃 / 遥测故障 `QUARANTINED_DIRTY` / 时钟回拨红测；`refs/coco/*` 原子租约与意图对账红测将在 `M2` 闭环，双宿主运行期动态 Hook 验真将在 `M3` 闭环（在此之前保守保持 `native_tamed_admitted = false`）。
- **未签名 CLI 的 Secure Enclave 边界**：无 Apple provisioning profile / entitlement 时 `kSecAttrTokenIDSecureEnclave` 返回 `-34018`，生产与测试须诚实标注 `signer_tier`。

## 验证入口

- 文档防漂移检查：`managit check` 与 `manakit check`
- M0 平台探针诊断：`PYTHONPATH=. python3 -m workernel.interfaces.cli doctor --full-probes --json`
- 全量自动化与红队测试：`pytest`（`tests/test_m0_probes.py` + `tests/test_m1_*.py`）

## 下一步建议阅读

- 即时接手与下一步动作：[跨会话交接文档](../.agent/handoff.md)
- 阶段目标与红测门禁：[项目路线图](roadmap.md)
- 已生效规格：[fence-and-leases.md](../specs/official/fence-and-leases.md)、[subagent-modes.md](../specs/official/subagent-modes.md)、[kernel-and-runner.md](../specs/official/kernel-and-runner.md)
- M2 冻结规格：[cleanroom-referee.md](../specs/spike/cleanroom-referee.md)、[vault-ledger-and-approvals.md](../specs/spike/vault-ledger-and-approvals.md)
