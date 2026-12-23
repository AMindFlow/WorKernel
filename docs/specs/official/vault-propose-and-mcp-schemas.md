# 维度规格：`vault.propose` 受控知识提案、完整 MCP Schema 与本机安装入口（M3.5）

- **来源**：`WK-REQ-005` / `WK-REQ-006`（`M3.5` 收口）、`docs/requirements/sources/coco_workernel_design_v2.2.2.md` §2.5 第 5 条
- **状态**：`official`（`M3.5` 验收生效）

## 1. 目标

1. 落地四层双速知识同步机制的第 4 层原语 `vault.propose`（CLI 与 `workernel-mcp` 1:1 对等），以受控接口替代 Agent 手拼 Markdown 提案。
2. 消灭 `TOOL_DEFINITIONS` 中全部空 `{}` 参数 Schema，使冷启动模型零盲猜即可一次调通全部 MCP 工具。
3. 提供可复现的本机可执行入口安装机制（独立 venv + `~/.agents/.coco/bin` / `~/.local/bin` 软链），确保 `manakit adapter install` / `doctor` 在真实终端开箱全绿。

## 2. 验收条目（AC）

1. **`WK-PROP-001`（`vault.propose` 受控 Frontmatter、防泄密与 `RENAME_EXCL` 原子写入）**：
   - 支持参数：`project_slug`、`scope`（`"project" | "global"`）、`slug`、`action`（`"create" | "update" | "supersede"`）、`suggested_target`、`summary`（1–160 字符单行）、`read_when`（1–5 条单行字符串，每条 1–120 字符）、`body`、`vault_root`（或 `cloud_vault_path` / `local_private_vault_path`）、`privacy_tier`（`"cloud-ok" | "LOCAL_ONLY"`）、`source_harness`、`source_device`、`created`、`tags`、`forbidden_patterns`。
   - **路由与隐私红线**：
     - `scope == "project"` -> `<active_vault>/20 - 🚀 Projects/<project_slug>/inbox/<slug>.md`；
     - `scope == "global"` -> `<active_vault>/00 - 📪 Inbox/proposals/<slug>.md`；
     - 双模 Vault v2 均具备 `10 - 🧠 Global/` 与 `00 - 📪 Inbox/proposals/`。当 `privacy_tier == "LOCAL_ONLY"` 时，两种 scope 均严格写入解析后的本机私有库（默认 `workspace_home/Vault`）；与显式或配置的云库重叠、云同步路径均报 `PRIVACY_TIER_CONFLICT`，云库写入 0 字节。
   - **防泄密与防隐蔽测试泄露扫描**：扫描所有用户输入字段（`slug`、`suggested_target`、`summary`、`read_when`、`body`），检出私钥头（`-----BEGIN ... PRIVATE KEY-----`）、常见密钥/Token 模式（`sk-`、`ghp_`、`gho_`、`github_pat_`、`AIza`、`AKIA`、`xoxb-`、`xoxp-`、`Bearer <secret>` 等）、`tests/holdout`、`holdout-store`、`restricted-evidence`、`EV-res-` 或调用方传入的 `forbidden_patterns` 时，必须阻断并返回 `PROPOSAL_LEAK_BLOCKED`（不落盘任何文件）。
   - **Frontmatter 硬门禁**：生成规范 YAML Frontmatter（无 Tab、无重复键、无块标量、总行数含闭合 `---` 严格 `<= 20` 行），通过 `atomic_publish_exclusive(..., is_machine_json=False)` 以 `renameatx_np(RENAME_EXCL)` 原子新建；同名冲突返回 `VAULT_IMMUTABLE_CONFLICT`，生成文件以 0 errors / 0 warnings 通过 `manakit vault check --strict`。

2. **`WK-MCP-001`（完整 MCP JSON Schema 零空 `{}` 属性）**：
   - `CANONICAL_OPERATIONS` 包含全部 13 个受控操作：`doctor`、`project.init`、`contract.freeze`、`wave.dispatch`、`wave.status`、`wave.wait`、`attempt.seal`、`candidate.verify`、`approval.verify`、`checkpoint.sync`、`recovery.resume`、`vault.propose`、`vault.read`（严禁包含 `approval.sign`）。
   - `TOOL_DEFINITIONS` 中每个工具的 `inputSchema.properties` 下**每个参数属性都必须声明明确的 `type`（或 `anyOf`/`oneOf`）与非空 `description`**，数组参数声明 `items`，枚举参数声明 `enum`，结构化对象参数声明嵌套 `properties`；严禁出现任何空 `{}` 属性字典。

3. **`WK-INST-001`（本机一键可执行入口安装与自检）**：
   - 提供独立可复现安装工具（`scripts/install_local_bins.sh` 及 Python 模块 `workernel.interfaces.install_bins`）：在隔离 venv（默认 `<coco_home>/venv`）安装 `WorKernel` 包，将 `workernel`、`workerneld`、`workernel-mcp`、`workernel-box-run`、`workernel-host-fence`（及可选传入的 `manakit` 二进制）链接至 `<coco_home>/bin` 与指定用户 bin 目录（默认 `~/.local/bin`），不污染全局系统 Python。
   - 支持在测试沙盒中指定 `--coco-home`、`--bin-dir`、`--venv-dir`、`--skip-venv-install` 或离线安装验证，确保所有可执行文件具备执行权限且 `--version` / `--help` 可用。

## 设计决定

- `vault.propose` 的 `action` 枚举固定为 `create | update | supersede`，与 `ManaKit/src/vault_check.rs` 静态校验完全一致。
- 安装脚本使用 `pip install --no-deps --no-build-isolation`（零运行时依赖）或在离线/无 wheel 场景下生成指向独立 venv 与源码路径的确定性可执行 shim，确保无外网依赖也能一键安装成功。
