---
summary: 保存 WorKernel M0–M3 全量结项基线、CLI/MCP 双接口与双宿主崩溃接续交付清单及验证入口。
read_when:
  - 新会话冷启动接手 WorKernel 后续维护或与 ManaKit 跨仓联调
  - 核对 M0–M3 完整交付状态与验证命令
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)，特性分支与并行 worktree 请在 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护并在 PR 合入前清理。

## 基线信息

- **当前分支**：`main`（随 M3.5.2 PR 合入生效）
- **当前阶段**：`M0`–`M3.5.2` 全部完成
- **关联立项规格**：[coco_workernel_design_v2.2.2.md](../requirements/sources/coco_workernel_design_v2.2.2.md)
- **Checkpoint 来源**：手工提炼（M3.5.2 本地目录体系收敛与去硬编码整改收口，2026-12-22）

## 即时接手

- **已完成进展（`M0`–`M3.5.2` 全部闭环）**：
  - `M0`–`M3.5.1`：平台探针、控制面围栏、私有裸库、三轨工作箱、`LOCAL_PEERPID` 鉴权、`SEALING` 双读收获、零残留 XNU Coalition Runner、三箱洁净室裁判、双模 Vault 账本、CLI/MCP 12 操作完整 Schema 1:1 对等、`workernel approval.sign`、`vault.propose`、真实 `codex` / `agy` 二进制箱内执行与白名单 HTTPS `CONNECT` 代理闭环。
  - `M3.5.2`：清理 `init_coco_home` 4 个悬空旧子目录预建并安全清理空旧目录，运行子目录按需 `0700` 创建；引入 `workspace_home`（默认 `~/Documents/CoCo`）按需惰性派生 `Cloud`/`Vault`/`Codesktop`/`Cleanroom` 并清零 `probes/runner.py` 个人路径硬编码；收敛三箱与候选核验工作区至 `<cleanroom_dir>`（含 `workernel cleanroom status/prune` 及 Darwin Seatbelt 同级目录硬隔离），并将 `git_bare.py` / `enclave.py` 内部瞬态临时文件收敛至 `<COCO_HOME>/workernel/tmp/`。
- **待按需读取路径**：
  - [wave-runtime-orchestration.md](../specs/official/wave-runtime-orchestration.md)
  - [human-interactive-approval.md](../specs/official/human-interactive-approval.md)
  - [vault-propose-and-mcp-schemas.md](../specs/official/vault-propose-and-mcp-schemas.md)
- **验证入口**：
  - `pytest`、`managit check`、`manakit check`

## 未决风险与阻塞

- `native_tamed_admitted` 依实测证据保守保持 `false`，Track-A 保持强制 `workernel_managed`；严禁预建 `~/Documents/CoCo/{Cloud,Vault,Codesktop,Cleanroom}` 或引入任何 Anthropic / Claude 调用（`MITNC-1.0`）。
