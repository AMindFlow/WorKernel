# 五主体围栏、`1c` 物理工位与 `SEALING` 收获契约（`fence-and-leases`）

定义 `M1` 阶段 `~/.agents/.coco/` 常驻控制面围栏、私有权威裸仓洁净 Git 执行、无 `.git` 过滤投影箱、`LOCAL_PEERPID` 鉴权与双遍静止 `SEALING` 收获协议。

## WK-FENCE-001 `~/.agents/.coco/`（`0700`）控制面防软链初始化与按需惰性隐私库

- **要求** 控制面根路径支持 `COCO_HOME` 覆盖（默认 `~/.agents/.coco`），初始化强制校验目录及其父路径末段非符号链接且权限锁定 `0700`（含 `credentials/`、`workernel/`、`repos/`、`holdout-store/`、`restricted-evidence/`、`sealed/`、`boxes/`、`cleanroom/`）；`config.json` 中 `local_private_vault_path` 可用户自定义、默认 `~/Documents/CoCo/Vault`（严禁使用 `~/Vault-Local-Private`），且在常规初始化与 `cloud-ok` 模式下**绝不预先创建该目录**；`reviewer_routing` 严格遵守 `MITNC-1.0`，仅路由 `gpt <-> gemini-4-neon-high` 与 `gemini <-> gpt-6-astra`，拒绝 `claude` 家族配置。
- **来源** [AMindFlow/WorKernel#1](https://github.com/AMindFlow/WorKernel/issues/1) · M1 · [v2.2.1 立项规格](../../requirements/sources/coco_workernel_design_v2.2.1.md) 第 2.4、2.5 部分。
- **验收** 单元测试验证软链 `COCO_HOME` 被拒绝、目录权限 `0700`、`local_private_vault_path` 未被预建、`claude` 路由项被拒。

## WK-FENCE-002 守护进程私有裸仓与零委托洁净 Git 执行器

- **要求** `workerneld` 绝不直接在用户工作区 `<repo>/.git` 执行特权 Git 操作，而是在 `~/.agents/.coco/workernel/repos/<project_id>.git` 维护守护进程私有裸仓；全部 `git` 子进程必须强制注入洁净参数与环境：`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=/dev/null`、`GIT_ATTR_NOSYSTEM=1`、`GIT_TERMINAL_PROMPT=0`、`-c core.hooksPath=/dev/null`、`-c core.fsmonitor=false`、`-c protocol.allow=never`（受控远端按需白名单），禁止触发工作仓内任何 `.git/hooks/*`、`.git/config` 自定义命令或 `.gitattributes` `filter/smudge/clean/textconv` 驱动。
- **来源** [AMindFlow/WorKernel#1](https://github.com/AMindFlow/WorKernel/issues/1) · M1。
- **验收** 红队测试在工作仓植入恶意 `.git/hooks/pre-push`、`.git/config (core.sshCommand / core.fsmonitor)` 与 `.gitattributes filter`，经私有裸仓检出与收割提交后触发次数为 `0`。

## WK-FENCE-003 `1c` 角色过滤投影箱与 Seatbelt 最小白名单策略

- **要求** 从私有裸仓向 `boxes/<attempt_id>/workspace/` 导出普通文件（`st_nlink == 1`），彻底剥离 `.git` 目录；非测试轨物理剥离 `tests/holdout/**`（仅驻留 `holdout-store/`）。提供 `workernel-host-fence`（常驻控制面围栏）与 Worker Seatbelt 策略生成器，硬性封禁读写 `~/.agents/.coco/**`（仅放行本 `Attempt` 的 `boxes/<attempt_id>/{workspace,ipc,tmp}`）、禁写 `<repo>/.git/**`、禁跨工位访问、禁创建符号链接 `(deny file-write-create (vnode-type SYMLINK))` 并采用最小 IPC 白名单。
- **来源** [AMindFlow/WorKernel#1](https://github.com/AMindFlow/WorKernel/issues/1) · M1 · [platform-admission-matrix.md](../official/platform-admission-matrix.md)。
- **验收** 红队测试在 Seatbelt 内尝试跨工位读写、建软链逃逸、读控制面私有文件与直写 `<repo>/.git`，100% 返回 `EPERM`/`EACCES`。

## WK-FENCE-004 `LOCAL_PEERPID` + 256-bit 令牌双重 Socket 鉴权

- **要求** `workerneld.sock`（主控 `leader_token` / 钩子 `hook.key`）与每 `Attempt` 专属 `boxes/<attempt_id>/ipc/broker.sock`（`attempt_ipc_secret`）在接受连接时，必须通过 Darwin `getsockopt(SOL_LOCAL=0, LOCAL_PEERPID=0x002)` 获取对端内核 PID，核验有效 UID 一致与进程/Coalition 归属，并采用恒定时间比较核验 256-bit 随机令牌；身份不匹配、令牌伪造或跨 `Attempt` 复用令牌 100% 拒绝。
- **来源** [AMindFlow/WorKernel#1](https://github.com/AMindFlow/WorKernel/issues/1) · M1。
- **验收** 负向测试使用伪造令牌、错误 `attempt_id` 令牌与非登记 PID 进程连接 `broker.sock` / `workerneld.sock`，100% 被拒。

## WK-FENCE-005 守护进程私有区 `SEALING` 双遍静止收获与写域校验

- **要求** 收获流程严格执行：① SQLite `BEGIN IMMEDIATE` 原子置 `ACTIVE -> SEALING`；② 排空并清剿该 `Attempt` 名下全部 `attempt_executions` 进程房至存活数 `0`；③ 以锚定 `dir_fd` + Darwin `O_NOFOLLOW_ANY`（严禁组合 `O_NOFOLLOW`）扫描 `workspace/` 记录源树清单 `M1(relpath, git_mode, ino, size, mtime_ns, ctime_ns, sha256)`，拒绝任何符号链接、硬链接（`st_nlink > 1`）或特殊文件；④ 仅将普通文件复制到守护进程私有 `sealed/<attempt_id>/` 并计算 `C_sealed(relpath, git_mode, size, sha256)`；⑤ 立即复扫源树 `M2`，强制 `M1 == M2` 且 `content(M1) == C_sealed`，任一不等立即中止并报 `CONCURRENT_MUTATION_DURING_SEAL`；⑥ 仅基于 `sealed/<attempt_id>/` 校验相对基线的全部变更严格落于 `owned_paths` 并生成私有裸仓提交。
- **来源** [AMindFlow/WorKernel#1](https://github.com/AMindFlow/WorKernel/issues/1) · M1。
- **验收** 并发突变、植入软链、越出 `owned_paths` 与持有打开可写 FD 持续写入四类红队用例 100% 检出拒收或清场一致。

## 设计决定

- **收割完全读取 `sealed/<attempt_id>/`**：不依赖 `chmod a-w`（同 UID 可自行恢复），改为先清剿房间再用 `O_NOFOLLOW_ANY` 复制至对所有 Worker 不可见的守护进程私有目录并双遍校验。
