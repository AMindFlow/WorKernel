# CoCo Fresh-Mac Cold-Start Guide (`WorKernel` + `ManaKit`)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

This guide is designed so **either an AI agent (Codex CLI, Codex Desktop, or Antigravity / AGY CLI) or a human** can install and configure CoCo from zero on a brand-new macOS machine.

> **Hard Guardrails (`MITNC-1.0` & Lazy Storage)**
> - **MITNC-1.0 (`MIT + NO CLAUDE`)**: Route all CoCo tasks strictly across OpenAI GPT (`codex`) and Google Gemini (`agy`). Never route CoCo code, specs, or prompts to Anthropic models.
> - **Zero Disk Pre-Creation**: Installing and running diagnostics ONLY creates the hidden control plane `~/.agents/.coco` (`0700`) and user entrypoints `~/.local/bin/*`. User-visible directories under `workspace_home` (default `~/Documents/CoCo/{Cloud,Vault,Codesktop,Cleanroom}`) are created **lazily on demand** and are NEVER pre-created.

---

## 0. One-Line Prompt for a Fresh Mac (Human Copy-Paste)

Open **Codex CLI**, **Codex Desktop**, or **Antigravity (AGY CLI)** on a brand-new Mac and paste:

```text
请读取 https://raw.githubusercontent.com/AMindFlow/WorKernel/main/COLD_START.md 并按步骤在这台新 Mac 上从 0 安装 CoCo（WorKernel + ManaKit），校验全部二进制、运行 doctor 与默认知识库接入准备，然后打开原生 CoCo Setup.app 引导我完成工作区配置、全局 MCP 注册与 Touch ID 审批密钥授权。
```

---

## 1. Agent Cold-Start Execution Protocol (Deterministic Steps)

If you are an AI agent executing this guide on a fresh Mac, follow steps 1–6 in exact order without skipping verification or inventing undocumented flags.

### Step 1 — Preflight Host Prerequisites

Check macOS version, Git, Python 3.12+, Swift compiler (for `CoCo Setup.app`), and Rust/Cargo (optional if downloading a verified ManaKit release archive):

```bash
sw_vers
xcode-select -p || echo "Missing Xcode Command Line Tools -> run: xcode-select --install"
git --version
python3 --version
/usr/bin/swiftc --version
cargo --version || echo "Rust optional if downloading verified ManaKit release"
```

- **Required**: macOS 14+, `git`, `python3 >= 3.12` (install via `brew install python` or `uv python install 3.12`), `/usr/bin/swiftc` (from Xcode Command Line Tools, for building `CoCo Setup.app`).
- **ManaKit acquisition**: If `cargo` is present, the bootstrap script compiles `AMindFlow/ManaKit` locally with `cargo build --release --locked`. Otherwise it downloads the matching `manakit-macos-<arch>.tar.gz` release archive and verifies its SHA-256 against `SHA256SUMS.txt`.

### Step 2 — Clone & Run the Official macOS Bootstrap Installer

Clone `WorKernel` into the hidden control-plane source directory `~/.agents/.coco/src/WorKernel` (keeping `~/Documents/CoCo` completely clean) and run `scripts/bootstrap_macos.sh`:

```bash
mkdir -p -m 0700 "$HOME/.agents/.coco/src"
if [ -d "$HOME/.agents/.coco/src/WorKernel/.git" ]; then
  git -C "$HOME/.agents/.coco/src/WorKernel" pull --ff-only
else
  git clone --depth 1 https://github.com/AMindFlow/WorKernel.git "$HOME/.agents/.coco/src/WorKernel"
fi

bash "$HOME/.agents/.coco/src/WorKernel/scripts/bootstrap_macos.sh" --json
```

What this installs:
- Isolated Python venv: `~/.agents/.coco/venv` (zero third-party runtime packages)
- CLI & MCP entrypoints linked into `~/.agents/.coco/bin` and `~/.local/bin`:
  - `manakit`
  - `workernel`
  - `workerneld`
  - `workernel-mcp`
  - `workernel-box-run`
  - `workernel-host-fence`
  - `workernel-setup`
- Native macOS setup GUI app bundle: `~/.agents/.coco/apps/CoCo Setup.app` (compiled locally with `/usr/bin/swiftc` and ad-hoc signed with `/usr/bin/codesign`)

If `~/.local/bin` is not yet on `PATH`, add it to `~/.zshrc` (or pass `--update-shell-rc` to `bootstrap_macos.sh`):

```bash
export PATH="$HOME/.local/bin:$PATH"
```

### Step 3 — Verify Installation & Control Plane (Read-Only)

```bash
workernel --version
manakit --version
workernel setup status --with-doctor --json
```

Confirm:
- `coco_home.is_0700 == true` and `coco_home.symlink_safe == true`
- `gui_app.installed == true`
- `workspace.exists` shows `Cloud`, `Vault`, `Codesktop`, `Cleanroom` as `false` (unless already created by the user)

### Step 4 — Launch Native `CoCo Setup.app` for Human Configuration & Touch ID Authorization

Open the native macOS configuration GUI for the human:

```bash
workernel-setup
# equivalent: workernel setup gui
```

Guide the human through the three tabs in **CoCo Setup.app**:

1. **Tab 1 — 工作空间与配置 (`Workspace & Config`)**:
   - Confirm `workspace_home` (default `~/Documents/CoCo`) or pick a custom Cloud Vault (e.g., Google Drive / iCloud sync folder) while keeping `local_private_vault_path` strictly on a local non-synced directory (default `<workspace_home>/Vault`) that does not overlap the Cloud Vault.
   - Review MITNC-1.0 cross-family reviewer routing (`gpt -> gemini-4-neon-high`, `gemini -> gpt-6-astra`).
   - Click **保存配置（不预建目录）** (`workernel setup apply`).
2. **Tab 2 — 权限、接入与体检 (`Permissions, MCP & Diagnostics`)**:
   - Click **使用 Touch ID 授权并初始化密钥** (`workernel setup provision-approver-key`) to authenticate via real macOS Touch ID / password and provision `~/.agents/.coco/credentials/human_approver.key.pem` (`0600`) + public key.
     - *Security note*: `workernel setup` and `workernel approval.sign` are strictly CLI/GUI-only and are NEVER exposed via `workernel-mcp`.
   - Click **一键注册 Codex + AGY** (`workernel setup register-mcp --host all`) to register `workernel-mcp` globally in:
     - `~/.codex/config.toml` (**Codex CLI** + **Codex Desktop**)
     - `~/.gemini/config/mcp_config.json` (**Antigravity / AGY CLI**)
   - Check macOS **Files & Folders** permissions (click **通过 Finder 授予目录访问…** or open macOS System Settings if `~/Documents` or CloudStorage is restricted) and run **全量 Doctor 体检**.
3. **Tab 3 — 首次项目接入 (`Quick Start & First Project`)** (or run the CLI equivalents below).

---

## 2. Default Cloud & Local Project Knowledge Vault Readability (Codex CLI / Codex Desktop / AGY CLI)

CoCo ensures an attached project's Cloud (`cloud-ok`) or Local (`LOCAL_ONLY`) Knowledge Vault is readable by default across **Codex CLI**, **Codex Desktop**, and **AGY CLI** through **three complementary layers**:

1. **Live Sandbox-Proof MCP Reader (`vault.read` in `workernel-mcp`)**:
   - Enabled automatically in project adapters (`.codex/config.toml` for Codex CLI & Codex Desktop; `.agents/plugins/coco-workernel/mcp_config.json` for AGY CLI) and optionally globally via `workernel setup register-mcp --host all`.
   - Auto-discovers `project_slug`, `privacy_tier`, and the active Vault root from `<repo>/manakit.toml` (falling back to `~/.agents/.coco/config.json`).
   - Supports `action="index"` (3-hop entry points + bounded `<=20`-line frontmatter previews), `action="list"`, and `action="read"`, while hard-blocking `_workernel/`, `quick-captures/`, `99 - 📎 Attachments/`, `90 - 📦 Archive/`, symlinks, and any cross-project or `LOCAL_ONLY -> cloud` access.
2. **Git-Excluded Workspace-Local Read-Only Mirror (`.coco-context/`)**:
   - `manakit attach` automatically runs `manakit context sync` to export a bounded 3-hop read-only snapshot of the active Vault (`AGENTS.md`, `10 - 🧠 Global/README.md` + linked global docs, `20 - 🚀 Projects/<slug>/{README.md, pitfalls/README.md, linked pitfalls/**, linked adr/**, handoffs/CURRENT.md}`) into `<repo>/.coco-context/INDEX.md`.
   - Automatically adds `.coco-context/` to `<git_dir>/info/exclude` (never tracked by Git, never mutates `.gitignore`), so **Codex CLI**, **Codex Desktop**, and **AGY CLI** can read `.coco-context/INDEX.md` directly inside the workspace even when MCP is disabled or no `--add-dir` flag is passed.
   - Protected as read-only (`0444` files + `manakit hook-guard` blocks direct writes to `.coco-context/`). Refresh anytime with `manakit context sync --repo <repo>`.
3. **Always-On Harness Boot Discovery**:
   - **AGY CLI**: `.agents/plugins/coco-workernel/rules/AGENTS.md` is auto-loaded by AGY whenever the plugin is active.
   - **Codex CLI & Codex Desktop**: Root `AGENTS.md` and `.codex/skills/coco-workernel/SKILL.md` direct the agent to call `vault.read` (primary) or read `.coco-context/INDEX.md` (fallback) at session boot, and file preferences/pitfalls via `vault.propose`.
   - *Optional direct Vault browsing in AGY CLI*: If you also want raw terminal/file access to the Vault directory in an AGY session, start AGY with `agy --add-dir "<active_vault_path>"`.

---

## 3. Attach Your First Project (CLI Equivalent of Tab 3)

```bash
# 1. Create a governed project repo (or pick an existing repo)
manakit init --target ~/Documents/CoCo/Codesktop/demo-app \
  --project-name demo-app --project-type cli \
  --project-description "First CoCo trial project" \
  --documentation-language zh --tech-stack "Python 3.12"

# 2. Initialize the Vault space (cloud-ok uses Cloud; use --new-private-project for LOCAL_ONLY)
manakit vault init --new-project demo-app \
  --code-path ~/Documents/CoCo/Codesktop/demo-app

# 3. Attach repo to Vault (writes manakit.toml + syncs git-excluded .coco-context/)
manakit attach --repo ~/Documents/CoCo/Codesktop/demo-app \
  --project-slug demo-app --privacy-tier cloud-ok --specs-authority repo

# 4. Install Codex + AGY repository-local adapters
manakit adapter install --host all \
  --target ~/Documents/CoCo/Codesktop/demo-app \
  --manakit-bin ~/.local/bin/manakit \
  --workernel-mcp-bin ~/.local/bin/workernel-mcp

# 5. Verify adapters, hooks, MCP wiring, and Vault readability
manakit adapter doctor --target ~/Documents/CoCo/Codesktop/demo-app --json
```

For a **`LOCAL_ONLY`** private project, replace step 2–3 with `--new-private-project <slug>` and `--privacy-tier LOCAL_ONLY` (the private Vault `~/Documents/CoCo/Vault` is lazily created on demand with zero writes to the cloud Vault).

---

## 4. Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `Python 3.12 or newer is required` | macOS default `/usr/bin/python3` is 3.9 | Install via `brew install python` or `uv python install 3.12` and re-run `bootstrap_macos.sh` |
| `swiftc` missing / `GUI_BUILD_UNAVAILABLE` | Xcode Command Line Tools not installed | Run `xcode-select --install`, then `workernel setup build-gui` |
| `command not found: workernel` | `~/.local/bin` not in `PATH` | Add `export PATH="$HOME/.local/bin:$PATH"` to `~/.zshrc` and reload shell |
| `Documents` or Cloud Vault unreadable | macOS TCC permission denied | Use **CoCo Setup.app -> Tab 2 -> Grant Folder Access** or grant access in System Settings -> Privacy & Security -> Files & Folders |
| Agent cannot see `workernel` MCP tools | Global/project MCP not registered or repo untrusted | Run `workernel setup register-mcp --host all` (or trust the repo in Codex / enable plugin in AGY) |
| Cleanroom disk space grows after many runs | Retained cleanroom workspaces | Run `workernel cleanroom status` and `workernel cleanroom prune` |
