---
summary: 保存 WorKernel M0–M3 全量结项基线、CLI/MCP 双接口与双宿主崩溃接续交付清单及验证入口。
read_when:
  - 新会话冷启动接手 WorKernel 后续维护或与 ManaKit 跨仓联调
  - 核对 M0–M3 完整交付状态与验证命令
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M3 PR 合入生效）
- **当前阶段**：`M0`–`M3` 全部完成
- **关联立项规格**：[coco_workernel_design_v2.2.1.md](../requirements/sources/coco_workernel_design_v2.2.1.md)
- **Checkpoint 来源**：手工提炼（M3 结项收口，2026-12-22）

## 即时接手

- **已完成进展（`M0`–`M3` 全部闭环）**：
  - `M0`：实测 macOS 27.2 四项底层探针并冻结准入矩阵 [platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)。
  - `M1`：交付常驻控制面围栏、私有裸仓、`LOCAL_PEERPID` 鉴权、`SEALING` 双读收获、SQLite `WAL` 状态机、`CLOCK_CONTINUOUS_TIME` 租约与零残留 XNU Coalition Runner。
  - `M2`：交付 `Box-1/2A/2B` 三箱洁净室裁判、闭域四元组脱敏反馈、非交互 Fail-Closed `MacOSHardwareHumanSigner` 与 ECDSA P-256 JCS `AP-*.json` 验签、`renameatx_np(RENAME_EXCL)` 原子 Vault 账本、`CURRENT.md` 单向投影、`RemoteLeaseFencer` `lease_epoch` 自锁与 `UNKNOWN` 对账。
  - `M3`：交付 `workernel/interfaces/{service,cli,mcp_server}.py`（9 核心操作 CLI <-> MCP stdio 1:1 对等，支持 NDJSON 与 `Content-Length` 帧），并与 `ManaKit` 跑通隔离 `/tmp` 双宿主（`Codex` + `AGY`）五阶段端到端崩溃接续实战；晋升 [cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md) 至 `official/`（`docs/specs/spike/` 已清空）。
- **待按需读取路径**：
  - [cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md)
  - [cleanroom-referee.md](../specs/official/cleanroom-referee.md)
  - [vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md)
- **验证入口**：
  - `pytest`、`managit check`、`manakit check`

## 未决风险与阻塞

- `native_tamed_admitted` 依实测证据保守保持 `false`，Track-A 保持强制 `workernel_managed`；严禁预建 `~/Documents/CoCo/Vault` 或引入任何 Anthropic / Claude 调用（`MITNC-1.0`）。
