---
summary: 保存 WorKernel M0 完成与 M1 开工交接基线、已实测 macOS 27.2 约束、下一步动作与验证入口。
read_when:
  - 新会话冷启动接手 WorKernel M1 研发任务
  - 核对 M0 实测交付与进入 M1 的即时入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M0 PR 合入生效）
- **当前阶段**：`M1`（最小物理闭环；`M0` 平台探针实证与契约冻结已完成）
- **关联立项规格**：[coco_workernel_design_v2.2.1.md](../requirements/sources/coco_workernel_design_v2.2.1.md)
- **Checkpoint 来源**：手工提炼（M0 结项收口，2026-12-22）

## 即时接手

- **已完成进展（`M0`）**：
  - 同步刷新权威 `v2.2.1` 快照，登记 GitHub Issues `#1`–`#6`。
  - 落地 `pyproject.toml`（`license = "LicenseRef-MITNC-1.0"`，零运行期第三方依赖）、`workernel/probes/` 四项 macOS 实证探针、`workernel doctor --full-probes --json` 与 `tests/test_m0_probes.py`。
  - 冻结并晋升 [platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)，并在 `docs/specs/spike/` 冻结 `M1` 三份规格（`fence-and-leases.md`、`subagent-modes.md`、`kernel-and-runner.md`）。
- **下一步直接动作（`M1` 开工）**：
  1. 在独立特性分支 / `git worktree` 中先由独立测试工位按 `M1` 三份 `spike/` 规格编写红队与属性测试。
  2. 实施 `workernel/kernel/`、`workernel/fence/` 与 `workernel/runner/` 最小物理闭环并全量通过越权、逃逸、`kill -9` 零残留与续租红测。
- **待按需读取路径**：
  - [platform-admission-matrix.md](../specs/official/platform-admission-matrix.md)
  - [fence-and-leases.md](../specs/spike/fence-and-leases.md)
  - [subagent-modes.md](../specs/spike/subagent-modes.md)
  - [kernel-and-runner.md](../specs/spike/kernel-and-runner.md)
- **验证入口**：
  - 文档防漂移检查：`managit check`
  - 探针与测试：`pytest`、`PYTHONPATH=. python3 -m workernel.interfaces.cli doctor --full-probes --json`

## 未决风险与阻塞

- 跨阶段动态门禁（按 `WK-M0-005` 显式登记，在闭环前均按 Fail-Closed 保守运行）：
  - `M1`：XNU Coalition `SPAWNING` 崩溃、遥测故障 `QUARANTINED_DIRTY` 与系统时钟回拨/休眠单调租约红测。
  - `M2`：`refs/coco/*` 原子租约与意图对账红测。
  - `M3`：双宿主运行期动态 Hook 实测（当前仅完成内嵌 Schema 探测，`runtime_hook_execution_verified = false`，`native_tamed_admitted` 默认保守为 `false`）。
- `M1` 须严格遵循 Darwin `O_NOFOLLOW_ANY` 单标志约束、`workerneld` 外层统一拉起 XNU 房间及未签名 CLI 的 `signer_tier` 诚实标注。
