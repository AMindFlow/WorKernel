# 冷启动安装、原生 macOS 设置界面与默认知识库只读通道（`cold-start-and-macos-setup-gui`）

定义 `M4` 阶段零门槛新设备冷启动安装（`COLD_START.md` + `scripts/bootstrap_macos.sh`）、CLI 专属 `workernel setup` 运维接口、纯 Apple 原生 SwiftUI/AppKit/LocalAuthentication 配置与授权应用（`CoCo Setup.app` / `workernel-setup`），以及保障 Codex CLI、Codex Desktop 与 AGY CLI 默认可读 Cloud / `LOCAL_ONLY` 项目知识库的 `vault.read` 契约。

## WK-COLD-001 一键冷启动安装脚本与文档契约

- **要求**：
  1. 仓库根目录提供面向 Agent 与人类的一体化冷启动指南 `COLD_START.md` 与确定性安装脚本 `scripts/bootstrap_macos.sh`（支持 `--coco-home`、`--bin-dir`、`--src-dir`、`--workernel-repo`、`--manakit-repo`、`--manakit-bin`、`--skip-gui`、`--open-gui`、`--update-shell-rc`、`--json`）。
  2. 安装过程将克隆源码与虚拟环境限定在隐藏控制面 `<COCO_HOME>`（`0700`）内，严格保持用户工作空间 `workspace_home`（默认 `~/Documents/CoCo`）下的 `Cloud`、`Vault`、`Codesktop`、`Cleanroom` 全部按需惰性不预建；零第三方 Python 运行期依赖、零硬编码个人路径、零 Anthropic/Claude 调用（`MITNC-1.0`）。
  3. 存在 `cargo` 时本地锁定构建 `ManaKit`（`cargo build --release --locked`）；缺失 `cargo` 时仅允许从官方 Release 下载架构归档并通过 `SHA256SUMS.txt` 严格校验 SHA-256，校验失败立即中止。
- **验收**：离线隔离 `/tmp` 沙盒执行 `scripts/bootstrap_macos.sh --json` 成功安装全部 7 个入口（`manakit`、`workernel`、`workerneld`、`workernel-mcp`、`workernel-box-run`、`workernel-host-fence`、`workernel-setup`）与 `CoCo Setup.app`，且 `~/Documents/CoCo/*` 全部未被预建。

## WK-GUI-001 原生 macOS 配置与授权应用（`CoCo Setup.app`）

- **要求**：
  1. 纯 Apple 原生 SwiftUI + AppKit + LocalAuthentication 单文件源码 `workernel/macos_gui/CoCoSetupApp.swift`（零外部包、支持 macOS 14+），由 `workernel setup build-gui` 调用 `/usr/bin/swiftc -O -parse-as-library` 本地编译为 `<COCO_HOME>/apps/CoCo Setup.app`，以 `Contents/Resources/source-sha256.txt` 做源码哈希复用缓存并通过 `/usr/bin/codesign --force --sign -` 签名。
  2. 所有配置校验、原子保存、Touch ID 审批密钥初始化与全局 MCP 注册均通过后台子进程委托给 `workernel setup <status|validate|apply|provision-approver-key|register-mcp>`，保持 Python `home_layout.py` 与 `enclave.py` 为唯一权威实现。
  3. 界面提供 3 个原生页签：工作空间与 MITNC-1.0 路由配置（零预建）、Touch ID 审批密钥 + Codex/AGY 全局 MCP 注册 + macOS TCC 权限与 Doctor 体检、以及首个项目一键初始化/挂载/适配器安装与试用提示词复制。
- **验收**：`/usr/bin/swiftc -O -parse-as-library -warnings-as-errors` 零告警通过；`workernel setup build-gui` 产出可通过 `/usr/bin/codesign --verify --deep --strict` 的 `.app` 包且二次调用命中缓存复用。

## WK-SETUP-001 CLI 专属 `workernel setup` 与全局 MCP 注册

- **要求**：
  1. `workernel setup <status|validate|apply|provision-approver-key|register-mcp|build-gui|gui>` 与 `workernel-setup` 必须严格限定于本地 CLI/GUI，**严禁**进入 `CANONICAL_OPERATIONS` 或 `workernel-mcp` `tools/list`。
  2. `setup status` 为 100% 只读操作，报告控制面权限、工作区路径与惰性状态、审批密钥状态、依赖工具版本、Codex/AGY 全局 MCP 注册状态、Shell `PATH`、GUI 状态与 macOS TCC 可读性。
  3. `setup register-mcp --host <codex|agy|all>` 仅在用户显式触发时原子更新 `~/.codex/config.toml`（Codex CLI + Codex Desktop）与 `~/.gemini/config/mcp_config.json`（AGY CLI），拒绝软链并保留原有配置。
- **验收**：`tests/test_m4_cold_start_backend.py` 与 `tests/test_m4_cold_start_and_gui.py` 验证 MCP 物理隔离、配置原子性、Touch ID Fail-Closed 与零预建不变量。

## WK-VAULT-006 跨宿主只读知识库检索契约（`vault.read`）

- **要求**：
  1. 新增第 13 个规范双接口操作 `vault.read`（CLI 与 `workernel-mcp` 1:1 对等，带完整严格 JSON Schema），使 Codex CLI、Codex Desktop 与 AGY CLI 即使在严格工作区沙箱内也可只读访问活跃项目知识库。
  2. 支持 `repo_root` 自动解析 `<repo_root>/manakit.toml`（无软链）并按 `privacy_tier` 分流：`cloud-ok` 读主云库，`LOCAL_ONLY` 仅读已校验非云同步的本地隐私库且严禁触碰云库；全程严格只读，缺失目录返回 `VAULT_NOT_FOUND` 而绝不创建。
  3. 支持 `action`：`index`（入口与 `<=20` 行 Frontmatter 摘要列表）、`list`、`read`（单文档有界读取）；硬拒止 `_workernel/`、`00 - 📪 Inbox/quick-captures/`、`99 - 📎 Attachments/`、`90 - 📦 Archive/`、`.git/`、其他项目目录、`handoffs/archive/`、旧版项目 wiki 与规格目录、软链与超限文件（>256 KiB）。
  4. 双模 Vault v2 的入口均为 `AGENTS.md`、`Dashboard.md`、`10 - 🧠 Global/README.md`、当前项目 `README.md`、`pitfalls/README.md`、`handoffs/CURRENT.md`；允许读取全局 Markdown 与当前项目 `README.md`、`pitfalls/`、`adr/`、`handoffs/`、`inbox/` 下的 Markdown。项目 README 或 CURRENT 的隐私等级声明采用块式 Frontmatter，冲突报 `PRIVACY_TIER_CONFLICT`；索引规格权威为 `repo`；若仓库仍声明其他规格权威，索引返回 `SPEC_AUTHORITY_INVALID`。
- **验收**：CLI 与 MCP `tools/call("vault.read")` 返回等价结构化 JSON；`LOCAL_ONLY` 与敏感目录逃逸全部返回确定性拒绝码且零磁盘写入。
