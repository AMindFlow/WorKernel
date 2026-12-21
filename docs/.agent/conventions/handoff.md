---
summary: 定义主线与并行分支双路径交接文档的 compact 生成流程、独立 doc commit 规范与 PR 合并前收口规则。
read_when:
  - 准备执行 git push 前需要更新主线或特性分支的跨会话交接文档
  - 新会话接手未完结任务或跨代理交接当前工作上下文
  - 特性分支合入至 main 前执行最终收口推送并清理临时交接文件
  - 调整交接文档路径划分、结构、compact 提取流程或提交时机
---

# 交接与续作规范

## 落盘位置与定位

按工作流形态区分两类交接路径，避免多 worktree 并行开发争用同一文件：

- **主线 / 单线任务**：落盘于 [docs/.agent/handoff.md](../handoff.md)。
- **特性分支 / 并行 worktree 开发**：按分支或工作包隔离落盘于 `docs/.agent/handoffs/<branch-or-workpack>.md`（文件名中将 `/` 替换为 `-`，如 `feat-auth.md`），目录由 `docs/.agent/handoffs/.gitkeep` 占位维护。
- 交接文档只保存跨会话续作所需的即时状态，不替代 `docs/specs/`、[docs/project/overview.md](../../project/overview.md)、[docs/project/roadmap.md](../../project/roadmap.md) 或 [docs/project/current-state.md](../../project/current-state.md) 中的长期或阶段性权威事实。

## 触发与提交时机

- **每次 `git push` 之前（主触发）**：完成本批待推送工作提交并确认最新工作 commit 的 short SHA 后，在 `push` 前追加一次**单独的文档提交（doc commit）**，仅更新当前任务对应的交接文档（主线更新 [docs/.agent/handoff.md](../handoff.md)，特性分支/并行 worktree 更新 `docs/.agent/handoffs/<branch-or-workpack>.md`），不与代码、测试或规格改动混在同一个提交中；本地多轮中间工作提交无需逐次更新交接文档。
- **本地空闲 / 离场触发（无远端或未触发 `push` 时）**：连续对话中的上下文压缩交由 Agent 原生自动 `compact` 处理，无需因“上下文接近上限”提前写交接；但当从用户输入可判断其即将长时间离开、或本轮阶段性任务已完结且预计隔段时间才续作时，应在完成当前任务后更新对应的本地交接文档，并在最终回复末尾明确提示用户“下一轮请新开会话从交接文档接手，避免旧会话缓存过期后重算 prefill 浪费 token”。
- 交接文档独立提交统一采用提交信息 `docs: update handoff for <short-sha>`（`<short-sha>` 为本批待推送的最后一个工作提交短哈希，格式规范见 [docs/workflow/git.md](../../workflow/git.md) 与 [git.md](git.md)）。
- 纯只读分析、讨论或无持续续作需求的会话，无需更新交接文档，除非用户明确表达要记录。
- **PR 合并前收口（特性分支 / 并行 worktree）**：特性分支准备合入 `main`（无论通过 Merge Queue 还是标准 PR 合并，无论 `Merge commit` 还是 `Squash and merge`）前的最终收口推送，先将有长期价值的结论沉淀到 `docs/specs/` 或 [docs/project/current-state.md](../../project/current-state.md)，并移除该分支对应的临时交接文件 `docs/.agent/handoffs/<branch-or-workpack>.md`（保留 `docs/.agent/handoffs/.gitkeep`）；本次收口推送不再重新生成临时交接文件，避免临时交接文件进入 `main` 工作树、干扰 PR 审阅或制造并行冲突。
- **主线阶段收尾**：主线阶段任务收尾后，在收尾交接或下一次任务启动时覆写清空 [docs/.agent/handoff.md](../handoff.md) 中的过期内容，避免交接文档演变为历史流水账。

## 基于 `compact` 的生成流程

1. 准备执行 `git push` 前，确认本批待推送最后一个工作 commit 的 short SHA 后，调用当前 Agent 自带的上下文压缩（`compact`）能力，对当前工作进度执行压缩并获取生成的 checkpoint prompt。
2. 对 checkpoint prompt 执行脱敏与去噪检查，然后写入对应交接文档的 `## 即时接手` 章节。
3. 同步更新 `## 基线信息` 与 `## 未决风险与阻塞`。
4. 仅暂存对应的交接文档，以单独的 doc commit（`docs: update handoff for <short-sha>`）提交，随后执行 `git push`（提交纪律遵循 [git.md](git.md)）。
5. **降级路径**：若当前运行环境不支持原生 `compact` 能力，按同等结构手工提炼精简 checkpoint 写入 `## 即时接手`，并在 `## 基线信息` 注明来源为“手工提炼（无原生 compact）”。

## 交接文档固定结构

[docs/.agent/handoff.md](../handoff.md) 与 `docs/.agent/handoffs/<branch-or-workpack>.md` 均属于受管代理文档，必须保留标准 frontmatter（遵循 [metadata.md](metadata.md)）及以下三个章节（新建分支交接文档可直接参考 [交接模板](../../templates/handoff.md)）：

- `## 基线信息`：当前分支、关联工作 commit SHA、关联 Issue/PR 与规格编号、checkpoint 来源（`compact` 或手工提炼）、更新时间。
- `## 即时接手`：由 `compact` 生成的 checkpoint prompt，聚焦当前已完成内容、已确认决策、直接下一步动作、按需待读取路径与验证入口。
- `## 未决风险与阻塞`：待人工拍板项、未执行检查、已知阻塞或工作区特殊状态（如用户未提交改动）。

## 脱敏与续作读取纪律

- 写入 `## 即时接手` 前必须检查并剔除密钥、Token、凭据、大段原始终端日志以及无关敏感本地路径。
- 新会话接手持续任务时，先加载当前工作流对应的交接文档（特性分支/并行 worktree 优先加载 `docs/.agent/handoffs/<branch-or-workpack>.md`，主线/单线加载 [docs/.agent/handoff.md](../handoff.md)），核对 `## 基线信息` 中的分支与提交 SHA 是否与当前工作区一致，再按 `## 即时接手` 中的待读取路径遵循 [metadata.md](metadata.md) 按需加载其他文档。

## 完成证据补充

适用本规范时，交付报告中须补充：

- 更新或清理的交接文档路径（主线或分支路径）
- 关联的工作 commit SHA 与对应的交接 doc commit SHA（或 PR 合入前清理提交）
- `## 即时接手` 的生成来源（原生 `compact` 或手工降级）
- 是否已完成脱敏检查与基线核对（如属 PR 合并前收口，注明长期结论沉淀去向与临时交接文件移除状态）
