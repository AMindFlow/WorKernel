---
summary: 保存 WorKernel M0–M4 与 Vault v2 双模对称升级后的主线基线、验证入口及 M5 下一阶段交接清单。
read_when:
  - 新会话冷启动接手 WorKernel 后续维护、M5 演进或与 ManaKit 跨仓联调
  - 核对 M0–M4、Vault v2 交付状态、协作偏好与验证命令入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 Vault v2 与 M5 路线图 PR 合入生效）
- **当前阶段**：`M0`–`M4` 与 Vault v2 双模对称升级全部完成，进入 `M5` 演进规划阶段
- **关联立项规格**：[coco_workernel_design_v2.2.2.md](../requirements/sources/coco_workernel_design_v2.2.2.md)
- **Checkpoint 来源**：手工提炼（Vault v2 升级、hive 知识库迁移与 M5 交接准备，2026-12-23）

## 即时接手

- **已完成进展（`M0`–`M4` + Vault v2 全部闭环）**：
  - `M0`–`M3.5.2`：平台探针、控制面围栏、私有裸库、三轨工作箱、零残留 XNU Coalition Runner、三箱洁净室裁判、双模 Vault 账本、真实 `codex`/`agy` 箱内执行闭环、统一 `workspace_home` 惰性派生目录治理与 Darwin Seatbelt 同级目录硬隔离。
  - `M4`：交付新设备冷启动指南 `COLD_START.md`、`scripts/bootstrap_macos.sh`、纯 Apple 原生 SwiftUI `CoCo Setup.app`（`workernel-setup`）、CLI 专属 `workernel setup`（含 Codex/AGY 全局 MCP 注册）及第 13 个规范 CLI/MCP 操作 `vault.read`。
  - **Vault v2（纯编码项目 + 双模对称）**：`contract.freeze` 固定仅接受 `specs_authority = "repo"`（Vault 移除 `specs/` 与 `roadmap.md`）；`vault.propose` 支持 `LOCAL_ONLY` 项目向本机私有库独立 `00 - 📪 Inbox/proposals/` 投递跨项目私密全局提案（同时严密阻断写入或重叠云库）；`vault.read` 与 `export_coco_context` 切换至单根 `AGENTS.md`、`10 - 🧠 Global/README.md`、项目 `README.md`、`pitfalls/README.md` + `pitfalls/<domain>.md`、`adr/` 与 `handoffs/CURRENT.md`（封堵 `handoffs/archive/` 与遗留 `wiki/`）。
- **下一阶段建议任务（`M5`）**：
  1. 在全新 Mac 上按 `COLD_START.md` 执行首次真实跨设备冷启动试用与反馈闭环。
  2. 在 `docs/specs/spike/` 冻结并实现 **低风险小改快通道（Lightweight Fast-Path）**：区分局部小改快速本地直交与正式合入 `main` 的完整门禁（协作偏好已晋升至 `hive` `10 - 🧠 Global/preferences/collaboration-workflow.md`）。
- **待按需读取路径**：
  - [roadmap.md](../project/roadmap.md)
  - [vault-ledger-and-approvals.md](../specs/official/vault-ledger-and-approvals.md)
  - [vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md)
  - [cold-start-and-macos-setup-gui.md](../specs/official/cold-start-and-macos-setup-gui.md)
- **验证入口**：
  - `pytest`（无外层沙箱执行以覆盖真实 Seatbelt / Swift 测试）、`manakit check`、`workernel doctor`

## 未决风险与阻塞

- `native_tamed_admitted` 依实测证据保守保持 `false`，Track-A 保持强制 `workernel_managed`；严禁预建 `~/Documents/CoCo/{Cloud,Vault,Codesktop,Cleanroom}` 并严格遵守 `MITNC-1.0`（仅使用 Gemini / Codex 路由）。
- 协作偏好（待 `M5` 正式工具化）：当前 `main` 分支合入仍严格遵循 [git.md](../workflow/git.md) 的 PR / CI / Merge Queue 门禁；用户明确要求日常小修小改先在本地快速完成交付，待其指示“正式合入 `main`”时再走完整合入门禁。
