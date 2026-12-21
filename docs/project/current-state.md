---
summary: 记录 WorKernel 当前所处里程碑（M0）、阶段焦点、已知技术风险与验证命令入口。
read_when:
  - 了解 WorKernel 当前所处阶段（M0）、里程碑基线或阶段性平台风险
  - 查找当前仓库已确认的文档检查、构建或测试命令入口
  - 阶段或里程碑切换后同步更新项目现状基线
---

# 当前状态

> 本文件采用缓更新策略，主要在阶段/里程碑切换、验证入口变更或阶段性风险调整时更新，不重复 [项目概述](overview.md) 中的长期信息。日常在途进度请直接从 [跨会话交接文档](../.agent/handoff.md)（或特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`）切入。

## 基线状态

- **当前阶段**：`M0` — 平台探针实证与契约冻结（立项规格 `v2.2` 已冻结入仓，准备启动 `M0` 探针与首批 `spike/` 规格）。
- **默认分支**：`main`（遵循 GitHub Flow；特性开发在独立分支 / `git worktree` 中进行并经交叉审查后合入）。
- **开源/源码可用协议**：`MIT + NO CLAUDE License (MITNC-1.0)`（`LicenseRef-MITNC-1.0`，严禁调用 Claude 模型处理本仓内容）。

## 阶段焦点

- 执行 `M0` 4 项 macOS 底层能力实证探针（嵌套 Seatbelt、Secure Enclave 签名、云盘挂载点 `RENAME_EXCL`、宿主 Hook 能力探测）。
- 基于 [coco_workernel_design_v2.2.md](../requirements/sources/coco_workernel_design_v2.2.md) 第 4 部分提取图谱，只读审视本机旧版 `/Users/masterbee/Codesktop/tools/CoCo` 可复用骨架，在 `docs/specs/spike/` 起草 `M0/M1` 规格。

## 未决决策与已知风险

- **宿主嵌套沙箱限制**：若宿主进程自身已运行在禁止二次调用 `sandbox-exec` 的沙箱内，`native_tamed` 须按实测结果使用守护进程文件代理或自动降级为由宿主外独立 `workerneld` 派发的 `workernel_managed` 模式。
- **云盘 FUSE / FileProvider 原子语义差异**：不同云盘挂载驱动对 `RENAME_EXCL` 的支持度需由 `M0` 探针实测裁定。
- 仓库当前刚完成治理与立项基线初始化，尚未提交 Python 业务包与 `pytest` 测试套件。

## 验证入口

- 文档元数据、相对链接与篇幅预算检查：`managit check`
- 业务构建与自动化测试：待 `M0/M1` 建立 `pyproject.toml` 与 `pytest` 入口后登记。

## 下一步建议阅读

- 即时接手与下一步动作：[跨会话交接文档](../.agent/handoff.md)
- 阶段目标与红测门禁：[项目路线图](roadmap.md)
- 需求编号与 `v2.2` 完整设计快照：[需求总览](../requirements/overview.md)
