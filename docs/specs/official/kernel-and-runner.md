# 确定性 SQLite 状态机、单调时钟租约与零残留 macOS Runner（`kernel-and-runner`）

定义 `M1` 阶段 `runtime.db` 持久化状态机、含休眠连续单调时钟（`mach_continuous_time`）有界恢复、`op_journal` 幂等对账与 macOS XNU Coalition 零残留进程房 Runner。

## WK-KERN-001 SQLite `WAL + BEGIN IMMEDIATE` 状态机与崩溃幂等日志

- **要求** `runtime.db` 强制启用 `PRAGMA journal_mode=WAL`、`synchronous=FULL`、`foreign_keys=ON`，全部状态跃迁在 `BEGIN IMMEDIATE` 事务中通过单调 `state_version` 乐观锁（CAS）串行化；`Attempt` 状态严格遵循合法有向图 `CREATED -> ACTIVE -> SEALING -> HARVESTED | FAILED | SUPERSEDED | EXPIRED | QUARANTINED_DIRTY`；纯状态 IPC 请求与 `ipc_idempotency(attempt_id, request_id, req_sha256, resp_json)` 同事务提交（同 `request_id` 异 `req_sha256` 报冲突拒止）；副作用请求须先落库 `op_journal(op_id, request_id, state='INIT', deterministic_target_id)` 再执行，崩溃重启按 `deterministic_target_id` 对账收敛。
- **来源** [AMindFlow/WorKernel#4](https://github.com/AMindFlow/WorKernel/issues/4) · M1。
- **验收** 并发 CAS 冲突测试、幂等重放/载荷篡改冲突测试与 `op_journal` 中断恢复测试 100% 通过。

## WK-KERN-002 `mach_continuous_time` 双时钟租约与有界热重绑（禁复活过期任务）

- **要求** 租约持久化 `boot_uuid`（`kern.bootsessionuuid`）、`lease_expires_cont_ns`、`hard_deadline_cont_ns`（基于 Darwin `mach_continuous_time` + `mach_timebase_info`）与 `hard_deadline_utc`；守护进程崩溃重启热重绑（`os.replace` 替换 `ipc/broker.sock`）及每次 IPC/Hook 鉴权均在单事务内同时校验四条件：`boot_uuid` 一致、`attempt.status == 'ACTIVE'` 且为当前 `current_attempt_id`、`now_cont_ns < lease_expires_cont_ns` 且 `< hard_deadline_cont_ns`、`now_utc < hard_deadline_utc`。任一超期或时钟读取异常一律转 `EXPIRED` 并清剿该 `Attempt` 名下全部房间；活跃未超期 Worker 支持平滑心跳续租（受 `hard_deadline_cont_ns` 上限约束）。
- **来源** [AMindFlow/WorKernel#4](https://github.com/AMindFlow/WorKernel/issues/4) · M1。
- **验收** 模拟系统墙钟回拨试图复活已超连续单调截止点的租约 100% 拒止并转 `EXPIRED`；正常活跃 Worker 心跳续租并在 `workerneld` 重启热重绑后继续完成执行。

## WK-KERN-003 预写式 XNU Coalition 零残留 Runner 与 `QUARANTINED_DIRTY` 隔离

- **要求** `runtime.db` 维护一对多表 `attempt_executions(exec_id, attempt_id, launchd_label, coalition_id, status, deadline_cont_ns)`，调用 `launchctl bootstrap gui/<uid>` 前必须先事务写入 `status='SPAWNING'` 与确定性标签 `com.coco.workernel.<boot8>.<attempt_id>.<exec_id>`；入房执行封装器设置进程组独立（`setsid/setpgid`）与硬超时自毁，结合 `kqueue(EVFILT_PROC)` 监听退出、`proc_listpids` + `PROC_PIDCOALITIONINFO` 枚举全部子孙进程并以 `proc_signal_with_audittoken` 发送 `SIGTERM` -> 宽限期后 `SIGKILL` 直到 `coalition_info_resource_usage` 确认 `live_tasks == 0` 再 `launchctl bootout`。若内核遥测报错或归属不明，**严禁按空房间放行**，必须立即将 `Attempt` 置为 `QUARANTINED_DIRTY` 阻断收割。
- **来源** [AMindFlow/WorKernel#4](https://github.com/AMindFlow/WorKernel/issues/4) · M1。
- **验收** 红队测试派生双 `fork` 驻留进程并对父进程/守护进程执行 `kill -9`，恢复清场后孤儿进程残留严格为 `0`；注入遥测故障后 `Attempt` 100% 转入 `QUARANTINED_DIRTY` 且拒绝收割。

## 设计决定

- **统一通过 `workerneld` 拉起 XNU 房间**：鉴于宿主内层工具沙箱限制，`workernel-box-run` 只做 Base64 载荷 Socket RPC，由外层 `workerneld` 统一预写落库并经 `launchctl bootstrap` + Seatbelt 执行。
