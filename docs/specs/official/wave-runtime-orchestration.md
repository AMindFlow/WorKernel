# 维度规格：波次端到端物化、受管 Worker 执行与实时钩子状态协调（M3.5）

- **来源**：`WK-REQ-001` / `WK-REQ-002` / `WK-REQ-004` / `WK-REQ-006`（`M3.5` 收口）、`docs/requirements/sources/coco_workernel_design_v2.2.2.md`
- **状态**：`official`（`M3.5` 验收生效）

## 1. 目标

升级 `WorKernelService.wave_dispatch` 及配套运行时协调器，使派发波次成为真正的端到端物理执行闭环，而非仅写入 SQLite 状态行：自动物化角色过滤无 `.git` 工作箱、注入三跳 `<=20` 行只读 `.coco-context/`、拉起 `WorkernelDaemon`（`broker.sock`）与可选 `AttemptLoopbackProxy`、实时维护 `hook-guard` 状态文件、在 XNU Coalition + Seatbelt 房间内执行 `workernel_managed` 受管 Worker，并提供 `wave.status` / `wave.wait` 与 `attempt.seal` 自动衔接。

## 2. 验收条目（AC）

1. **`WK-WAVE-001`（自动工作箱物化与只读上下文注入）**：
   - 当项目私有裸库已存在且可解析 `base_commit`（显式传入 `base_commit` 或自动解析裸库 `HEAD`）时，`wave.dispatch` 为每个任务自动在 `<coco_home>/workernel/boxes/<attempt_id>/workspace/` 调用 `project_workspace` 物化无 `.git` 工作箱（非 `test` 轨道物理隔离 `tests/holdout/**`），并建立 `0700` 的 `ipc/` 与 `tmp/` 目录。
   - 当传入 `vault_root` 时，自动调用 `VaultLedger.export_coco_context(workspace_dir)` 在工作箱内生成只读 `.coco-context/`（目录 `0555`、文件 `0444`），并记录其文件摘要清单以供封箱前完整性核对（封箱时若 `.coco-context/` 未被篡改则剥离不入 Git 树；若被篡改则报 `PATH_SCOPE_VIOLATION`）。
   - 向后兼容 M3 调用：若裸库尚无任何 commit 且未显式要求物化，仍允许仅创建波次与尝试记录并在返回体中标注 `materialized: false`。

2. **`WK-WAVE-002`（自动拉起 `WorkernelDaemon` 与可选 `AttemptLoopbackProxy`）**：
   - `wave.dispatch`（默认 `start_broker=True`，且工作箱已物化时）自动为每个活跃 Attempt 拉起独立受控 `WorkernelDaemon`（监听 `<box_dir>/ipc/broker.sock`，权限 `0600`），记录 broker PID/socket 路径至 SQLite `attempt_runtime` 表，并在 `attempt.seal` 或 Worker 收尾清理时确保 broker 进程彻底终止、socket 零残留。
   - 若传入 `proxy_config`（如 `allowed_hosts`、`allowed_models`、`allowed_path_prefixes`、`max_requests`），自动为该 Attempt 绑定受控 `AttemptLoopbackProxy`（`127.0.0.1:<ephemeral>`）并颁发单次 Attempt Bearer 令牌，封箱或结束时立即撤销令牌并关闭代理。

3. **`WK-WAVE-003`（`hook-guard` 状态文件自动维护与 Leader 豁免）**：
   - `wave.dispatch` 自动原子写入/更新 `<hook_state_file>`（默认 `<coco_home>/workernel/hook-state.json`），结构包含：
     - `"schema_version": 2`
     - `"default_session_role": "leader"`
     - `"leader_sessions": [...]`（包含传入的 `leader_session_id`）
     - `"sessions": { "<session_id>": { "role": "worker", "attempt_id": "...", "track": "...", "isolation_mode": "...", "box_dir": "...", "allowed_roots": ["<workspace_dir>"], "active_room": <bool>, "active_file_io": false } }`
   - 受管 Worker 启动时将对应会话 `active_room` 置为 `true`，结束或封箱时实时更新为 `false` 并在封箱完成后从活跃 worker 映射摘除，全过程原子替换无半写文件。

4. **`WK-WAVE-004`（受管无头 Worker 执行器与 `wave.status` / `wave.wait`）**：
   - 对于 `effective_modes[track] == "workernel_managed"` 且提供执行配置（任务内 `worker` 或顶层 `worker_runner`）的任务，通过 `ZeroOrphanRunner.run_in_room` + `render_worker_profile` 在 XNU Coalition + Seatbelt 房间内执行真实受管 Worker：
     - 支持参数化驱动：`driver: "command"`（显式 `argv` 列表，保持 `(deny network*)`，仅在显式配置 `proxy_config` 时放行单一 `localhost:<proxy_port>`）、`driver: "codex"`（自动注入 `--skip-git-repo-check`、`--ephemeral`、`--dangerously-bypass-approvals-and-sandbox`、`--cd <workspace>`，在 `<box>/tmp/codex-home` 以 `O_NOFOLLOW` + `0600` 隔离挂载仅含非软链 `auth.json`/`models_cache.json` 的最小凭据目录并在退出时销毁 `auth.json` 副本，杜绝读取 `~/.codex/{sessions,archived_sessions,history.jsonl,thread_history_1.sqlite*}`）、`driver: "agy"`（自动注入 `--no-server`、`--dangerously-skip-permissions`、`--log-file <box>/tmp/agy.log`、`--output-format json`，杜绝读取 `~/.gemini/antigravity-cli/{brain,conversations,conversation_summaries.db*,history.jsonl}`）；严格遵循 `MITNC-1.0` 禁止任何受限模型/供应商参数。
     - 运行期环境与围栏隔离：所有受管 Worker 强制注入 `TMPDIR/TEMP/TMP=<box>/tmp` 与宿主机 `PATH`；Seatbelt 仅对 `coco_home -> box` 祖先目录放行 `file-read-metadata`（支撑 `realpath`/`canonicalize`，`file-read-data` 仍 100% 拒止）并允许 `/dev/null`、`/dev/zero` 写数据；LLM Driver 模式放行本地 `localhost:*` 回环（供内置 app-server / 语言服务与代理使用），配置 `AttemptLoopbackProxy`（支持 `allow_connect: true` 白名单域名 443 HTTPS `CONNECT` 鉴权透传与本地上游代理级联，显式拒绝与 `allowed_models`/`allowed_path_prefixes` 并用）时不放行直连 `*:443` / `*:53` 且在 Seatbelt 末尾显式拒止宿主机上游代理回环端口防绕过，未配代理时仅放行 DNS `53` 与 HTTPS `443`。
     - 支持异步后台执行（CLI 单次调用退出后后台协调子进程仍可靠推进直至落盘 `worker_result.json` 与 SQLite 状态）或 `wait=True` 同步等待完成；可选 `auto_seal=True` 在 Worker 退出码为 `0` 时自动衔接 `attempt.seal`。
   - 新增标准操作 `wave.status` 与 `wave.wait`（CLI 与 MCP 1:1 对等）：返回波次级别与逐 Attempt 状态（`attempt_status`、`worker_status`、`worker_exit_code`、`box_dir`、`workspace_dir`、`broker_sock`、`broker_alive`、`proxy_url`、`hook_state_file`、`sealed_commit_oid`、`all_workers_done`）。
   - `attempt.seal` 在省略 `workspace_dir`、`base_commit` 或 `owned_paths` 时自动从 `attempt_runtime` 回填已记录的物化路径与基线提交，同时保留显式传参的 M3 完全兼容性。

## 设计决定

- CLI 单次进程（`workernel wave.dispatch`）执行完即退出，因此 broker 守护进程与异步受管 Worker 协调进程以独立脱离会话的子进程运行，并由 SQLite `attempt_runtime` 持久化记录 PID 与状态；`wave.wait` 与 `attempt.seal` 均跨进程读取 SQLite 状态并回收 broker/proxy 与孤儿房间，确保 CLI 与长驻 `workernel-mcp` 行为完全一致。
