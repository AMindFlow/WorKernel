---
summary: 保存 WorKernel M0–M3 全量结项基线、CLI/MCP 双接口与双宿主崩溃接续交付清单及验证入口。
read_when:
  - 新会话冷启动接手 WorKernel 后续维护或与 ManaKit 跨仓联调
  - 核对 M0–M3 完整交付状态与验证命令
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M3.5 PR 合入生效）
- **当前阶段**：`M0`–`M3.5` 全部完成
- **关联立项规格**：[coco_workernel_design_v2.2.2.md](../requirements/sources/coco_workernel_design_v2.2.2.md)
- **Checkpoint 来源**：手工提炼（M3.5 人类首次试用收口，2026-12-22）

## 即时接手

- **已完成进展（`M0`–`M3.5` 全部闭环）**：
  - `M0`–`M3`：平台探针、控制面围栏、私有裸库、三轨工作箱、`LOCAL_PEERPID` 鉴权、`SEALING` 双读收获、零残留 XNU Coalition Runner、三箱洁净室裁判、双模 Vault 账本、远端 Git 租约与 CLI/MCP 1:1 对等。
  - `M3.5`：打通 `wave.dispatch` 自动工位物化 / `.coco-context/` / `WorkernelDaemon` / `AttemptLoopbackProxy` / `hook-state.json` / 受管 Worker 执行与 `wave.status`/`wave.wait`；补齐 CLI 专属交互式 TTY `workernel approval.sign`；落地 `vault.propose` 受控知识提案、全 12 工具完整 MCP JSON Schema 与 `scripts/install_local_bins.sh` 本机隔离安装；晋升 [wave-runtime-orchestration.md](../specs/official/wave-runtime-orchestration.md)、[human-interactive-approval.md](../specs/official/human-interactive-approval.md) 与 [vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md) 至 `official/`（`docs/specs/spike/` 已清空）。
- **待按需读取路径**：
  - [wave-runtime-orchestration.md](../specs/official/wave-runtime-orchestration.md)
  - [human-interactive-approval.md](../specs/official/human-interactive-approval.md)
  - [vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md)
- **验证入口**：
  - `pytest`、`managit check`、`manakit check`

## 未决风险与阻塞

- `native_tamed_admitted` 依实测证据保守保持 `false`，Track-A 保持强制 `workernel_managed`；严禁预建 `~/Documents/CoCo/Vault` 或引入任何 Anthropic / Claude 调用（`MITNC-1.0`）。
