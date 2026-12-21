# 三模式 Subagent 治理与 TOCTOU 封闭契约（`subagent-modes`）

定义 `native_tamed`、`workernel_managed`、`native_trusted` 三档隔离模式的状态锁定、Track-A 自动升档与活跃房间文件 I/O 互斥门禁（`M1` 落地内核裁决引擎，`M3` 完成双宿主端到端联调）。

## WK-SUB-001 波次模式锁定与基于 M0 实测矩阵的 Track-A 自动升档

- **要求** `wave.dispatch` 时持久化锁定请求档位与各轨道实际生效档位 `effective_isolation_mode`；依据 [platform-admission-matrix.md](../official/platform-admission-matrix.md)，对 `AGY 1.6.1` 与 `Codex CLI 0.174.0`（均不支持 `SubagentStop` 替换子代理返回文本），凡接触 `tests/holdout/**` 的 Track-A 必须自动升档为 `workernel_managed` 并记录升档原因；未启用 `workernel-host-fence` 控制面围栏时，硬性禁止启用 `native_trusted`，并将 `native_tamed` 自动降级/升档至 `workernel_managed`。
- **来源** [AMindFlow/WorKernel#2](https://github.com/AMindFlow/WorKernel/issues/2) · M1/M3。
- **验收** 单元测试覆盖三种请求模式与有无外层围栏、有无 `SubagentStop` 替换能力矩阵，确认 Track-A 自动转 `workernel_managed` 且无围栏时拒开 `native_trusted`。

## WK-SUB-002 Default-Deny 会话绑定、禁 `fork` 与活跃房间文件 I/O 互斥锁

- **要求** 受管工作区内未完成四元组交叉绑定 `(child_sid, parent_sid == leader_sid, expected_role, single_use_btk CAS 0->1)` 的子会话一律 Default-Deny；拒绝带上下文继承（`fork=true`）的派生；当某 `Attempt` 存在任意尚未退出的活跃 `attempt_executions`（`SPAWNING | RUNNING | REAPING`）时，内核挂起/拒绝该 `Attempt` 的宿主原生文件读写放行，反向当文件读锁持有时拒绝启动新进程房，配合 Seatbelt 禁建软链彻底封闭 TOCTOU 窗口；同时硬性禁止读取宿主底层会话轨迹目录（`transcript*.jsonl`、`~/.codex/sessions/**`）。
- **来源** [AMindFlow/WorKernel#2](https://github.com/AMindFlow/WorKernel/issues/2) · M1/M3。
- **验收** 红队测试验证未绑定会话被拒、重放已消费 `btk` 被拒、`fork=true` 被拒、活跃房间期间文件读写被拒及读 transcript 路径被拒。

## 设计决定

- **M1 先立内核裁决原语，M3 接双宿主钩子**：`hook.register_spawn` / `hook.bind_session` / `hook.authorize_tool` 与房间互斥锁在 M1 `workerneld` 内核中闭环测试，M3 直接由 `ManaKit` `manakit hook-guard` 零延迟调用。
