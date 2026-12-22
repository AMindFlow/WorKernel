# `workernel` CLI / `workernel-mcp` 双接口对等契约与端到端联调（`cli-mcp-and-doctor`）

定义 `M3` 阶段 `workernel` CLI 与 `workernel-mcp` stdio JSON-RPC 服务的 1:1 能力对等契约、完整 `workernel doctor --json` 自检输出及双宿主（`Codex` + `AGY`）三轨并行 -> 裁判返工 -> 签名审批 -> 断电崩溃零隐式上下文接续结单的实战验收门禁。

## WK-CLI-001 `workernel` CLI 与 `workernel-mcp` 1:1 对等接口

- **要求**：
  1. 提供 `workernel` CLI（`python3 -m workernel.interfaces.cli` 与 `pyproject.toml` 入口 `workernel`）及 `workernel-mcp` stdio JSON-RPC 2.0 MCP Server（`python3 -m workernel.interfaces.mcp_server` 与入口 `workernel-mcp`），零第三方运行期依赖。
  2. 两端 1:1 暴露同一套确定性内核命令集（返回结构化 JSON，且错误均携带确定性 `error_code` 与 `message`）：
     - `doctor`（平台探针、隔离模式准入、控制面目录健康检查）
     - `project.init`（初始化控制面 `$COCO_HOME`、私有裸仓与隐私层检查）
     - `contract.freeze`（冻结薄契约、AC 索引与公开测试清单）
     - `wave.status` / `wave.wait`（查询或等待工位状态）
     - `vault.propose`（发布受控知识提案）
     - `vault.read`（跨沙箱只读检索活跃 Cloud / `LOCAL_ONLY` 项目知识库与 `<=20` 行 Frontmatter 渐进披露索引）
     - `wave.dispatch`（按宿主实测准入创建三轨 `test`/`business`/`cicd` Wave 与 Attempt，Track-A 自动升档 `workernel_managed`）
     - `attempt.seal`（双读静止 `SEALING` 收获至私有裸仓提交）
     - `candidate.verify`（串行执行 `Box-1 -> Box-2A -> Box-2B`，失败仅返回闭域四元组反馈；通过铸造不可变 `EV-pub-*.json`）
     - `approval.verify`（校验不可变 `AP-*.json` 签名与候选/证据绑定）
     - `checkpoint.sync`（原子推送远端 `refs/coco/lease/<slug>` + `RENAME_EXCL` 发布 `CP-*.json` + 单向渲染 `handoffs/CURRENT.md` + 导出只读 `.coco-context/`）
     - `recovery.resume`（断电/进程崩溃后先零残留清剿残留房间，再严格凭远端 Git 租约与 Vault `CP-*.json` 恢复完整可执行进度，零隐式会话内存依赖）
  3. `workernel-mcp` 支持标准 MCP `initialize`、`tools/list`、`tools/call` 协议，并严格执行 `MITNC-1.0` 零 Claude 红线。
- **来源**：[AMindFlow/WorKernel#2](https://github.com/AMindFlow/WorKernel/issues/2) · [AMindFlow/WorKernel#6](https://github.com/AMindFlow/WorKernel/issues/6) · M3。
- **验收**：同一隔离项目上通过 `workernel` CLI 与 `workernel-mcp` `tools/call` 调用全部 13 个工具返回等价结构化 JSON；`tools/list` 枚举工具集合与 CLI 规范子命令集合 1:1 一致（`approval.sign`、`cleanroom`、`setup` 严格限定为本地 CLI 专属，绝不进入 MCP）。

## WK-CLI-002 双宿主（`Codex` + `AGY`）端到端崩溃接续实战门禁

- **要求**：
  1. 在 `/tmp` 隔离样例项目（独立 `COCO_HOME`、本地临时 Git 裸远端、由 `manakit vault init` 生成的临时 `00~99` Obsidian Vault，严禁触碰真实 `hive` 或预建 `~/Documents/CoCo/Vault`）完整联调 `ManaKit` 与 `WorKernel`：
     - `manakit init` -> `manakit vault init` -> `manakit attach` -> `manakit adapter install --host all` -> `manakit adapter doctor --json` -> `workernel doctor --json`
     - `Codex` 与 `AGY` 宿主 `manakit hook-guard` 拦截越权路径、控制面、`.git`、transcript 及 `Track-A` 强制升档
     - 三轨并行 Wave（`test || business || cicd`）-> Attempt-01 针对公开测试硬编码作弊在 `Box-2A` 败露且仅收到闭域四元组反馈（0 holdout 泄露）-> Attempt-02 返工通过 `Box-1/2A/2B` 与跨家盲审铸造 `EV-pub-*.json` -> ECDSA P-256 签名 `AP-*.json`（双仓交叉验签通过）-> `checkpoint.sync` 落盘 `refs/coco/lease/*` + `CP-*.json` + 通过 `manakit vault check --strict` 的 `CURRENT.md`
     - 模拟 `SIGKILL` 强制崩溃并销毁全部进程内存状态（验证 0 孤儿残留）-> 冷启动新实例执行 `recovery.resume`，仅凭远端 Git 租约与临时 Vault `CP-*.json` / `CURRENT.md` 零隐式上下文接续结单。
- **来源**：[AMindFlow/WorKernel#6](https://github.com/AMindFlow/WorKernel/issues/6) · M3。
- **验收**：`tests/test_m3_cli_mcp_parity.py` 与 `tests/test_m3_e2e_dual_host_battle.py` 100% 通过，且在隔离 `/tmp` 项目完成真实命令级端到端实测留痕。

## 设计决定

- **单一服务层驱动 CLI 与 MCP**：CLI 与 MCP 共享同一个纯确定性调度分发器 `WorKernelService`，杜绝双接口逻辑分叉或绕过状态机/围栏校验。

- **M3.5.2 目录治理**：`doctor --workspace-home PATH` 只读解析工作区路径，仅在 Cloud 路径存在时探测该挂载，并与 CloudStorage、显式 `--check-mount` 去重；私有 Vault 探针报告有效工作区根。CLI 专属 `cleanroom [status|list|prune|clean]` 支持 `--coco-home`、`--workspace-home`、`--cleanroom-dir`、`--older-than-seconds`、`--dry-run`、`--json`；不增加 MCP 操作。`candidate.verify` 的 `out_dir` 可省略或为 null，此时在洁净室分配一次性构建目录，通过 `OUT_DIR` 环境变量传给构建命令。
- **M4 冷启动、原生 GUI 与知识库只读通道**：新增第 13 个规范操作 `vault.read`（CLI + MCP 1:1 对等，支持 `manakit.toml` 自动发现、`cloud-ok` / `LOCAL_ONLY` 严格隔离与 `index`/`list`/`read` 只读渐进披露）；新增 CLI 专属 `workernel setup <status|validate|apply|provision-approver-key|register-mcp|build-gui|gui>` 与 `workernel-setup` 原生 `CoCo Setup.app` 入口（绝不进入 MCP）。
