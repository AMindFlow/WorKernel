---
summary: 记录 WorKernel 当前所处里程碑（M1，M0 已完成）、阶段焦点、实测平台约束与验证命令入口。
read_when:
  - 了解 WorKernel 当前所处阶段、M0 实测结论或阶段性平台风险
  - 查找当前仓库已确认的文档检查、探针或测试命令入口
  - 阶段或里程碑切换后同步更新项目现状基线
---

# 当前状态

> 本文件采用缓更新策略，主要在阶段/里程碑切换、验证入口变更或阶段性风险调整时更新，不重复 [项目概述](overview.md) 中的长期信息。日常在途进度请直接从 [跨会话交接文档](../.agent/handoff.md)（或特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`）切入。

## 基线状态

- **当前阶段**：`M1` — 最小物理闭环（`M0` 4 项 macOS 27.2 底层探针已实证完成，[platform-admission-matrix.md](../specs/official/platform-admission-matrix.md) 已晋升 `official/`，`M1` 三份 `spike/` 规格与 `pyproject.toml` 已落地）。
- **默认分支**：`main`（遵循 GitHub Flow；特性开发在独立分支 / `git worktree` 中进行并经交叉审查后合入）。
- **开源/源码可用协议**：`MIT + NO CLAUDE License (MITNC-1.0)`（`pyproject.toml` 已声明 `license = "LicenseRef-MITNC-1.0"`，严禁调用 Claude 模型处理本仓内容）。

## 阶段焦点

- 依据 `docs/specs/spike/{fence-and-leases,subagent-modes,kernel-and-runner}.md` 推进 `M1` 独立红队测试与内核核心模块（控制面围栏、私有裸仓洁净 Git、`1c` 投影箱、`LOCAL_PEERPID` 鉴权、`SEALING` 双遍收获与 XNU Coalition 零残留 Runner）。

## 未决决策与已知风险

- **Darwin 27.2 `openat` 标志约束**：实测 `O_NOFOLLOW | O_NOFOLLOW_ANY` 组合返回 `EINVAL (22)`，必须单独传入 `O_NOFOLLOW_ANY (0x20000000)` 以拦截叶子与父目录软链（`ELOOP=62`）。
- **未签名 CLI 的 Secure Enclave 边界**：无 Apple provisioning profile / `keychain-access-groups` entitlement 时，`kSecAttrTokenIDSecureEnclave` 返回 `-34018`；`LAContext(interactionNotAllowed=true)` 100% 拒止无人工交互调用（`-1004`），生产硬件签名需带签名构建并在证据中诚实标注 `signer_tier`。
- **双宿主 `SubagentStop` 与跨阶段动态门禁**：`AGY 1.6.1` 与 `Codex CLI 0.174.0` 内嵌 Schema 均不支持替换子代理返回父会话的文本（Track-A 强制升档 `workernel_managed`）；两宿主运行期动态 Hook 验真归入 `M3`、Coalition 故障/时钟回拨红测归入 `M1`、`refs/coco/*` 原子租约红测归入 `M2`，在此之前 `native_tamed_admitted` 默认保守为 `false`。

## 验证入口

- 文档防漂移检查：`managit check`
- M0 平台探针诊断：`PYTHONPATH=. python3 -m workernel.interfaces.cli doctor --full-probes --json`
- 自动化测试：`pytest`（`tests/test_m0_probes.py`）

## 下一步建议阅读

- 即时接手与下一步动作：[跨会话交接文档](../.agent/handoff.md)
- 阶段目标与红测门禁：[项目路线图](roadmap.md)
- M0 实测准入矩阵：[platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)
- 需求编号与 `v2.2.1` 设计快照：[需求总览](../requirements/overview.md)
