---
summary: 承载 WorKernel 已确认的 M0 至 M3 阶段路线图、关键交付物、红蓝对抗退出门禁与当前聚焦阶段。
read_when:
  - 确认 WorKernel 当前所处里程碑阶段、交付物范围或红测退出门禁
  - 规划当前阶段 spike 规格拆解与跨仓（WorKernel / ManaKit）联调节点
  - 阶段切换或里程碑验收后更新路线图进度状态
---

# 项目路线图（Roadmap）

> 本路线图依据已确认并通过冷启动架构复审的立项规格 [coco_workernel_design_v2.2.1.md](../requirements/sources/coco_workernel_design_v2.2.1.md) 制定。仅对当前活跃阶段在 `docs/specs/spike/` 拆解细粒度规格，跨仓宿主钩子与 Vault 校验器由姊妹仓库 `AMindFlow/ManaKit` 协同推进。

## 愿景与最终目标

- 长期定位与范围边界以 [项目概述](overview.md) 为准。
- **核心目标**：在 macOS 上交付可被 `Codex` 与 `Antigravity (AGY)` 原生接入的确定性多 Agent 工作内核，通过物理围栏、三箱洁净室裁判与双模 `00~99` Obsidian Vault 双云账本，实现可验证、零越权、可跨设备断点接续的并行研发闭环。

## 阶段进度表

| 阶段 | 阶段目标与关键交付物 | 验收退出条件（红测门禁） | 关联需求 / 规格 | 状态 |
| --- | --- | --- | --- | --- |
| `M0` | **平台探针实证与契约冻结**：完成 macOS `sandbox-exec` 嵌套可行性、Secure Enclave / `LocalAuthentication` 非导出签名、云盘挂载目录 `renameatx_np(RENAME_EXCL)` 语义及宿主 Hook 边界 4 项 PoC 实测；冻结准入矩阵与 `M1` 规格。 | 4 项 PoC 脚本全部输出真实实测报告；不支持 `RENAME_EXCL` 或嵌套沙箱的降级策略在 `docs/specs/` 明确冻结，零假设残留。 | [platform-admission-matrix.md](../specs/official/platform-admission-matrix.md) | 已完成 |
| `M1` | **最小物理闭环（Kernel + 1c Fence + Runner）**：落地 `~/.agents/.coco/workernel/`（`0700`）、私有裸库与三轨 `git worktree`、`LOCAL_PEERPID` Socket 鉴权、`SEALING` 双读快照收获、SQLite 状态机、`CLOCK_CONTINUOUS_TIME` 租约与零残留 Runner。 | 恶意测试进程尝试跨工位读写、Symlink 逃逸、伪造 Socket 身份、直写 `.git`、`SEALING` 期间并发改文件均 100% 被拦截；`kill -9` 后孤儿进程残留为 `0` 且活跃 Worker 平滑续租。 | [fence-and-leases.md](../specs/official/fence-and-leases.md)、[subagent-modes.md](../specs/official/subagent-modes.md)、[kernel-and-runner.md](../specs/official/kernel-and-runner.md) | 已完成 |
| `M2` | **三箱洁净室裁判 + 硬件签名审批 + 双云 Vault 账本**：落地 `Box-1/2A/2B` 三箱验证流水线、四元组有界脱敏反馈、Secure Enclave 硬件签名审批单、`_workernel/` JCS 账本写入器、`CURRENT.md` 派生器与 `LOCAL_ONLY` 隐私分流。 | 故意针对公开测试硬编码作弊的候选在 `Box-2A` 私有 Oracle 下 100% 败露且不泄露私有断言；篡改 `AP-*.json` 验签失败；双端并发写触发冲突零静默覆盖；`UNKNOWN` 未对账前重试 100% 拒止。 | [cleanroom-referee.md](../specs/official/cleanroom-referee.md)、[vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md) | 已完成 |
| `M3` | **双宿主联调（Codex + AGY）与端到端实战验收**：联调 `ManaKit` 宿主适配包，打通 `native_tamed` / `workernel_managed` / `native_trusted` 三模式切换、Track-A 回执净化自动升档、`workernel doctor` 自检与完整并行交付实战。 | 在真实样例项目上分别用 `Codex` 与 `AGY` 跑通三轨并行开发 -> 三箱裁判返工 -> 硬件签名审批 -> 模拟断电跨会话凭 Vault `CURRENT.md` 零隐式上下文接续结单。 | [cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md) | 已完成 |
| `M3.5` | **人类首次试用收口与双速知识同步**：打通 `wave.dispatch` 自动工位物化 / `.coco-context/` / `WorkernelDaemon` / `AttemptLoopbackProxy` / `hook-state.json` / 受管无头 Worker 与 `wave.status`/`wave.wait`；新增人类交互 TTY `workernel approval.sign`（物理排除于 MCP）；落地 `vault.propose` 受控知识提案、全 12 工具完整 MCP JSON Schema 与本机隔离 venv 入口安装。 | `pytest` 226/226 全绿；`wave.dispatch` -> 受管 Worker -> `wave.wait` -> `attempt.seal` 零手工拼装闭环；`approval.sign` 非 TTY 拒止且 MCP 不可达；`vault.propose` 防泄密与 `LOCAL_ONLY` 阻断；`TOOL_DEFINITIONS` 零空 `{}` 属性。 | [wave-runtime-orchestration.md](../specs/official/wave-runtime-orchestration.md)、[human-interactive-approval.md](../specs/official/human-interactive-approval.md)、[vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md) | 已完成 |

## 当前聚焦阶段

- **当前状态**：`M0`–`M3.5` 路线图全部里程碑已完成（具备完整人类首次开箱试用闭环）。
- **已闭环交付**：
  1. 共享服务层 `WorKernelService` 驱动 12 个标准操作 CLI <-> MCP 完整 JSON Schema 1:1 对等，涵盖 `wave.dispatch`/`wave.status`/`wave.wait` 端到端工位物化与受管 Worker 编排及 `vault.propose` 受控提案投递。
  2. CLI 专属交互式 TTY `workernel approval.sign`（Swift `LAContext` 真机验证 + 受保护本地审批键 + 双仓 P-256 交叉验签），与本机隔离 venv 一键入口安装 `scripts/install_local_bins.sh`。
- **阶段同步**：[当前状态](current-state.md)、[需求总览](../requirements/overview.md) 与 [交接文档](../.agent/handoff.md) 已同步至 `M3.5` 结项基线。

## 未决规划决策

- `M0` 已实测锁定：APFS 挂载（含 Google Drive Mirror）支持 `renameatx_np(RENAME_EXCL)` 返回 `EEXIST (17)`；非 APFS（实测 `msdos` 返回 `ENOTSUP=45` 且 `link()` 亦 `ENOTSUP=45`）严格按 `v2.2.1` §3.5 拒绝作为 `VaultFS` 机器账本存储。
- 保守准入原则持续生效：在未获得外部真实宿主工作区钩子 Fail-Closed 正面运行期证明前，`workernel doctor` 与 `manakit adapter doctor` 持续如实报告 `native_tamed_admitted = false` 并强制 `Track-A` 运行于 `workernel_managed`。
