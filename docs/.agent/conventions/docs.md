---
summary: 定义项目文档的单一事实来源、角色分工、更新触发条件、篇幅预算与人机共享文档治理规则。
read_when:
  - 创建、移动、拆分、合并、删除或实质性更新项目文档
  - 调整文档元数据、权威归属、路由结构或生命周期
  - 记录行为、架构、接口、工作流、路线图、决策或项目现状
  - 控制文档膨胀或判断是否值得新建文档
---

# 文档治理规范

## 单一事实来源（Canonical Home）

- 同一事实只保留一个权威出处。
- 其他文档可以简要概括或链接到权威出处。
- 不在多份文档中重复复制长篇规则或详细决策。

## 新建文档门禁

仅当以下四项全部明确时才创建新文档：

- 权威归属位置
- 主要读者
- 触发阅读的任务或生命周期条件
- 预期生命周期：活跃（active）、长期（durable）、临时（temporary）或归档（archived）

任一项不明确时，应更新现有权威文档，或暂不新建文档。

创建受管 Markdown 文档时，先确定 `summary` 与 `read_when` 再起草正文，格式与例外遵循 [metadata.md](metadata.md)。

## 文档角色

- **交接文档（Handoff）**：跨会话续作发射台，主线/单线任务落盘于 [docs/.agent/handoff.md](../handoff.md)，特性分支/并行 worktree 隔离落盘于 `docs/.agent/handoffs/<branch-or-workpack>.md` 并在 PR 合入前清理，规范见 [handoff.md](handoff.md)，模板见 [交接模板](../../templates/handoff.md)。
- **项目概述（Overview）**：长期稳定的项目画像，位于 [docs/project/overview.md](../../project/overview.md)，包含目标、价值、范围边界、领域术语、技术姿态、架构地图与文档权属。
- **项目路线图（Roadmap）**：立项初期基于用户愿景设计的阶段进度表，位于 [docs/project/roadmap.md](../../project/roadmap.md)，记录各阶段目标、交付物、验收退出条件、当前聚焦阶段与未决规划决策（项目级单例文档，随初始化生成后原位维护）。
- **当前状态（Current-state）**：按阶段/里程碑缓更新的项目基线，位于 [docs/project/current-state.md](../../project/current-state.md)，包含所处阶段（Phase）、阶段焦点、未决决策、已知风险与验证入口；日常在途进度通过引用 [docs/.agent/handoff.md](../handoff.md)（或分支交接文档 `docs/.agent/handoffs/<branch-or-workpack>.md`）承接，不复述长期概述。
- **需求总览（Requirements）**：完整需求登记与原始输入索引，位于 [docs/requirements/overview.md](../../requirements/overview.md)。
- **维度规格（Spec）**：面向人机共享的契约文档，按维度存放于 `docs/specs/{spike,official,superseded}/<维度>.md`，承载该维度的要求、来源、验收条件与同文件内的设计决定。
- **规则/规范（Convention / Workflow）**：面向开发者或代理的可复用行为与流程约束。
- **模板（Template）**：位于 `docs/templates/`，包含占位提示的可复用起点，不承载具体项目事实。

## 更新触发条件

受影响的文档须在同一变更中同步更新，仅反映当前有效行为与决策；除非直接服务于后续决策，否则不写入历史过程痕迹。

仅当变更影响以下内容时更新文档：

- 公开行为
- 架构或模块权属
- API、接口、数据契约或开发工作流
- 环境搭建、构建、测试、部署或发布流程
- 安全假设
- 项目愿景、阶段规划、里程碑顺序或退出条件变化（更新 [docs/project/roadmap.md](../../project/roadmap.md)）
- 阶段或里程碑切换、长期验证入口或阶段性风险变化（更新 [docs/project/current-state.md](../../project/current-state.md)）
- 活跃交接状态（按 [handoff.md](handoff.md) 更新 [docs/.agent/handoff.md](../handoff.md) 或特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`，并在 PR 合入前清理分支交接文件）
- 已确认的设计决定或项目规范

以下情况不更新项目文档：

- 纯错别字修正（除非修正文档本身）
- 无边界变化的纯内部重构
- 纯测试调整
- 临时排查笔记
- 流水账式进度日志
- 未发生阶段或里程碑切换的日常在途进度（不重复改写 [docs/project/current-state.md](../../project/current-state.md)，由活跃交接文档承接）
- 活跃交接路径或下一步阅读候选未发生变化时的猜测性状态改写

## 篇幅预算与分流路由

- 扩充内容前先检查目标文档长度。
- 优先使用精简索引配合按需路由的子文档，避免堆积巨型规则文档。
- 一般受管 Markdown 文档软预算为 150 行。
- `docs/.agent/` 下代理文档软预算为 300 行。
- 上述预算属于引导性阈值；文档防漂移检查入口为 `managit check`，受管范围与例外清单与 [metadata.md](metadata.md) 保持一致。
- 运行 `managit check` 时，篇幅超限仅报警告不返回非零退出码；受管文档 frontmatter 缺失/格式错误与 Markdown 相对路径断链按失败条件返回非零退出码。
- `docs/requirements/sources/` 下的不可变原始需求快照属于证据例外：保持原字节不变，经由 [docs/requirements/overview.md](../../requirements/overview.md) 路由，仅按需读取选定片段。
- 接近或超出预算前，优先拆分、精炼或将细节路由至专用子文档。

## 人机共享文档

- 规格文档统一按 [docs/workflow/sdd.md](../../workflow/sdd.md) 与 [docs/specs/AGENTS.md](../../specs/AGENTS.md) 组织在 `docs/specs/{spike,official,superseded}/<维度>.md`；拟改规格先写入 `spike/`，同文件内维护 `## 设计决定`，通过验收并合入后在 `official/` 生效，废弃或替换时同步更新 `superseded/`。
- `docs/specs/{spike,official,superseded}/<维度>.md` 通过生命周期目录与维度文件名进行结构化路由，不使用文档发现 frontmatter。
- 经过确认的计划产出应规范化吸收到对应路线图、维度规格或交接/PR 记录中；原始计划稿不得成为并行的事实来源。
- 稳定项目画像放 [docs/project/overview.md](../../project/overview.md)，阶段进度表放 [docs/project/roadmap.md](../../project/roadmap.md)，动态项目现状放 [docs/project/current-state.md](../../project/current-state.md)，需求入口与原始快照索引放 [docs/requirements/overview.md](../../requirements/overview.md)。
- 共享文档以人类可读的权威来源为第一定位；代理规范通过链接引用共享文档，不重复抄写长篇流程，聚焦于发现路由、隔离边界与执行证据。

## 目录级指令门禁（Scoped `AGENTS.md`）

- 仅当某目录内多个文件共享长期规则、权属边界或流程约束时，才添加目录级 `AGENTS.md`。
- 不得仅为列出目录内文件、复述 `summary` 或重复 `read_when` 创建目录级 `AGENTS.md`。
- 不满足上述条件时，直接依赖清晰命名与文档 frontmatter 作为路由面。

## 完成证据补充

适用本规范时，交付报告中须补充：

- 新建或更新的文档列表
- 所选权威归属位置
- 新建或修正的路由链接与引用
- 刻意未更新的文档及原因
