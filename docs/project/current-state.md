---
summary: 记录 WorKernel M0–M3 全量里程碑结项基线、CLI/MCP 对等接口与端到端实战验证入口。
read_when:
  - 了解 WorKernel 已交付的全部内核能力与平台安全边界结论
  - 查找当前仓库已确认的文档检查、探针、CLI/MCP 与全量测试命令入口
  - 后续迭代或跨仓联调前核对项目基线
---

# 当前状态

> 本文件采用缓更新策略，主要在阶段/里程碑切换、验证入口变更或阶段性风险调整时更新，不重复 [项目概述](overview.md) 中的长期信息。日常在途进度请直接从 [跨会话交接文档](../.agent/handoff.md)（或特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`）切入。

## 基线状态

- **当前阶段**：`M0`–`M4` 全部完成（含新设备冷启动 `COLD_START.md` + `scripts/bootstrap_macos.sh`、纯 Apple 原生 SwiftUI `CoCo Setup.app` / `workernel-setup` 配置与 Touch ID 授权应用、CLI 专属 `workernel setup` 全局 MCP 注册与体检、第 13 个规范 CLI/MCP 操作 `vault.read` 跨沙箱只读知识库检索，以及全部 M0–M3.5.2 内核与目录治理基线，`docs/specs/spike/` 已清空）。
- **默认分支**：`main`（遵循 GitHub Flow；特性开发在独立分支 / `git worktree` 中进行并经交叉审查后合入）。
- **开源/源码可用协议**：`MIT + NO CLAUDE License (MITNC-1.0)`（`pyproject.toml` 已声明 `license = "LicenseRef-MITNC-1.0"`，零第三方运行期依赖）。

## 阶段焦点

- **M4 冷启动、原生 GUI 与默认知识库可读性基线**：新 Mac 可凭 `COLD_START.md` 与 `scripts/bootstrap_macos.sh` 从 0 安装全部 7 个入口及本地编译签名的 `~/.agents/.coco/apps/CoCo Setup.app`（`workspace_home` 仍严格惰性不预建）；`workernel-mcp` 新增第 13 个规范工具 `vault.read`，配合 `workernel setup register-mcp` 与 `ManaKit` 的 `.coco-context/` + AGY `rules/AGENTS.md`，使 Codex CLI、Codex Desktop 与 AGY CLI 默认可读活跃 Cloud / `LOCAL_ONLY` 项目知识库。
- **M3.5.2 目录治理基线**：内部控制面 `~/.agents/.coco` 仅初始化 `credentials/`、`workernel/` 与 `config.json`（移除 4 个悬空旧子目录预建并安全清理空目录，其余运行子目录按需 `0700` 创建）；用户可见工作区统一由 `workspace_home`（默认 `~/Documents/CoCo`）按需惰性派生 `Cloud`/`Vault`/`Codesktop`/`Cleanroom`；三箱与候选核验目录收敛至 `Cleanroom/` 并经 Darwin Seatbelt 严密隔离同级目录，内部 Git/Enclave 瞬态临时文件收敛至 `<COCO_HOME>/workernel/tmp/`。

- 保持 `WorKernel` 与 `ManaKit` 双仓接口契约、`MITNC-1.0` 零 Claude 红线与 macOS 真机红测回归稳定。

## 未决决策与已知风险

- **保守准入结论**：`AGY 1.6.1` 与 `Codex CLI 0.174.0` 均不支持 `SubagentStop` 回执文本替换（Track-A 强制 `workernel_managed`），且尚未完成外部真实宿主运行期 Fail-Closed 全条件验证，故持续保守报告 `native_tamed_admitted = false`。
- **未签名 CLI 的 Secure Enclave 边界**：无 Apple provisioning profile / entitlement 时 `kSecAttrTokenIDSecureEnclave` 返回 `-34018`，`MacOSHardwareHumanSigner` 强制 `interactionNotAllowed = true` / `touchIDAuthenticationAllowableReuseDuration = 0` 并诚实标注 `signer_tier`。

## 验证入口

- 文档防漂移检查：`managit check` 与 `manakit check`
- 平台探针诊断：`PYTHONPATH=. python3 -m workernel.interfaces.cli doctor --full-probes --json`
- MCP stdio 服务：`PYTHONPATH=. python3 -m workernel.interfaces.mcp_server`
- 全量自动化、属性与双宿主端到端测试：`pytest`（`tests/test_m0_probes.py` + `tests/test_m1_*.py` + `tests/test_m2_*.py` + `tests/test_m3_*.py`）

## 下一步建议阅读

- 即时接手与总结：[跨会话交接文档](../.agent/handoff.md)
- 阶段目标与红测门禁：[项目路线图](roadmap.md)
- 已生效规格：[platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)、[fence-and-leases.md](../specs/official/fence-and-leases.md)、[cleanroom-referee.md](../specs/official/cleanroom-referee.md)、[vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md)、[cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md)、[cold-start-and-macos-setup-gui.md](../specs/official/cold-start-and-macos-setup-gui.md)
