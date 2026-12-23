# 硬件签名审批、双模 `00~99` Vault 账本与围栏对账（`vault-ledger-and-approvals`）

定义 `M2` 阶段 Secure Enclave / `LocalAuthentication` 不可导出 P-256 审批签名、RFC 8785 JCS `_workernel/` `RENAME_EXCL` 账本发布、`lease_epoch` 围栏自锁、`UNKNOWN` 只读对账、按需惰性 `LOCAL_ONLY` 分流与 `CURRENT.md` 单向投影。

## WK-VAULT-001 审批回执分离与 `LocalAuthentication` / ECDSA P-256 验签

- **要求** `complete` 阶段铸造不可变公开证据 `_workernel/evidence/EV-pub-<sha256>.json`；`verified` 阶段单独新建不可变审批回执 `_workernel/approvals/AP-<sha256>.json`，经 RFC 8785 JCS 规范化绑定 `(action, project_slug, candidate_oid, public_evidence_sha256, signer_tier)` 并附带 ECDSA P-256 签名（绝不原地改写 `EV-pub-*.json`）。生产 `MacOSHardwareHumanSigner` 强制 `touchIDAuthenticationAllowableReuseDuration = 0`，无人工物理确认（`interactionNotAllowed = true`）100% 拒止，未签名 CLI 诚实标注 `signer_tier`；离线验签对任意 1 字节篡改或跨候选重放 100% 拒止。
- **来源** [AMindFlow/WorKernel#5](https://github.com/AMindFlow/WorKernel/issues/5) · M2 · [platform-admission-matrix.md](../official/platform-admission-matrix.md)。
- **验收** 无交互签名尝试 100% 失败；篡改 `AP-*.json`、`EV-pub-*.json` 或 `candidate_oid` 验签 100% 失败。

## WK-VAULT-002 RFC 8785 JCS、`_workernel/` `RENAME_EXCL` 原子发布与 `CURRENT.md` 投影

- **要求** 实现严格 RFC 8785 JCS 规范化序列化；`_workernel/` 下全部不可变机器对象（`project.json`、`checkpoints/CP-*.json`、`evidence/EV-pub-*.json`、`approvals/AP-*.json`）与受控新建提案（`proposals/*.md`、`inbox/*.md`）统一通过“同目录 `.tmp-<uuid>` + `fsync(file)` + `renameatx_np(RENAME_EXCL)`（或 `link()+unlink()`）+ `fsync(parent_dir)`”发布，遇 `EEXIST` 对机器对象验算 JCS 哈希一致则幂等成功、不一致立即报 `VAULT_IMMUTABLE_CONFLICT` 硬阻断；对两者均不支持的挂载 Fail-Closed 拒挂（`WK-M0-003`）。打卡成功后单向渲染 `handoffs/CURRENT.md`（旧版移入 `handoffs/archive/`）并通过 `manakit vault check --strict`；机器恢复仅认 Git 租约清单与 `CP-*.json` 哈希（篡改报 `CORRUPT_HASH_MISMATCH`，缺 `EV-pub-*` 阻断 `candidate.verify`），不受 `CURRENT.md` 冲突干扰。
- **来源** [AMindFlow/WorKernel#5](https://github.com/AMindFlow/WorKernel/issues/5) · M2。
- **验收** `hypothesis` 属性测试验证 JCS 规范化确定性；并发写入冲突 0 静默覆盖；篡改本地文件检出 `CORRUPT_HASH_MISMATCH`；`CURRENT.md` 冲突不影响机器恢复。

## WK-VAULT-003 `lease_epoch` 围栏自锁、`UNKNOWN` 逻辑键阻断与按需惰性 `LOCAL_ONLY` 分流

- **要求** ① 远端租约引用 `refs/coco/lease/<project_slug>` 使用 `git push --atomic --force-with-lease`；若发现 `lease_epoch` 或 `owner_machine_id` 已变更，旧端立即置为 `FENCED_LOST_OWNERSHIP` 并清剿房间，严禁自动 `fetch` 后覆写。② 外部写操作先原子登记 `refs/coco/intents/<op_id>`（含 `logical_action_key`、`full_payload_sha256`、`lease_epoch`）；跨机接管见到旧 epoch 未结清意图时按 `logical_action_key` 锁死 `UNKNOWN`（换新 `op_id` 同样拒止），仅在只读对账命中唯一匹配并**先持久化 `refs/coco/completed-intents/<op_id>` 后删除 `intents/<op_id>`**，或经签名人工补偿后解除（精确区分 `ZERO_MATCH_UNKNOWN`、`MULTI_MATCH_CONFLICT`、`PAYLOAD_MISMATCH_CONFLICT`）。③ `privacy_tier == "LOCAL_ONLY"` 时才按需惰性创建 `local_private_vault_path`（默认 `workspace_home/Vault`，通过统一只读路径解析，校验非云盘挂载及同步标记，并与显式及配置的 Cloud 路径均不得重叠；`cloud-ok` 未提供 Cloud 根时使用解析的 `vault_path`）并 100% 阻断向云端 `vault_path` 写入；`privacy_tier` 冲突报 `PRIVACY_TIER_CONFLICT`；`LOCAL_ONLY -> cloud-ok` 降级须经签名人工批准。
- **来源** [AMindFlow/WorKernel#5](https://github.com/AMindFlow/WorKernel/issues/5) · M2。
- **验收** 双机夺权混沌测试验证旧机自锁、同 `logical_action_key` 换 `op_id` 重试 100% 拒止；`LOCAL_ONLY` 项目云端写入 0 字节且常规 `cloud-ok` 项目不创建 `local_private_vault_path`。

## Vault v2 知识与上下文投影

- 仅支持编码项目，权威规格位于仓库 `docs/specs/`。Cloud 和本地私有 Vault 采用对称布局：根 `AGENTS.md`、`Dashboard.md`，全局 `10 - 🧠 Global/README.md` 及其知识文档，当前项目 `README.md`、`pitfalls/<domain>.md`、`adr/`、`handoffs/CURRENT.md`、`inbox/` 与机器账本 `_workernel/`。
- `export_coco_context` 从根 AGENTS、全局 README、项目 README、pitfalls README 及 CURRENT 投影只读上下文。按最大跳数跟随 Wikilink，仅允许进入当前项目的 pitfalls、adr 与活跃 Vault 全局知识目录，排除归档、收件箱、机器账本、附件、其他项目、软链和硬链接及敏感路径。

## 设计决定

- **严格遵循 `WK-M0-003` 挂载门禁**：`atomic_publish.py` 仅放行内核支持 `renameatx_np(RENAME_EXCL)` 或 `link()+unlink()` 的挂载点，不接受非原子的 `O_CREAT|O_EXCL` 回退。
