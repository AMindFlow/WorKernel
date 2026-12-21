---
summary: 保存 WorKernel M2 完成与 M3 开工交接基线、洁净室裁判与双模 Vault 账本交付清单及验证入口。
read_when:
  - 新会话冷启动接手 WorKernel M3 研发任务
  - 核对 M2 红测验收结果与进入 M3 的即时入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M2 PR 合入生效）
- **当前阶段**：`M3`（双宿主 `Codex` + `AGY` 联调与端到端实战验收；`M0`、`M1`、`M2` 已完成）
- **关联立项规格**：[coco_workernel_design_v2.2.1.md](../requirements/sources/coco_workernel_design_v2.2.1.md)
- **Checkpoint 来源**：手工提炼（M2 结项收口，2026-12-22）

## 即时接手

- **已完成进展（`M2`）**：
  - 交付 `workernel/cleanroom/`（薄契约冻结与有限断言静态门禁、`Box-1/2A/2B` Seatbelt 隔离与 `artifact_sha256` 绑定、闭合四元组脱敏反馈与零 holdout `EV-pub-*.json`、最小权限回环代理 `AttemptLoopbackProxy`、`MITNC-1.0` 异家盲审路由）、`workernel/fence/enclave.py`（非交互 `MacOSHardwareHumanSigner` Fail-Closed 与 ECDSA P-256 JCS `AP-*.json` 验签）及 `workernel/vault/`（严格 RFC 8785 JCS、`renameatx_np(RENAME_EXCL)` 原子账本、按需惰性 `LOCAL_ONLY` 路由、`CURRENT.md` 单向投影与 `.coco-context/` 导出、`RemoteLeaseFencer` `lease_epoch` 围栏自锁与 `UNKNOWN` 逻辑键对账）。
  - 全量 155 项 M0+M1+M2 自动化、属性与红队测试在真机 macOS 27.2 上全部通过；晋升 M2 两份规格至 `official/` 并冻结 M3 规格 [cli-mcp-and-doctor.md](../specs/spike/cli-mcp-and-doctor.md)。
- **下一步直接动作（`M3` 开工）**：
  1. 在独立特性分支 / `git worktree` 按 [cli-mcp-and-doctor.md](../specs/spike/cli-mcp-and-doctor.md) 先行编写 `CLI/MCP` 对等测试与双宿主端到端崩溃接续实战测试。
  2. 落地 `workernel/interfaces/{cli,mcp_server}.py` 并在隔离 `/tmp` 样例项目完成联调验收。
- **待按需读取路径**：
  - [cli-mcp-and-doctor.md](../specs/spike/cli-mcp-and-doctor.md)
  - [cleanroom-referee.md](../specs/official/cleanroom-referee.md)
  - [vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md)
- **验证入口**：
  - `pytest`、`managit check`、`manakit check`

## 未决风险与阻塞

- `M3` 全部双宿主端到端实战与崩溃恢复演练必须在隔离 `/tmp` 沙盒执行，严禁触碰真实 `hive` 或预建 `~/Documents/CoCo/Vault`。
