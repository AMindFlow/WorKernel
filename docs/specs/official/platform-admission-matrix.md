# M0 macOS 平台实证准入矩阵（`platform-admission-matrix`）

固化 M0 阶段在真实 macOS 27.2 宿主机上对四项底层原语的实测结论、错误码边界、降级路由与 `M1–M3` 准入契约。

## WK-M0-001 Seatbelt 嵌套、防软链与 Darwin `openat` 实测契约

- **要求** 实测宿主 `macOS 27.2 (Build 26B118)` / `Python 3.15.2`：
  1. 无外层限制时 `sandbox-exec` 嵌套放行策略返回 `exit 0`（`nested_allowed: true`），但外层受限沙箱（如宿主自带工具沙箱）仍阻断子进程调用 `sandbox_apply` 与 `launchctl`；因此 `workernel-box-run` 必须作为薄 Unix Socket RPC 垫片经 `boxes/<attempt_id>/ipc/broker.sock` 委托外层常驻 `workerneld` 拉起 `launchctl bootstrap gui/<uid>` + Seatbelt 进程房。
  2. Seatbelt `(deny file-write-create (vnode-type SYMLINK))` 与 `(deny file-read* (subpath ...))` 100% 阻断箱内建软链、跨箱直读与借已有软链读越界文件（均返回 `EPERM = 1`）。
  3. **Darwin 27.2 内核实测差异**：`openat(dir_fd, rel, O_RDONLY | O_NOFOLLOW | O_NOFOLLOW_ANY)` 组合标志返回 `EINVAL (22)`；单独传入 `O_NOFOLLOW_ANY (0x20000000)` 正常读取普通文件且对叶子软链与中间父目录软链均返回 `ELOOP (62)`。M1 所有内核安全打开均采用锚定 `dir_fd` + 单独 `O_NOFOLLOW_ANY`（非 Darwin 平台回退 `O_NOFOLLOW` + 逐级校验）。
  4. XNU Resource Coalition（`launchctl bootstrap gui/<uid>` + `proc_pidinfo(20)` + `coalition_info_resource_usage` + `proc_signal_with_audittoken`）成功发现并击杀双 `fork` 父退孙活进程至 `live_tasks == 0`（`zero_orphans: true`）；`ipc/broker.sock` 支持 `os.replace` 无中断热重绑，`getsockopt(SOL_LOCAL=0, LOCAL_PEERPID=0x002)` 精确返回客户端 PID。
- **来源** [AMindFlow/WorKernel#1](https://github.com/AMindFlow/WorKernel/issues/1) · [AMindFlow/WorKernel#4](https://github.com/AMindFlow/WorKernel/issues/4) · M0 实测 `workernel doctor --full-probes --json`。
- **验收** `workernel doctor --full-probes --json` 输出 `nesting.status == "pass"`、`symlink_and_openat.status == "pass"`、`coalition_and_rebind.status == "pass"`、`zero_orphans == true` 与 `atomic_rebind == true`。

## WK-M0-002 Secure Enclave / `LocalAuthentication` 非导出硬件签名实测契约

- **要求** 实测结果冻结以下双态边界：
  1. 未经 Apple Developer provisioning profile 与 `keychain-access-groups` entitlement 签名的裸 CLI 二进制调用 `kSecAttrTokenIDSecureEnclave` 或 `kSecUseDataProtectionKeychain: true` 时，macOS 返回 `OSStatus = -34018 (errSecMissingEntitlement)`。
  2. `LAContext.evaluatePolicy(.deviceOwnerAuthentication, ...)` 配置 `touchIDAuthenticationAllowableReuseDuration = 0` 且 `interactionNotAllowed = true` 时，无需 entitlement 即可运行，且在无人工物理交互时 100% 确定性拒止（返回 `LAError.notInteractive = -1004`，`unattended_denied: true`，零弹窗阻塞、零认证缓存复用）。
  3. 离线 ECDSA P-256（SHA-256）对 RFC 8785 JCS 规范化审批载荷验签通过且 1 字节篡改 100% 拒止。
  4. 生产签发策略：带 entitlement 签名的发布构建使用 Secure Enclave 不可导出 P-256 私钥（`kSecAttrTokenIDSecureEnclave | kSecAccessControlUserPresence`）；未签名本地 CLI 开发态必须在 `AP-*.json` 与证据中诚实标注 `signer_tier` 且严禁伪称硬件 Enclave 签发，自动化测试仅可在隔离 `/tmp` 沙盒使用显式测试公钥信任锚验证签名与防篡改链路。
- **来源** [AMindFlow/WorKernel#5](https://github.com/AMindFlow/WorKernel/issues/5) · M0 实测 `enclave_bridge.swift`。
- **验收** `secure_enclave.local_authentication_unattended.unattended_denied == true`（`-1004`）、`crypto_pipeline.verified == true` 且 `crypto_pipeline.tamper_rejected == true`。

## WK-M0-003 挂载文件系统 `renameatx_np(RENAME_EXCL)` 与降级门禁契约

- **要求** 实测结果冻结：
  1. 本地 APFS（含 `/tmp`、`/Users/masterbee/Services/Google Drive/Mirrors` 镜像模式与 `~/Library/CloudStorage` 只读 `statfs` 探测均为 `fstype: apfs`）完整支持 `renamex_np` 与 `renameatx_np(..., RENAME_EXCL=0x4)`：新建返回 `0`，目标已存在返回 `EEXIST (17)` 且保留原文件；32 路并发抢写仅 1 路成功、31 路 `EEXIST`，零静默覆盖。
  2. 非 APFS 挂载（实测 `hdiutil` 临时 `msdos` FAT16 卷）：`renameatx_np(RENAME_EXCL)` 返回 `ENOTSUP (45)`，`link()` 返回 `ENOTSUP (45)`；观察性测得 `fcntl(F_SETLK)` 跨进程冲突返回 `EAGAIN (35)` 且 `open(O_CREAT|O_EXCL)` 冲突返回 `EEXIST (17)`。
  3. 启动准入门禁（严格遵循 `v2.2.1` §3.5 原子不覆写发布契约）：仅允许支持内核级原子发布原语 `renameatx_np(RENAME_EXCL)`（APFS）或 `link()+unlink()` 的挂载点作为 `VaultFS` 机器账本存储；对两者均返回 `ENOTSUP`/`EINVAL` 的挂载（如上述 `msdos` FAT16），**直接 Fail-Closed 拒绝挂载为 `VaultFS`**（`F_SETLK + O_CREAT|O_EXCL` 会在写入完成前暴露最终文件名，不具备崩溃原子发布保证，仅保留为观察性数据而不予放行）。
- **来源** [AMindFlow/WorKernel#5](https://github.com/AMindFlow/WorKernel/issues/5) · M0 实测 `rename_excl.py`。
- **验收** `rename_excl.apfs.status == "pass"`（32 并发 1 胜 31 `EEXIST`），`non_apfs` 记录实测 `errno: 45` 与 `fcntl_exclusive_create.preserved == true`，且未向用户真实云盘 `hive` 写入任何字节。

## WK-M0-004 双宿主（`AGY 1.6.1` + `Codex CLI 0.174.0`）Hook 边界与保守准入

- **要求** 明确区分**内嵌二进制 Schema 实测（`measured_schema`）**与**运行期动态验证（`runtime_hook_execution_verified = false`）**（跨仓对齐 `ManaKit/docs/specs/official/harness-hook-matrix.md`）：
  1. `AGY 1.6.1`：内嵌文档支持 `.agents/hooks.json`（`SessionStart`、`PreToolUse` 含 `overwrite`、`PostToolUse` 含 `overwriteResult`、`PreInvocation`、`PostInvocation`、`Stop`），**无 `SubagentStop` 事件**，且工作区 `PreToolUse` 钩子崩溃/超时时 **Fail-Open**。
  2. `Codex CLI 0.174.0`：`hooks` 特性 `stable=true`，内嵌 Schema 支持 `PreToolUse`（含 `updatedInput`）、`SubagentStart`、`SubagentStop` 与 `codex sandbox --allow-unix-socket`；但 `subagent-stop.command.output` 为 `additionalProperties: false`，仅允许 `continue`/`decision:"block"`/`reason`/`stopReason`/`suppressOutput`/`systemMessage`，**不支持替换子代理返回给父会话的 `last_assistant_message` 文本**。
  3. 保守准入与强制路由决策（严格遵循 `v2.2.1` §3.2.5 正向举证原则）：
     - **Track-A（`Tests & Oracles`，接触 `tests/holdout/**`）**：在 `AGY 1.6.1` 与 `Codex CLI 0.174.0` 上均**无条件强制自动升档至 `workernel_managed`**（`track_a_auto_upgrade: true`），仅向 Leader 返回无自然语言文本的结构化回执 `{"attempt_id", "status", "ac_oracle_count"}`，并物理禁读宿主底层 transcript 目录。
     - **Track-B（业务）与 Track-C（CI&CD）**：对工作区 Fail-Open 的 `AGY 1.6.1` **禁止宣称或启用 `native_tamed` 编码期读隔离**，必须路由至 `workernel_managed`；对 `Codex CLI 0.174.0`，在 `M3` 动态实测闭环 `workspace_hooks_fail_open == false`、`all_tool_entries_verified == true`、`host_toctou_verified == true`、`transcript_isolation_verified == true` 且启用外层 OS 围栏 `workernel-host-fence` 之前，**默认保守裁定 `native_tamed_admitted = false` 并路由至 `workernel_managed`**。
- **来源** [AMindFlow/WorKernel#2](https://github.com/AMindFlow/WorKernel/issues/2) · [AMindFlow/WorKernel#6](https://github.com/AMindFlow/WorKernel/issues/6) · M0 实测 `host_hooks.py`。
- **验收** `compute_admission_matrix` 对当前 `agy` 与 `codex` 均输出 `native_tamed_admitted == false`、`track_a == track_b == track_c == "workernel_managed"` 与 `track_a_auto_upgrade == true`；TOCTOU 32 轮并发压测 `unsafe_reads == 0`。

## WK-M0-005 GitHub 引用保护 Ruleset 实测与阶段演进边界

- **要求** 实测目标仓库 `AMindFlow/WorKernel`（Ruleset `#30132099`）与姊妹仓库 `AMindFlow/ManaKit`（Ruleset `#30132123`）的 `main` 分支保护契约：已启用 `pull_request`、`deletion`、`non_fast_forward` 及 `merge_queue`（`merge_method: MERGE`、`min_entries_to_merge: 1`、`grouping_strategy: ALLGREEN`），通过 GraphQL `enqueuePullRequest` 入队合入；`refs/coco/*` 原子租约推送（`git push --atomic --force-with-lease`）的完整故障注入与对账红测归入 `M2`（`WK-REQ-005`），XNU Coalition 的 `SPAWNING` 崩溃/遥测故障 `QUARANTINED_DIRTY`/休眠时钟回拨红测归入 `M1`（`WK-REQ-004`），双宿主运行期动态 Hook 实测归入 `M3`（`WK-REQ-002`、`WK-REQ-006`）；在对应动态门禁闭环前，内核一律按 Fail-Closed 保守策略运行（`native_tamed_admitted = false`）。
- **来源** [AMindFlow/WorKernel#5](https://github.com/AMindFlow/WorKernel/issues/5) · [AMindFlow/WorKernel#6](https://github.com/AMindFlow/WorKernel/issues/6) · M0 实测 `gh api repos/AMindFlow/WorKernel/rules/branches/main`。
- **验收** Ruleset `#30132099` 保护 `main` 禁直推/禁强推，M0 PR 经 CI 与 Merge Queue 合入；所有跨阶段未执行动态项均以保守 Fail-Closed 策略显式登记在 `current-state.md` 与 `handoff.md`。

## 设计决定

- **绝不因未签名 CLI 报错跳过硬件门禁设计**：将 `-34018` 如实固化在准入矩阵中，并通过 `LAContext(interactionNotAllowed=true)` 证明无人工物理确认时 100% 拒止，同时保留完整 Secure Enclave 生产桥与隔离测试公钥契约。
- **采用 `O_NOFOLLOW_ANY` 单标志**：基于 macOS 27.2 实测（组合 `O_NOFOLLOW | O_NOFOLLOW_ANY` 返回 `EINVAL`），M1 全部安全文件打开统一采用 `O_NOFOLLOW_ANY`。
