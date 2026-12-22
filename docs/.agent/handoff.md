---
summary: 保存 WorKernel M0–M3 全量结项基线、CLI/MCP 双接口与双宿主崩溃接续交付清单及验证入口。
read_when:
  - 新会话冷启动接手 WorKernel 后续维护或与 ManaKit 跨仓联调
  - 核对 M0–M3 完整交付状态与验证命令
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M4 PR 合入生效）
- **当前阶段**：`M0`–`M4` 全部完成
- **关联立项规格**：[coco_workernel_design_v2.2.2.md](../requirements/sources/coco_workernel_design_v2.2.2.md)
- **Checkpoint 来源**：手工提炼（M4 新设备冷启动、原生 macOS CoCo Setup.app 与默认知识库只读通道收口，2026-12-22）

## 即时接手

- **已完成进展（`M0`–`M4` 全部闭环）**：
  - `M0`–`M3.5.2`：平台探针、控制面围栏、私有裸库、三轨工作箱、零残留 XNU Coalition Runner、三箱洁净室裁判、双模 Vault 账本、真实 `codex`/`agy` 箱内执行闭环、统一 `workspace_home` 惰性派生目录治理与 Darwin Seatbelt 同级目录硬隔离。
  - `M4`：交付新设备冷启动指南 `COLD_START.md` 与 `scripts/bootstrap_macos.sh`；交付纯 Apple SwiftUI/AppKit/LocalAuthentication 原生应用 `CoCo Setup.app`（`workernel-setup`）与 CLI 专属 `workernel setup <status|validate|apply|provision-approver-key|register-mcp|build-gui|gui>`；新增第 13 个规范 CLI/MCP 操作 `vault.read`（跨沙箱只读访问活跃 Cloud / `LOCAL_ONLY` 项目知识库），配合 `ManaKit` `context sync` 与 AGY `rules/AGENTS.md` 打通 Codex CLI、Codex Desktop 与 AGY CLI 默认知识库可读性。
- **待按需读取路径**：
  - [cold-start-and-macos-setup-gui.md](../specs/official/cold-start-and-macos-setup-gui.md)
  - [cli-mcp-and-doctor.md](../specs/official/cli-mcp-and-doctor.md)
  - [wave-runtime-orchestration.md](../specs/official/wave-runtime-orchestration.md)
- **验证入口**：
  - `pytest`、`managit check`、`manakit check`

## 未决风险与阻塞

- `native_tamed_admitted` 依实测证据保守保持 `false`，Track-A 保持强制 `workernel_managed`；严禁预建 `~/Documents/CoCo/{Cloud,Vault,Codesktop,Cleanroom}` 或引入任何 Anthropic / Claude 调用（`MITNC-1.0`）。
