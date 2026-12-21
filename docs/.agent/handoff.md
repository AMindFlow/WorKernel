---
summary: 保存 WorKernel M1 完成与 M2 开工交接基线、最小物理闭环交付清单与验证入口。
read_when:
  - 新会话冷启动接手 WorKernel M2 研发任务
  - 核对 M1 红测验收结果与进入 M2 的即时入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M1 PR 合入生效）
- **当前阶段**：`M2`（三箱洁净室裁判 + 硬件签名审批 + 双云 Vault 账本；`M0` 与 `M1` 已完成）
- **关联立项规格**：[coco_workernel_design_v2.2.1.md](../requirements/sources/coco_workernel_design_v2.2.1.md)
- **Checkpoint 来源**：手工提炼（M1 结项收口，2026-12-22）

## 即时接手

- **已完成进展（`M1`）**：
  - 交付 `workernel/fence/`（`0700` 防软链控制面与 `MITNC-1.0` 白名单校验、Seatbelt 最小策略、`LOCAL_PEERPID` + 256-bit 令牌鉴权、`1c` 过滤投影箱、`O_NOFOLLOW_ANY` 双遍静止 `SEALING` 收获、`host_fence`/`box_run`）、`workernel/kernel/`（私有裸仓零委托洁净 Git、`mach_continuous_time` 双时钟、SQLite `WAL + BEGIN IMMEDIATE` CAS 状态机、`ipc_idempotency`/`op_journal`、`WorkernelDaemon` `os.replace` 热重绑）与 `workernel/runner/`（预写式 XNU Coalition `kqueue`/`proc_signal_with_audittoken` 零残留回收与 `QUARANTINED_DIRTY` Fail-Closed 隔离）。
  - 全量 84 项 M0+M1 自动化与红队测试在真机 macOS 27.2 上全部通过；晋升 M1 三份规格至 `official/` 并冻结 M2 两份 `spike/` 规格。
- **下一步直接动作（`M2` 开工）**：
  1. 在独立特性分支 / `git worktree` 按 `docs/specs/spike/{cleanroom-referee,vault-ledger-and-approvals}.md` 先行编写独立红队与属性测试。
  2. 落地 `workernel/cleanroom/`、`workernel/fence/enclave.py` 与 `workernel/vault/` 并通过全部 M2 红测门禁。
- **待按需读取路径**：
  - [cleanroom-referee.md](../specs/spike/cleanroom-referee.md)
  - [vault-ledger-and-approvals.md](../specs/spike/vault-ledger-and-approvals.md)
- **验证入口**：
  - `pytest`、`managit check`、`manakit check`

## 未决风险与阻塞

- 跨阶段动态门禁：`M2` 须闭环 `refs/coco/*` 原子租约与 `UNKNOWN` 对账红测；`M3` 须闭环双宿主运行期动态 Hook 实测（当前 `native_tamed_admitted` 仍保守为 `false`）。
