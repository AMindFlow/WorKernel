# WorKernel

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

**WorKernel**（`Work` + `Kernel`）是 **CoCo**（`Co-Code`）体系下的 macOS 确定性多 Agent 工作运行时内核，面向 `Codex`（CLI / Desktop）、`Antigravity (AGY)` 等 Agent Harness 提供零 LLM 介入的物理隔离、洁净室验证裁判、只读知识库桥接与双云同步账本底座。

## 新设备冷启动（Fresh-Mac Cold Start & Native GUI）

在一台从未接触过 CoCo 的新 Mac 上，打开 **Codex CLI**、**Codex Desktop** 或 **Antigravity (AGY CLI)**，直接复制下面这一行即可让 Agent 从 0 安装并启动原生 macOS 配置向导 **CoCo Setup.app**：

```text
请读取 https://raw.githubusercontent.com/AMindFlow/WorKernel/main/COLD_START.md 并按步骤在这台新 Mac 上从 0 安装 CoCo（WorKernel + ManaKit），校验全部二进制、运行 doctor 与默认知识库接入准备，然后打开原生 CoCo Setup.app 引导我完成工作区配置、全局 MCP 注册与 Touch ID 审批密钥授权。
```

- 完整冷启动指南：[COLD_START.md](COLD_START.md)
- 原生 macOS 配置与授权界面：`workernel-setup`（或 `workernel setup gui`，本地 `/usr/bin/swiftc` 编译为 `~/.agents/.coco/apps/CoCo Setup.app`，支持 `workspace_home` 惰性配置、Touch ID 审批密钥初始化、Codex/AGY 全局 MCP 注册与首个项目接入；所有 `setup` 与 `approval.sign` 操作均仅限本地 CLI/GUI，绝不经 MCP 暴露）
- 默认项目知识库可读性：`workernel-mcp` 提供只读 `vault.read`（按 `manakit.toml` 跨沙箱读取活跃 Cloud 或 `LOCAL_ONLY` 知识库），配合 `manakit attach` / `manakit context sync` 自动生成的 Git 排除只读镜像 `.coco-context/INDEX.md`，保障 Codex CLI、Codex Desktop 与 AGY CLI 开箱即读项目文档。

## 核心职责

1. **五主体模式感知安全边界与 `1c` 物理工位隔离**：守护进程私有裸库（`~/.agents/.coco/workernel/repos/<project>.git`）+ 独立 `git worktree` 工位（`Tests & Oracles` / `Business Coding` / `CI & Tooling`）+ Unix Socket `LOCAL_PEERPID` 进程凭证核验 + Secure Enclave / `LocalAuthentication` 硬件签名审批票据。
2. **三模式原生 Subagent 治理**：支持 `native_tamed`（默认驯化宿主原生子代理）、`workernel_managed`（内核强接管派发）与 `native_trusted`（软契约追踪），在所有模式下强制开启控制面围栏。
3. **三箱洁净室裁判（拒绝运动员兼裁判）**：`Box-1` 离线构建冻结 -> `Box-2A` 受信 Oracle Runner 独立执行（隔离实现细节与私有反作弊断言）-> `Box-2B` Worker 测试套件执行 -> 四元组有界失败反馈脱敏回传。
4. **纯确定性自动机与零残留进程树 Runner**：SQLite `WAL + BEGIN IMMEDIATE` 状态机、macOS `setsid/setpgid` + `kqueue EVFILT_PROC` + `SIGKILL` 进程树全清、启动连续单调时钟（`CLOCK_CONTINUOUS_TIME`）租约恢复。
5. **双模 `00~99` Obsidian Vault 双云账本**：基于本地挂载云盘目录（`RENAME_EXCL` 无覆盖原子写入）维护 `_workernel/` 机器账本并单向派生人类可读 `handoffs/CURRENT.md`，与姊妹仓库 [`AMindFlow/ManaKit`](https://github.com/AMindFlow/ManaKit) 协同工作。

## 文档导航

- 项目概述与架构边界：[docs/project/overview.md](docs/project/overview.md)
- 阶段路线图（`M0 -> M3`）：[docs/project/roadmap.md](docs/project/roadmap.md)
- 当前基线状态：[docs/project/current-state.md](docs/project/current-state.md)
- 需求登记与 `v2.2` 原始立项规格：[docs/requirements/overview.md](docs/requirements/overview.md) / [coco_workernel_design_v2.2.md](docs/requirements/sources/coco_workernel_design_v2.2.md)

## 许可证

本项目采用 [`MIT + NO CLAUDE License (MITNC-1.0)`](LICENSE)（`SPDX-License-Identifier: LicenseRef-MITNC-1.0`）。
