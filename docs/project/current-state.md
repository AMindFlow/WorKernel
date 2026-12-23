---
summary: 记录 WorKernel M0–M4 与 Vault v2 双模对称架构结项基线、CLI/MCP 对等接口及验证入口。
read_when:
  - 了解 WorKernel 已交付的全部内核能力、Vault v2 边界与平台安全结论
  - 查找当前仓库已确认的文档检查、探针、CLI/MCP 与全量测试命令入口
  - 规划 M5 或跨仓联调前核对项目基线
---

# 当前状态

> 本文件采用缓更新策略，主要在阶段/里程碑切换、验证入口变更或阶段性风险调整时更新，不重复 [项目概述](overview.md) 中的长期信息。日常在途进度请直接从 [跨会话交接文档](../.agent/handoff.md)（或特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`）切入。

## 基线状态

- **当前阶段**：`M0`–`M4` 及 Vault v2 双模对称架构升级全部完成，进入 `M5` 演进规划阶段（`docs/specs/spike/` 已清空）。
- **默认分支**：`main`（遵循 GitHub Flow；特性开发在独立分支 / `git worktree` 中进行并经跨家交叉审查、CI 与 Merge Queue 合入）。
- **开源/源码可用协议**：`MIT + NO CLAUDE License (MITNC-1.0)`（`pyproject.toml` 已声明 `license = "LicenseRef-MITNC-1.0"`，零第三方运行期依赖）。

## 已交付核心基线

- **Vault v2 纯编码双模对称基线**：仅约束编码项目，`contract.freeze` 固定 `specs_authority = "repo"`（代码仓 `docs/specs/` 与 `docs/project/roadmap.md` 为唯一真源）；`vault.read`、`vault.propose` 与 `export_coco_context` 全面对齐 Vault v2 单根 `AGENTS.md`、项目 `README.md`、分领域 `pitfalls/<domain>.md`、`adr/` 与双模对称 `10 - 🧠 Global/`（`LOCAL_ONLY` 私有库独立拥有全局记忆与 `00 - 📪 Inbox/proposals/`，严密阻断写入或重叠云库）。
- **M4 冷启动、原生 GUI 与默认知识库可读基线**：新 Mac 可凭 `COLD_START.md` 与 `scripts/bootstrap_macos.sh` 从 0 安装全部 7 个入口及本地编译签名的 `~/.agents/.coco/apps/CoCo Setup.app`（`workspace_home` 仍严格惰性不预建）；`workernel-mcp` 暴露全部 13 个含完整 JSON Schema 工具（含 `vault.read` 与 `vault.propose`，物理排除 `setup`、`approval.sign`、`cleanroom`）。
- **M0–M3.5.2 内核与目录治理基线**：隐藏控制面 `~/.agents/.coco`（`0700`）与用户工作区 `workspace_home`（默认 `~/Documents/CoCo`，惰性派生 `Cloud`/`Vault`/`Codesktop`/`Cleanroom`）解耦；三轨受管 Worker 真 CLI 闭环、三箱洁净室裁判（Darwin Seatbelt 同级目录硬隔离）、Touch ID 交互审批与 `_workernel/` `RENAME_EXCL` 不可变账本全量稳定。

## 未决决策与已知风险

- **保守准入结论**：`AGY 1.6.1` 与 `Codex CLI 0.174.0` 均不支持 `SubagentStop` 回执文本替换（Track-A 强制 `workernel_managed`），且尚未完成外部真实宿主运行期 Fail-Closed 全条件验证，故持续保守报告 `native_tamed_admitted = false`。
- **未签名 CLI 的 Secure Enclave 边界**：无 Apple provisioning profile / entitlement 时 `kSecAttrTokenIDSecureEnclave` 返回 `-34018`，`MacOSHardwareHumanSigner` 强制 `interactionNotAllowed = true` / `touchIDAuthenticationAllowableReuseDuration = 0` 并诚实标注 `signer_tier`。

## 验证入口

- 文档防漂移检查：`manakit check`
- 平台探针诊断：`workernel doctor --full-probes --json`
- MCP stdio 服务：`workernel-mcp`
- 全量自动化、属性与双宿主端到端测试：`pytest`（无外层沙箱运行）

## 下一步建议阅读

- 即时接手与总结：[跨会话交接文档](../.agent/handoff.md)
- 阶段目标与 `M5` 规划：[项目路线图](roadmap.md)
- 已生效规格：[platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)、[fence-and-leases.md](../specs/official/fence-and-leases.md)、[cleanroom-referee.md](../specs/official/cleanroom-referee.md)、[vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md)、[vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md)、[cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md)、[cold-start-and-macos-setup-gui.md](../specs/official/cold-start-and-macos-setup-gui.md)
