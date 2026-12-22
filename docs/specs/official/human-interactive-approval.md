# 维度规格：人类真机交互式审批签发 CLI（M3.5）

- **来源**：`WK-REQ-005`（`M3.5` 收口）、`docs/requirements/sources/coco_workernel_design_v2.2.2.md` §5.2
- **状态**：`official`（`M3.5` 验收生效）

## 1. 目标

在保持非交互无人值守 `MacOSHardwareHumanSigner` 100% Fail-Closed 的前提下，补齐仅供人类在交互终端（TTY）执行物理认证与签发 `AP-*.json` 的本地 CLI 命令 `workernel approval.sign`，同时彻底禁止 Agent 通过 MCP 或非交互子进程盗签。

## 2. 验收条目（AC）

1. **`WK-APPR-001`（MCP 物理不可达与非交互 Fail-Closed）**：
   - `approval.sign` 绝不加入 `CANONICAL_OPERATIONS` 或 `TOOL_DEFINITIONS`；通过 `workernel-mcp` `tools/list` 不可见，强行通过 `tools/call` 调用 `approval.sign` 必须返回 `UNKNOWN_OPERATION`。
   - `MacOSHardwareHumanSigner` 保持 `interactionNotAllowed = true` 与 `touchIDAuthenticationAllowableReuseDuration = 0`，无人值守调用恒抛出 `HARDWARE_INTERACTION_REQUIRED`。
   - `workernel approval.sign` 在生产默认模式下必须校验 `stdin` 与 `stdout` 均为交互式 TTY（`isatty()`）；非 TTY 环境下直接失败返回 `INTERACTIVE_TTY_REQUIRED`（绝不弹出 GUI 对话框、绝不签发）。

2. **`WK-APPR-002`（Swift `LAContext` 真机物理核验与诚实 `signer_tier` 分级）**：
   - `workernel/probes/enclave_bridge.swift` 保留原有 `probe-enclave` 子命令不变，新增 `verify-human-presence <reason>` 子命令：在交互式调用时创建 `LAContext`（`touchIDAuthenticationAllowableReuseDuration = 0`，`interactionNotAllowed = false`），执行 `evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)` 触发真机 Touch ID / 系统密码物理核验，仅当核验成功时返回退出码 `0` 与 JSON `{"authenticated": true}`。
   - 认证通过后：
     - 若具备 Secure Enclave 硬件签名能力与 entitlement，使用硬件键签发并标注 `signer_tier = "macos_secure_enclave"`；
     - 若为未签名本地 CLI（无 Secure Enclave entitlement），在 `<coco_home>/credentials/`（目录 `0700`）创建或加载 `0600` 权限的本机 P-256 审批私钥 `human_approver.key.pem` 及对应公钥 `human_approver_pubkey.pem`（`0644`），签发并在 `AP-*.json` 诚实标注 `signer_tier = "macos_la_local_key"`。
   - 自动化测试通过显式非生产标志 `--allow-non-tty-test-signer`（绝不触发 `LAContext` 弹窗！）测试完整签发、公钥导出与双仓验签闭环，其 `AP-*.json` 诚实标注 `signer_tier = "software_test_key"`。

3. **`WK-APPR-003`（双仓验签与账本发布闭环）**：
   - `workernel approval.sign` 校验对应的 `EV-pub-<public_evidence_sha256>.json` 存在且与 `project_slug`、`candidate_oid` 绑定一致后，经 `VaultLedger.publish_approval` 通过 `RENAME_EXCL` 原子发布 `AP-*.json`。
   - 支持 `--export-pubkey <path>` 导出标准 SPKI P-256 PEM 公钥；签发结果同时通过 `workernel approval.verify` 与 `manakit vault check --root <vault> --verify-approvals --pubkey <pubkey> --strict` 校验。

## 设计决定

- 禁止将 `approval.sign` 暴露到 `WorKernelService.dispatch` 的 MCP 路由面，仅在 CLI 入口层单独注册 `approval.sign` 子命令，从架构层杜绝任何 MCP 客户端调用。
- 严格区分 `macos_secure_enclave`、`macos_la_local_key` 与 `software_test_key` 三种 `signer_tier`，避免未签名本地 CLI 冒充硬件 Enclave 签名。
