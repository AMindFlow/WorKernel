# 三箱洁净室裁判与四元组脱敏反馈（`cleanroom-referee`）

定义 `M2` 阶段薄契约冻结（`contract.freeze`）、`Box-1 / Box-2A / Box-2B` 三箱物理分离验证、可信控制器独立断言、闭域四元组脱敏反馈阀、最小权限回环代理与跨家只读盲审协议。

## WK-CLEAN-001 薄契约冻结与核心 AC → `.oracle.json` 非空门禁

- **要求** `contract.freeze` 确定性校验：① 仅接受 `specs_authority = "repo"`，从编码项目仓库 `docs/specs/` 固化正文与 `spec_sha256`（其他值或通过符号链接逸出权威目录报 `SPEC_AUTHORITY_INVALID`），并核验目标 `AC-ID` 存在；② 三轨 `owned_paths` 两两不相交；③ 冻结公开输入 Schema 与 `tests/public/**` 基线（轨道 A 编码期新增 `tests/public/**` 绝不在同契约版本反哺轨道 B）；④ 进入 `Box-2A` 前静态校验每个目标 `AC-ID` 至少映射 1 个符合内核有限断言语法（Finite Assertion DSL：非空被测入口、期望状态/退出码及非空不变量算子，拒绝空对象 `{}` 与未在契约 Schema 声明的夹带字段）的 `.oracle.json` 条目，缺失报 `VERIFICATION_MISSING_AC_ORACLE` 或 `ORACLE_SCHEMA_VIOLATION` 阻断。
- **来源** [AMindFlow/WorKernel#3](https://github.com/AMindFlow/WorKernel/issues/3) · M2 · [v2.2.1 立项规格](../../requirements/sources/coco_workernel_design_v2.2.1.md) 第 3.4 部分。
- **验收** 非 repo 权威、逸出规格目录、缺失 AC 映射、空断言对象与未声明请求夹带字段均被静态门禁阻断。

## WK-CLEAN-002 三箱离线分离（`Box-1` / `Box-2A` / `Box-2B`）与 SUT 禁读 `oracle-root/`

- **要求** ① `Box-1` 离线构建并锁定不可变产物指纹 `artifact_sha256`（后续实测与 `Candidate` 严格绑定同一指纹）；② `Box-2A` 只读挂载 `Box-1` 产出的 `sut-root/`，**零不可信轨道 A 可执行脚本执行**，`oracle-root/` 仅限可信 `Trusted Oracle Controller` 独占读取，SUT 进程被 Seatbelt `(deny file-read* (subpath <oracle-root>))` 硬性禁读，由可信控制器亲自调用 SUT 并对独立观测输出执行有限断言判定 `OUT_OF_PROCESS_ORACLE_EVIDENCE`；③ `Box-2A` 销毁后在独立一次性 `Box-2B` 中运行轨道 A 可执行测试套件（`EXECUTABLE_TEST_SUITE_EVIDENCE` 仅作 B 类辅助证据，无法替代 `Box-2A` 硬门禁）。
- **来源** [AMindFlow/WorKernel#3](https://github.com/AMindFlow/WorKernel/issues/3) · M2。
- **验收** 针对公开测试硬编码作弊的候选在 `Box-2A` 100% 败露；SUT 试图运行期读取 `oracle-root/` 返回 Seatbelt `EPERM`；轨道 A 无条件 `exit 0` 的测试脚本仅落入 `Box-2B` 而无法绕过 `Box-2A`；`Box-1` / `Box-2A` / `Candidate` `artifact_sha256` 全链路一致。

## WK-CLEAN-003 闭合四元组脱敏反馈阀、最小回环代理与跨家盲审

- **要求** 发往业务轨重试（含由 Tier-2 盲审转化）的隐藏测试反馈仅允许闭域四元组 `{violated_ac_id, public_symbol, failure_code, template_id}`，零自由文本、零隐藏夹具或原始 `stdout/stderr` 透传；公开证据 `EV-pub-<sha256>.json` 在 `complete` 铸造后永久不可变且零 holdout 原文；回环鉴权代理仅监听 `127.0.0.1`、强制单 Attempt Bearer 鉴权、禁 `CONNECT`/任意 Host/`3xx` 重定向，降级挂载须显式打标 `DEGRADED_CREDENTIAL_EXPOSURE`；Tier-2 盲审严格遵循 `MITNC-1.0`（仅 `gpt <-> gemini` 异家只读审查）。
- **来源** [AMindFlow/WorKernel#3](https://github.com/AMindFlow/WorKernel/issues/3) · M2。
- **验收** 失败反馈与 `EV-pub-*.json` 字节扫描 0 holdout 原文泄露；无令牌或 `CONNECT`/越权 Host 请求被回环代理 100% 拒止。

## 设计决定

- **纯声明式 Finite Assertion DSL**：彻底剥离 `Box-2A` 中的不可信测试代码执行，将可信判定边界收束到内核确定性断言解释器。
- **Part 1 接口**：`workernel.cleanroom.contract.freeze_contract` 返回独立 JSON 快照，`frozen_specs` 固化相对路径与 Markdown 正文；`spec_sha256` 和 `contract_oid` 分别对规格快照、完整契约内容进行规范 JSON 哈希。公开测试清单保存相对路径与内容 SHA-256。
- **有限语法**：`oracles` 数组的条目使用单个 `ac_id`、SUT 相对文件入口 `entrypoint`、`input` 或 `request`，以及期望 `exit_code` 或 JSON 输出字段 `status`。断言仅允许 `json_eq`（非空顶层字段子集相等）、`stdout_eq`、`stderr_eq`；未知字段或算子拒绝。输入对象逐层拒绝 Schema 未声明字段。
- **执行边界**：输入通过标准输入 JSON 传递，不使用 shell；仅执行 SUT 中的入口。Box-2A 的可选 `manifest=None` 由控制器读取 `oracle_root/**/*.oracle.json`。三箱文件读取默认拒绝，只开放系统运行库、当前 Python 运行环境、本箱源文件与独立临时目录。Box-2B 通过 `SUT_ROOT` 告知套件产物路径；Box-2A/2B 禁止写入 SUT，执行前后均复核指纹。产物不接受软链、硬链和特殊文件，指纹采用长度分隔的类型、相对路径、权限与内容，包含空目录。
- **目录布局与隔离（M3.5.2）**：默认洁净室位于 `workspace_home/Cleanroom`，使用 [控制面路径规则](fence-and-leases.md) 解析。三箱、基线、候选快照及默认构建输出各使用独立 `0700` 临时运行目录，退出自动清理；状态查询不创建目录，清理仅针对洁净室下的运行目录，拒绝软链。Seatbelt 先拒绝读写工作区及其子根，再放行当前源码、SUT、套件、运行环境及本次写域；只允许逐级祖先元数据。策略末尾再次禁止控制面、Cloud、Vault、oracle 根及符号链接创建；安装于控制面 venv 的 Python 获得仅限该 venv 的读取例外。Live 验收要求三箱在真实 Seatbelt 下对兄弟项目、运行目录、双 Vault 与控制面文件读写均返回 `EPERM` / `EACCES`。
- **平台失败策略**：三箱仅在 macOS Seatbelt 下执行；外层沙箱拒绝嵌套 `sandbox-exec` 时抛出 `SANDBOX_UNAVAILABLE`，不以直接进程执行替代隔离。`restricted_evidence` 仅供可信控制面使用，业务轨反馈阀属于后续工作包。
- **待闭环生命周期门禁**：Part 1 独立入口目前只执行进程组清理，并限制超时后的管道回收等待；尚未接入 M1 的 Coalition 零孤儿 Runner，不能证明脱离进程组的后代已销毁。本规格 WK-CLEAN-002 的完整验收仍需该集成和无外层沙箱的动态验证。
