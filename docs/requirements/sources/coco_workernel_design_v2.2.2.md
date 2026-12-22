# CoCo 项目启动包（`WorKernel` + `ManaKit` 正式开工基线 v2.2）

> [!IMPORTANT]
> **项目启动包定位与阅读说明（零前置上下文可读）**
> 本启动包汇总了 **CoCo 下一代受控多 Agent 工作运行时（`CoCo-WorKernel`）** 的完整立项基线：从**原始需求精炼与核心业务目标**、**四组件职责架构与按档位界定的可信计算基（TCB）/ 五主体强制边界**、**五大核心机制工程与安全协议**、**既有代码裁剪复用清单**到**分阶段实施 Roadmap（M0–M3）**。
> - **当前阶段状态**：**纯方案设计与架构审计阶段（Design-Only）**，尚未进入代码实施。
> - **审计目标**：任何未参与前期讨论的工程师或独立审查模型（如 `Codex GPT-6 Astra`）仅凭本文档即可完整理解“我们在做什么、为什么要这么做、信任边界在哪里、每个机制如何闭环”，并排查潜在的架构、并发、隔离或一致性漏洞。

配套纯离线单文件交互式概念状态模拟沙盘（浏览器直接打开即可交互体验核心状态流转；注：沙盘为教学与协议流转演示，真实内核边界由 M0–M3 实机集成测试验证）：[coco-workernel-demo.html](file:///Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/coco-workernel-demo.html)

````carousel
![全局职责沙盘：Codex / AGY 原生外接 WorKernel、ManaKit 与双平面存储](/Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/probe_arch-1440x900.png)
<!-- slide -->
![实验 1：原生 Subagent 三档管控切换（Hook 驯服 vs 全接管沙箱 vs 信任原生）与 1c 崩溃热重绑](/Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/probe_1c-1440x900.png)
<!-- slide -->
![实验 2：三轨真并行推进与 Verify-Rework 两级防自证收敛环](/Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/probe_referee-1440x900.png)
<!-- slide -->
![实验 3：macOS XNU 密封进程房零残留清场与自定义 VaultFS 断点交接](/Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/probe_ops-1440x900.png)
````

---

## 第一部分：原始需求精炼与核心业务目标（我们在做什么、为什么做）

### 1.1 背景与核心前提：面向“6 个月后更强模型”做减法与铸硬核

现有 [CoCo](file:///Users/masterbee/Codesktop/tools/CoCo)（`v0.3.0`，约 `4.5 万` 行 Python）验证了多 Agent 交付门禁的价值，但也背负了面向早期弱模型设计的沉重包袱（例如手把手教模型下一步调什么命令的保姆状态机、串行阻塞全流程的重型前置测试阶段、每次 `git push` 都要强制改写提交的 `handoff.md`，以及大量跟特定宿主紧耦合的胶水代码）。与此同时，[managit](file:///Users/masterbee/Codesktop/skills/managit)（约 `3.4k` 行零依赖 Rust CLI）已经把静态仓库治理、工作流规范模板与文档漂移检查做得非常轻巧。

我们的核心判断是：**未来 6 个月内，主流前沿大模型的团队协作能力与指令遵循能力将大幅提升**。因此：
- **果断砍掉的包袱**：不再用几千行代码去手把手引导模型“下一步该拼什么 CLI 参数”或硬编码审美模板；
- **模型变强也绝对替代不了、必须由确定性程序内核接管的四道物理边界**：
  1. **角色利益冲突**：同一个上下文里的模型既写代码又自己判对错，天然存在同源思维盲区与自圆其说；
  2. **视野污染与信息泄露**：只要隐藏验收测试用例和业务代码暴露在同一可读视图或共享 `.git` 对象库中，Agent 就可能看着错误实现写迎合性测试，或看着隐藏测试输入写特殊分支凑答案；
  3. **操作系统进程现场污染**：Agent 跑测试时派生的后台服务（如 `:3000` 端口服务器、脱离进程组的双 `fork` 守护进程）不会因模型更聪明就自动销毁，残留孤儿进程会占死端口、挂死管道甚至在下一轮任务里后台偷改工作树；
  4. **崩溃与跨设备同步一致性**：守护进程异常退出、电脑合盖休眠、GitHub 与本地同步云盘之间的异步延迟及无跨系统事务，属于分布式物理约束，必须靠带围栏（Fencing）的原子状态机解决。

因此，我们要从现有 `CoCo` 中提炼出一颗**零 LLM 推理逻辑、纯确定性的受控工作运行时内核 `CoCo-WorKernel`**，让开发者在日常使用的 **`Codex` 或 `Antigravity (AGY)`** 原生交互会话中直接外接这颗内核，实现受控、并行、可交接的多 Agent 软件交付。

### 1.2 核心业务目标（五大设计支柱）

1. **子代理三大工作准则**
   - **准则一：运动员绝不当裁判（全档位无条件强制）**。子代理口头汇报“100% 测试通过”在内核中的验证权重固定为 **0%**。产出必须交由外部洁净室自动合流构建与实跑测试，再经异构模型家族只读盲审，在 **Verify-Rework 循环**中自动打回修正直至收敛为技术候选（`complete`），最后只把纯粹的业务意图终审（`verified`）留给人类通过带外物理确认拍板。
   - **准则二：按档位明确界定的双向信息流隔离**。写测试的子代理面向冻结需求与接口契约编写测试，不接触未验收的业务实现；写业务的子代理可读取接口契约与冻结公开冒烟示例（支持本地 TDD 自检），但不接触隐藏验收测试源码、隐藏原始报错输出及用户的私人知识库。（注：该准则在 `workernel_managed` 下由 OS 内核强制保障，在 `native_tamed` 下由宿主钩子 + Shell 内核围栏协同保障，在 `native_trusted` 极速档下编码期自愿放宽、仅保留交卷后裁判。）
   - **准则三：三轨墙钟时间真并行（全档位无条件支持）**。废除串行重型前置测试等待。主控会话先冻结一份轻量接口与目录写域契约（目标时延 `<30 秒`，以通过契约完整性校验为准），随后 **`Tests & Oracles`（测试轨）|| `Business Coding`（业务代码轨）|| `CI & CD`（构建流水线轨）** 三轨同时并行推进。
2. **保留宿主原生 Subagent 追踪体验 + 三档自由切换**
   - `Codex` 与 `AGY` 的原生 Subagent 拥有优秀的实时任务树 UI 与工具流可视化。默认档 `native_tamed` 通过**外挂钩子门卫 + 内核命令垫片**驯服原生 Subagent；同时提供内核全接管无头沙箱 `workernel_managed`（跨家盲审与高敏任务强制使用）与信任原生极速档 `native_trusted`。
3. **代码、通用规范与长期项目知识三者彻底解耦（支持任意自定义 Obsidian Vault 路径）**
   - **通用工程规范与宿主接入套件独立**：原 `managit` 演进为 **`ManaKit`**（`manage` + `kit`，跨项目治理套件与宿主接入插件源），按版本分发通用工程纪律与 `Codex`/`AGY` 钩子插件，免去向每个业务仓拷贝十几份样板文件。
   - **GitHub 代码仓只放“回滚共命运资产”**：源码、测试、CI、极简 `AGENTS.md`、`manakit.toml` 以及与实现严格对齐的 `docs/specs/`；彻底取消每次 `git push` 改写 `handoff.md` 的提交税。
   - **自定义 `VaultFS`（Obsidian 知识库 Vault）支持“无 CoCo 裸 Harness”与“CoCo 受控模式”双模共用**：直接兼容 `00~99` 五层编号知识库结构（全局 `00 - 📪 Inbox` 提案缓冲、`10 - 🧠 Global` 个人偏好与跨项目长期记忆、`20 - 🚀 Projects/<slug>` 自包含项目空间、`90 - 📦 Archive`、`99 - 📎 Attachments`），让工作流通过 `proposals -> Global` 人类把关闭环持续向个人偏好收敛；接入 `WorKernel` 的项目仅在项目目录下增量挂载 `_workernel/` 只追加机器账本并自动渲染 `handoffs/CURRENT.md`，底层兼容本地磁盘、Google Drive 镜像挂载目录、iCloud 本地已下载目录、Syncthing 及通过原子不覆写探测的挂载盘。
4. **接受“有业务价值的断点”，拒绝伪造隐式状态平移**
   - 跨机交接或异常中断时，明确不跨机同步本机密钥与私有运行库，也不迁移模型隐式思维链（CoT）或写到一半的未校验脏文件树；**已完成并通过校验封存的并行轨道成果直接复用，未完成在飞轨道回退至最近一次经远端租约锚定的 Checkpoint 干净重跑**。
5. **已锁定的首期工程边界**
   - **`CoCo` 项目双独立仓形态**：在 `CoCo` 项目总目录下并列建设 **`WorKernel`**（Python 3.12+ / macOS 受控运行时内核仓）与 **`ManaKit`**（由 `managit` 演进的 Rust 零依赖治理 CLI、通用规范与宿主接入套件仓）两个独立代码仓（首期由现有 `CoCo + managit` 协同孵化，无需第三个外壳代码仓）。
   - **首期仅做 macOS**：深度利用 macOS `launchd` XNU Resource Coalition、内置 Seatbelt（`sandbox-exec`）与 `Secure Enclave / LocalAuthentication` 系统级人工确认，预留 `PlatformDriver` 抽象供后续扩展其他操作系统。
   - **本机私有资产统一收口**：所有本机私有文件统一归入 `~/.agents/.coco/`（`0700`），下设 `workernel/` 与 `manakit/` 二级子目录。

---

## 第二部分：总体架构、`CoCo` 双仓协作形态与 Obsidian Vault 目录规范

### 2.1 `CoCo` 首期双独立仓工程形态与 `Codex / AGY` 受控接入流程

延续 **`CoCo`**（`Co-Code`，一起编码）、**`WorKernel`**（`Work` + `Kernel`，受控工作内核）与 **`managit`**（`manage` + `git`）的拼合构词基因，跨项目治理与宿主插件套件正式定名为 **`ManaKit`**（`manage` + `kit`：从过去只管 Git 升级为管理通用规范、静态检查与多宿主接入套件）。

首期 `CoCo` 项目以项目总目录（或 GitHub 项目组）组织两个职责正交、独立发版的 Git 仓库：

```text
CoCo/                                           # CoCo 项目本地工作空间总目录（或 GitHub 项目组，非单一大杂烩仓）
├── WorKernel/                                  # 仓库 1：动态受控运行时内核 (Python 3.12+ / macOS, ~6k LOC)
│   └── 产出：workerneld / workernelctl / workernel-mcp / workernel-box-run / workernel-host-fence
└── ManaKit/                                    # 仓库 2：静态治理与宿主接入套件 (Rust 零依赖 CLI + 规则/插件包)
    └── 产出：manakit CLI / 版本化通用工程规范包 / Codex & AGY 的 Hooks + Skill + 受限子代理模板
```

**`Codex` / `AGY` 如何通过这两个仓库接入工具完成受控开发？（三步闭环）**
1. **本机一次安装**：安装 `WorKernel` 与 `ManaKit`，本机运行态与规范包自动收口至 `~/.agents/.coco/{workernel,manakit}`，并在 `~/.agents/.coco/config.json` 填写用户自己的 Obsidian Vault 路径 `vault_path`。
2. **业务项目一键挂载（`manakit attach` / `manakit init`）**：在任意目标业务 Git 仓库（包括后续自举开发 `WorKernel` 与 `ManaKit` 自身）执行 `manakit attach`：
   - 在业务仓写入极简 `AGENTS.md`、`manakit.toml`（固化唯一 `project_id`、`project_slug`、锁定的 `manakit` 规范版本与构建验证入口）及 `docs/specs/` 骨架；
   - 在用户的 Obsidian 知识库 `<VAULT_ROOT>/20 - 🚀 Projects/<project_slug>/` 下初始化（或平滑接入已有的）项目知识空间与 `_workernel/` 机器账本目录；
   - 为该项目自动挂载 `Codex` 与 `AGY` 接入件：注册 `workernel-mcp` 协调服务、配置全入口 `PreToolUse/Stop` 钩子、注册 `test / business / cicd` 三轨受限原生子代理定义。
3. **日常原生交互受控开发**：用 `workernel-host-fence codex` 或 `workernel-host-fence agy` 启动宿主会话。**`ManaKit` 负责“立规矩 + 挂宿主钩子 + 静态检查（`manakit check`）”**，**`WorKernel` 负责“隔沙箱 + 清进程 + 跑三箱洁净室与跨家盲审裁判 + Touch ID 终审签名 + 同步双平面断点”**，开发者全程在熟悉的 `Codex` / `AGY` 原生界面中工作。

### 2.2 四大组件全局拓扑与精确职责边界表

```mermaid
flowchart TB
    subgraph Hosts["外部宿主接入层：开发者日常使用的 Codex / AGY 原生会话"]
        Human["人类项目所有者 (Human Operator)\nmacOS Secure Enclave / LocalAuthentication 不可导出签名终审"]
        Leader["主控会话 (Leader Agent · 编排提案者，受 Hook + Leader Seatbelt 围栏约束)"]
        NativeSub["原生 Subagents（保留宿主原生任务树与实时工具流视图）"]
        Plugin["ManaKit 宿主薄插件（全工具入口 Hooks + Leader/Worker 命令围栏垫片）"]
        Leader -->|"原生调用 spawn_agent / invoke_subagent"| NativeSub
        Plugin -.->|"守护 ~/.agents/.coco 与钩子配置 & 路由 Shell 入内核围栏"| Leader
        Plugin -.->|"独立 hook.key 鉴权拦截越界读写 & Base64 路由 Shell"| NativeSub
    end

    subgraph Comp1["组件 1：CoCo-WorKernel（workerneld · 纯确定性运行时内核，0 行 LLM）"]
        CoordMCP["主控协调接口 (workerneld.sock · 需 leader_token)\n契约校验冻结、波次派发、打卡提案"]
        HumanAuth["带外人工密码学门禁 (Secure Enclave + LocalAuthentication)\n单次防重放签名确认 candidate.verify & UNKNOWN 处置"]
        BoxShim["方案 1c 投影箱 & 围栏命令垫片\n守护进程私有 SEALING 快照 + 预写式 XNU 进程房间"]
        Referee["Verify-Rework 两级裁判所\n跨进程黑盒硬验收 / 白盒分级洁净室 + 跨家无头只读盲审"]
        Syncer["带围栏双平面同步器\nfencing_epoch 租约 + 持久化意图对账 + RENAME_EXCL VaultFS"]
    end

    subgraph Comp2["组件 2：ManaKit（原 managit 演进 · 协作公约与可信插件安装源）"]
        Rules["跨项目版本化工程规范包 & 固定诊断模板库（manakit@vX.Y）"]
        Linter["零依赖静态检查 CLI（manakit check：校验 Specs / 契约 / Secure Enclave 签名回执）"]
    end

    subgraph Comp3["组件 3：双同步平面（3A GitHub 代码仓 + 3B 双模兼容 Obsidian Vault）"]
        GitHub["组件 3A · GitHub 代码仓（代码回滚共命运 + 权威租约/意图锚点）\nAGENTS.md / manakit.toml / docs/specs/ / src/ / tests/ / refs/coco/*"]
        Vault["组件 3B · Obsidian 知识库 (<VAULT_ROOT> · 裸 Harness 与 CoCo 共用)\n00-Inbox / 10-Global(个人偏好) / 20-Projects(wiki+handoffs+_workernel)"]
    end

    subgraph Comp4["组件 4：本机私有总根 ~/.agents/.coco/（0700 · 绝不同步）"]
        LocalRoot["config.json / manakit/ / credentials/ / workernel/(runtime.db, restricted-evidence, sealed)"]
    end

    Human ==>|"系统级安全确认（同 UID Agent 无法伪造）"| HumanAuth
    Leader <-->|"MCP / CLI (leader_token)"| CoordMCP
    Plugin <-->|"hook.key + 宿主 session_id"| BoxShim
    Comp2 -->|"注入冻结规范切片 & Hook 脚本"| BoxShim
    Comp2 -->|"静态合规检查"| GitHub
    Referee <-->|"拉起异构模型无头只读盲审"| BoxShim
    Syncer <-->|"fencing 原子推送 & REST 单点对账"| GitHub
    Syncer <-->|"RFC 8785 JCS 不覆写原子落盘"| Vault
    Comp1 <--> LocalRoot
```

| 组件编号与名称 | 物理形态与位置 | 只负责什么（In-Scope） | 绝不负责什么（Out-of-Scope） |
| --- | --- | --- | --- |
| **组件 1：`WorKernel`（`CoCo-WorKernel`）** | `CoCo/WorKernel` 独立代码仓；运行态位于 `~/.agents/.coco/workernel/` | 无 `.git` 角色过滤投影箱、私有区 `SEALING` 快照收割、每 `Attempt` 专属 Socket 与令牌校验、macOS XNU 进程房间清零、三箱离线洁净室与跨家盲审执行、Secure Enclave 人工签名门禁、私有裸仓围栏同步与 `UNKNOWN` 对账 | **0 行 LLM 提示词推理**；不信任任何 Agent（含 Leader）自填的验证或人工批准声明 |
| **组件 2：`ManaKit`**（`managit` 演进） | `CoCo/ManaKit` 独立代码仓；本机版本缓存在 `~/.agents/.coco/manakit/` | 维护跨项目通用工程底座规范；提供零依赖 `manakit attach / check / vault init / vault check / remote setup` CLI；分发按宿主版本适配的 `Codex`/`AGY` 钩子插件与受限子代理角色定义 | 不介入运行时动态进程管控或状态存储；不硬编码具体用户的个人习惯或业务项目路线图 |
| **组件 3：双同步平面**（`3A GitHub` + `3B VaultFS`） | `3A`：业务代码仓与 GitHub 远端；<br>`3B`：`config.json` 自定义的 `<VAULT_ROOT>`（及 `LOCAL_ONLY` 本机私有库） | **`3A GitHub`**：存回滚共命运资产（`src/`、`tests/`、`.github/`、`AGENTS.md`、`manakit.toml`、`docs/specs/`）及远端权威租约/意图引用 `refs/coco/*`；<br>**`3B VaultFS`**：兼容裸 Harness 与 `CoCo` 双模的 `00~99` 知识库（`10 - 🧠 Global` 个人偏好记忆、`00 - 📪 Inbox` 提案缓冲、`20 - 🚀 Projects/<slug>/{wiki,inbox,handoffs,_workernel}`） | `3A` 彻底移除每次推送改写的 `handoff.md`；<br>`3B` **严禁初始化 `.git`、严禁存 SQLite 或可变机器指针 `LATEST.json`**；`LOCAL_ONLY` 隐私项目严禁向云端 `<VAULT_ROOT>` 写入任何字节 |
| **组件 4：本机私有总根 `~/.agents/.coco/`** | 本机本地磁盘固定路径（强制 `0700`，禁止软链接与云盘目录） | 统一存放单机 `config.json`、`manakit/` 可信安装缓存、`credentials/`（代理上游凭据与 `hook.key`）以及二级目录 `workernel/`（`runtime.db`、私有权威裸仓 `repos/`、私有 `sealed/` 快照区、本机受限原始证据 `restricted-evidence/`、隔离箱与洁净室） | 严禁纳入任何 Git 仓库或云盘同步目录 |

### 2.3 按档位界定的可信计算基（Mode-Scoped TCB）与五类主体强制执行矩阵

在同一台 macOS 开发机上，主控会话（Leader）、各轨子代理（Track Worker）、异构盲审员（Blind Reviewer）与人类开发者默认共享同一操作系统 UID。**仅在表格上写“无权”不是安全机制，必须明确每一项禁止令背后的强制执行原语，以及不同档位下哪些组件属于可信计算基（TCB）**：

- **可信计算基（TCB）精确边界、常驻控制平面围栏与部署形态区分**：
  - **`workernel_managed` 执行体 TCB**：单个被托管的无头 Worker / Blind Reviewer 执行体仅依赖 `macOS 内核 (XNU Coalition / Seatbelt / SecurityServer & Secure Enclave)` + `workerneld` + `ManaKit 可信安装链`，不依赖宿主应用层钩子。
  - **全档位不可放宽的“控制平面隔离底线”（含完整 `<repo>/.git/**` 禁写与 `native_trusted` 准入前提）**：任何档位（包括极速档 `native_trusted`）**只能按需放宽业务仓内工作树普通源码之间的编码期视野，绝对不允许放宽对控制平面资产（`~/.agents/.coco/{credentials,workernel/runtime.db,workernel/repos,workernel/holdout-store,workernel/sealed,workernel/restricted-evidence}`、`<repo>/.agents/**`、`<repo>/.codex/**`、**整棵 `<repo>/.git/**` 写权限**、`~/.ssh`、`~/.config/gh`）的强制隔离**！因此：
    1. **推荐启动方式（零工具延迟的内核级控制平面围栏）**：通过外层启动器 `workernel-host-fence` 套一层精细化 Seatbelt 启动宿主会话（`codex` / `agy`）：在 OS 内核层禁读写上述内核私有数据库/凭据/裸仓与 `<repo>/.git/**` 写权限，同时精确放行连接 `workerneld.sock`、宿主演进所需目录及对应投影箱 `boxes/<attempt_id>/workspace`（钩子可通过专用受控本地 Socket + 内核 `LOCAL_PEERPID` 校验或独立 `_coco_workernel` 服务 UID 通信，无需向被围栏宿主暴露裸文件密钥）；
    2. **单 UID 无外层围栏时的钩子扩展 TCB**：若未启用 `workernel-host-fence` 或独立 `_coco_workernel` UID，则宿主 Hook 引擎、宿主 `session_id` 源与 `ManaKit` 钩子适配器构成部署级扩展 TCB（`native_trusted` 也必须保留最小控制平面禁读写钩子；无控制平面围栏时直接禁止启用 `native_trusted`）。

| 安全主体（Principal） | TCB 归属 | 强制执行机制（不仅仅靠 UNIX `0700`） | 允许的操作集合 | 强制封死的操作与防绕过机制 |
| --- | --- | --- | --- | --- |
| **1. `workerneld` 守护进程** | **核心运行时 TCB** | 独占管理 `~/.agents/.coco/workernel/` 状态库、私有快照区 `sealed/` 与回环代理 | 执行沙箱派生、快照冻结、洁净室验证、请求系统安全签名与远端围栏推送 | 自身代码、配置与 `manakit/` 钩子目录在启动时校验只读清单哈希，任何运行期未授权篡改直接拒绝服务 |
| **2. `Human Operator`（人类项目所有者）** | **最高业务授权 TCB** | **macOS Keychain / Secure Enclave 不可导出签名密钥（`kSecAccessControlPrivateKeyUsage \| kSecAccessControlUserPresence`）**：每次签发均新建独立 `LAContext`（`touchIDAuthenticationAllowableReuseDuration = 0`，禁止复用缓存认证），在系统级 Touch ID / `SecurityAgent` 安全弹窗中明文绑定展示 `(action, project_slug, candidate_oid, public_evidence_sha256)` | 签发带硬件/系统密码学签名的 `candidate.verify`、`UNKNOWN` 人工补偿指令及降级豁免配置 | **关键防篡改性质**：私钥永不离开 Secure Enclave / `secd`。哪怕同 UID 进程绕过钩子直接用 `sqlite3` 篡改本地 `runtime.db` 中的状态字段，也**绝对无法伪造出能通过 `manakit check` 与远端门禁验签的 ECDSA P-256 人工批准签名** |
| **3. `Leader Agent`（主控交互会话）** | **非裁判（受钩子 + 控制平面围栏 + 会话日志禁读 + Vault 只新建代理 + 远端写凭据剥离约束）** | 1) 持短期 `leader_token` 访问 `workerneld.sock` 编排接口；<br>2) **本地、宿主轨迹与 Vault 围栏**：禁读宿主底层子会话原始轨迹日志（如 `transcript*.jsonl`、`~/.codex/sessions/**`，防绕过出口阀门偷读测试轨隐藏夹具）；对 `<VAULT_ROOT>` 文件系统默认**全只读**（禁读 `.obsidian/**`、`00 - 📪 Inbox/quick-captures/**` 与库外路径），新增提案必须经 `workerneld` 受控接口以 `RENAME_EXCL` 只新建写入 `proposals/` 或项目 `inbox/`；禁写 `<repo>/.git/**`，禁读 `~/.ssh`、`~/.config/gh` 与写类外部 MCP；<br>3) **远端写凭据独占收口**：GitHub 写凭据仅存 `workerneld` 独占凭据区 | 发起薄契约冻结提案、派发波次、按三跳 `≤20` 行预览法只读检索 `10 - 🧠 Global/` 与当前项目 `wiki/`、提交新提案至 `proposals/` 或 `inbox/`、只读查询 `_workernel/` 公开回执、申请打卡同步 | **无法直读测试轨子会话原始日志；无法直接改删 `Global/`、`wiki/`、已有提案或 `_workernel/`；`LOCAL_ONLY` 项目下硬性阻断访问云端 `<VAULT_ROOT>`；无凭据绕过 `workerneld` 直推远端** |
| **4. `Track Worker Attempt`（测试/业务/CI 子代理）** | **非可信受控执行体** | **全档位常驻控制平面围栏**（外层 `workernel-host-fence` Seatbelt / `_coco_workernel` UID / 常驻控制平面拒读钩子）+ 按档位叠加：`workernel_managed` 全进程 Seatbelt，或 `native_tamed` 全工具钩子 + `workernel-box-run` Seatbelt；专属 `ipc/broker.sock` + `attempt_ipc_secret` | 在授权工作视图内读写业务/测试文件、申报 `OUTPUT_READY`（`native_trusted` 仅放宽仓内非 `holdout-store` 文件视野） | **三档无条件封死**访问 `~/.agents/.coco/**`（含 `runtime.db`、`credentials/`、`holdout-store/`、`sealed/`）、钩子配置、远端 GitHub 写凭据与 `workerneld.sock` |
| **5. `Tier-2 Blind Reviewer Attempt`（跨家盲审执行体）** | **非可信只读辅助审查体（与普通 Worker 严格区分）** | 强制以 `workernel_managed` 无头只读 Seatbelt 沙箱运行（工作树全路径 `deny file-write*`，仅开放空 `tmp/` 与单 Attempt 令牌回环代理） | **只读访问** `docs/specs/`、`contract_commit`、合流树完整原始 Diff 以及公开证据摘要（测试轨审查员另可读合流 `tests/holdout` Diff） | 零文件写权限、无权连接协调接口、无权读 `<VAULT_ROOT>` 私人笔记；其输出由 `workerneld` 进程直采并经有限域白名单裁剪后才可下发业务轨 |

### 2.4 `~/.agents/.coco/` 目录结构与用户自定义 Vault 配置

```text
~/.agents/.coco/                                # (0700, 拒绝软链接, 必须在非云盘本地 APFS 分区)
├── config.json                                 # 用户全局配置：自定义 vault_path、默认 isolation_mode 等
├── manakit/                                     # ManaKit 版本化规范缓存、固定反馈模板库与可信 Hook 适配器
├── credentials/                                # (0700) Leader/Worker Seatbelt 与 PreToolUse 均硬性禁读
│   ├── human_approver_pubkey.pem               # Secure Enclave 不可导出人工批准密钥对应的公钥（供离线验签）
│   ├── upstream_providers.json                 # (0600) 回环鉴权代理专用的上游模型凭据引用
│   └── hook.key                                # (0600) 仅供宿主 Hook 进程向 workerneld 鉴权的本地密钥
└── workernel/                                  # (0700) CoCo-WorKernel 运行态根目录
    ├── workerneld.lock                         # 单实例 flock 排他锁
    ├── workerneld.sock                         # (0600) 主协调 Socket（须持 leader_token 鉴权）
    ├── runtime.db                              # SQLite WAL（波次、Attempt 状态机、预写房间账本、操作日志）
    ├── repos/                                  # (0700) 守护进程私有权威裸仓 (<project>.git · Agent 绝不可触碰)
    ├── holdout-store/                          # 编码期暂存的隐藏验收测试树（脱离主工作区防 IDE 自动索引）
    ├── restricted-evidence/                    # (0700) 本机受限原始证据域（存 holdout 原始 stdout/堆栈，绝不明文入 Vault）
    ├── sealed/                                 # (0700) 守护进程私有不可变收割区（所有 Worker Seatbelt 均不可见不可写）
    │   └── <attempt_id>/                       # SEALING 校验与代提交的唯一静态输入源
    ├── git-indices/                            # 内核私有临时 Git index
    ├── boxes/
    │   └── <attempt_id>/                       # 例如 attempt-01-biz（单次执行尝试专属沙箱根）
    │       ├── workspace/                      # ACTIVE 态无 .git 角色过滤投影目录（无外指软链、无硬链）
    │       ├── ipc/                            # 父目录挂载点，内含专属 broker.sock（需 attempt_ipc_secret）
    │       ├── home/                           # 无头沙箱虚拟 HOME（零原始 OAuth 凭据）
    │       └── tmp/                            # 任务私有临时区
    └── cleanroom/                              # 多箱离线洁净室（Box-1 构建 / Box-2A 独立断言 / Box-2B 套件）
```

`~/.agents/.coco/config.json` 示例（`vault_path` 支持任意用户自定义本地 Obsidian Vault 路径）：

```json
{
  "schema_version": 1,
  "vault_path": "/Users/<yourname>/CloudMount/MyKnowledgeVault",
  "local_private_vault_path": "/Users/<yourname>/Documents/CoCo/Vault",
  "vault_dirs": {
    "inbox": "00 - 📪 Inbox",
    "global": "10 - 🧠 Global",
    "projects": "20 - 🚀 Projects",
    "archive": "90 - 📦 Archive",
    "attachments": "99 - 📎 Attachments"
  },
  "default_isolation_mode": "native_tamed",
  "max_rework_rounds": 3,
  "human_auth_policy": "macos_local_authentication",
  "credential_isolation": "strict_loopback_proxy",
  "reviewer_routing": {
    "gpt": "gemini-4-neon-high",
    "gemini": "gpt-6-astra",
    "claude": "gpt-6-astra"
  }
}
```

### 2.5 双模兼容的 Obsidian 知识库（`<VAULT_ROOT>`）完整目录架构与个人偏好进化闭环

该目录规范同时支持**“不接 `CoCo` 的裸 Harness 日常知识沉淀”**与**“接入 `CoCo-WorKernel` 的强受控并行开发”**，并由 `ManaKit` 提供开箱即用的初始化与体检工具（`manakit vault init` / `manakit vault check`；其他用户既可将 `vault_path` 指向专用独立 Vault，也可指向个人大 Vault 下的专属子目录，且可通过 `vault_dirs` 自定义纯英文目录别名）：

```text
<VAULT_ROOT>/                                       # 自定义 Obsidian 知识库根目录（严禁初始化 .git；围栏禁越出此根且禁访问 .obsidian/）
├── AGENTS.md                                       # 知识库总控协议（三跳 ≤20 行预览法、分层 Frontmatter、SSOT 新建门禁）
├── Dashboard.md                                    # Obsidian Dataview 统一控制台（同屏汇总“有/无 CoCo”全部项目的活跃交接与待审提案）
│
├── 00 - 📪 Inbox/                                  # 【全局缓冲区】
│   ├── proposals/                                  # [CoCo 模式经受控接口 RENAME_EXCL 只新建；裸模式按协议约定新建] 跨项目待审提案 (<slug>.md)
│   └── quick-captures/                             # [人类随记 · CoCo 模式默认物理禁读；裸模式按协议不主动写]
│
├── 10 - 🧠 Global/                                 # 【跨项目个人长期记忆 · CoCo 模式内核硬只读；裸模式约定只读/可选只读挂载】
│   ├── 00-Index.md                                 # 全局记忆路由总入口（MOC）
│   ├── profile/                                    # 个人画像、多设备环境与协作习惯（驱动工作流向个人偏好持续收敛，严禁存密钥）
│   ├── standards/                                  # 个人增量代码品味、Git 与文档偏好（叠加以高于 ManaKit 出厂通用底座）
│   ├── tech-stack/                                 # 按技术栈单文件维护的实战避坑库（如 swiftui.md / python-asyncio.md）
│   ├── playbooks/                                  # 纯文本排障 SOP、Review 清单与方法论
│   └── decisions/                                  # 跨项目架构、隐私分级与工具链决策（accepted | superseded | deprecated）
│
├── 20 - 🚀 Projects/                               # 【按项目自包含空间 · 裸 Harness 项目可零成本平滑挂载升级为 CoCo 受控项目】
│   ├── _template/                                  # 标准项目初始化模板
│   └── <project_slug>/                             # 具体项目目录
│       ├── AGENTS.md                               # 项目标识与隐私等级（须与 manakit.toml 的 privacy_tier 一致，冲突拒绝启动）
│       ├── wiki/                                   # [CoCo 模式内核硬只读；裸模式约定只读 · 正式项目知识 SSOT]
│       │   ├── README.md                           # 项目名片与知识地图（MOC）
│       │   ├── roadmap.md                          # 跨分支阶段目标与退出条件（缓更新）
│       │   ├── adr/                                # 重大架构决策（accepted | superseded | deprecated）
│       │   ├── pitfalls.md                         # 已验证的排障经验与避坑清单
│       │   └── specs/                              # 模块规格（spike | official | superseded；与代码仓 docs/specs/ 单源切换）
│       ├── inbox/                                  # [CoCo 模式经受控接口 RENAME_EXCL 只新建；裸模式按协议新建] 本项目待审提案
│       ├── handoffs/                               # [跨设备 / 跨 Harness 人类可读交接视图]
│       │   ├── CURRENT.md                          # 裸 Harness 直接更新；接入 CoCo 后仅由 workerneld 在打卡时自动渲染投影！
│       │   └── archive/                            # 历史交接只追加归档（YYYYMMDD-HHMM-<harness>.md）
│       └── _workernel/                             # 【唯一增量 · 仅接入 CoCo-WorKernel 的项目生成，manakit vault check 自动跳过】
│           ├── project.json                        # 唯一 project_id (UUID) 与远端仓库指纹锚点（防跨机目录不同名或撞名串库）
│           ├── checkpoints/CP-<seq>-<sha>-<h>.json # 机器权威断点（RFC 8785 JCS 信封，RENAME_EXCL 原子不覆写）
│           ├── evidence/EV-pub-<sha256>.json       # 公开脱敏验证证据摘要（complete 铸造，零 holdout 原始内容）
│           ├── approvals/AP-<sha256>.json          # Touch ID / Secure Enclave 硬件签名的人工终审与补偿回执
│           └── restricted/                         # 默认空；仅显式开启跨机排障归档时存放受 Keychain 保护的加密密文 (*.enc)
│
├── 90 - 📦 Archive/                                # [硬只读 · 日常默认不检索] 已完结项目与被替代的旧版正式文档
└── 99 - 📎 Attachments/                            # [禁止目录扫描] 截图/图表/PDF（仅允许按已授权笔记内的显式相对路径单文件只读）
```

**五大双模融合与安全闭环规则**：
0. **“裸 Harness 模式”与“`CoCo` 受控模式”的真实强制主体区分（诚实边界披露）**：
   - **`CoCo` 受控模式（`workernel-host-fence` + `workerneld` 在线）**：`Global/`、`wiki/`、`_workernel/` 的只读保护以及 `proposals/`、`inbox/` 的 `RENAME_EXCL` 只新建约束由 **OS Seatbelt / 钩子与 `workerneld` 代理在内核/运行时层物理强制执行**；
   - **纯裸 Harness 模式（完全不启动 `WorKernel`）**：仅提供**目录拓扑兼容与 `AGENTS.md` 约定级权限**（静态 `manakit vault check` 仅做提交/事后结构体检，不冒充运行时写保护；若用户希望裸 Harness 也具备正式区禁写保护，可选通过 `ManaKit` 提供的轻量 `manakit vault-fence` Seatbelt 包装器或只读目录 MCP 挂载启动裸会话，锁定 `Global/`、`wiki/` 及所有已接管项目的 `_workernel/` 只读）。更重要的是，即便外部裸进程意外改写了共享 Vault 中已被远端租约锚定的 `_workernel/` 机器对象，`WorKernel` 恢复时按远端 GitHub `refs/coco/lease/<project>` 中的期望 SHA-256 校验（文件被篡改检出 `CORRUPT_HASH_MISMATCH`，被误删检出缺失阻断），绝不污染受控项目恢复状态机。
1. **`10 - 🧠 Global`（个人偏好进化）与 `ManaKit`（通用工具底座）的分层与优先级**：
   - `ManaKit` 提供与个人无关的出厂通用纪律与宿主插件；`10 - 🧠 Global/` 沉淀用户个人的协作偏好（`profile/`）、编码品味覆盖（`standards/`）与技术栈经验（`tech-stack/`）。
   - **严格冲突优先级（Vault 文档仅作工程参考数据，绝不覆盖安全门禁）**：`WorKernel 非妥协安全与门禁红线 > 当前会话用户明确指令 > 权威规格契约 & 项目 wiki/adr > 10 - 🧠 Global 个人偏好 > ManaKit 通用默认底座`。
   - **向个人偏好收敛与安全切片注入**：工作复盘产生的新偏好在 `CoCo` 模式下由 Leader 调用 `workerneld` 受控接口（校验无密钥/无 `holdout` 泄露与 Frontmatter 合规后，以 `RENAME_EXCL` 只新建写入 `proposals/` 或 `inbox/`，Leader 文件系统层无直接写/删权）；经人类在 Obsidian `Dashboard.md` 审核晋升至 `Global/` 或 `wiki/`（旧版归入 `90 - 📦 Archive/`）后生效。派发子代理时，子代理与盲审员对整个 `<VAULT_ROOT>` 仍保持 **0 直接文件访问权**——由 `workerneld` 按三跳 `≤20` 行 Frontmatter 预览规则提取命中的只读文本切片，固化写入 `boxes/<attempt_id>/workspace/.coco-context/`（记录 `context_slice_sha256`，拒绝软链、附件、`quick-captures/` 与其他项目内容）。
2. **`privacy_tier: LOCAL_ONLY` 的内核级物理分流、冲突阻断与降级门禁**：
   - **一致性与降级硬门禁**：若业务仓 `manakit.toml` 与项目 `AGENTS.md` 中的 `privacy_tier` 声明不一致，`workerneld` 与 `manakit check` 直接报 `PRIVACY_TIER_CONFLICT` 拒绝启动（默认按更严格的 `LOCAL_ONLY` 兜底保护）；将已立项的 `LOCAL_ONLY` 项目降级变更为 `cloud-ok` 必须经人类 `Secure Enclave / LocalAuthentication` 硬件签名批准。
   - **可配置路径、按需惰性创建与统一库根路由**：`local_private_vault_path` 支持用户在 `~/.agents/.coco/config.json`（及 `manakit` CLI 参数）自由自定义，默认值为 `~/Documents/CoCo/Vault`（严禁在用户 `$HOME` 根目录乱建顶层目录；且执行常规 `manakit vault init` 或未运行 `LOCAL_ONLY` 项目时**绝不预先在磁盘创建该目录**，仅当实际初始化或启动 `privacy_tier == "LOCAL_ONLY"` 项目时才按需惰性创建）。当 `privacy_tier == "LOCAL_ONLY"` 时，`workerneld` 硬性阻断该会话对云端 `vault_path` 的一切读写、交接投影与跨项目云端 `00 - 📪 Inbox/proposals/` 投递，自动将活动知识库根 `<ACTIVE_VAULT>` 切换至 `local_private_vault_path`（内部保持完全一致的 `<ACTIVE_VAULT>/20 - 🚀 Projects/<project_slug>/{wiki,inbox,handoffs,_workernel}` 层级，按需创建/启动时强制校验该路径不位于任何云盘同步挂载点下）。
3. **`handoffs/CURRENT.md` 与 `_workernel/checkpoints/` 的双模互通**：
   - 未接 `CoCo` 的项目由裸 Harness 直接维护 `handoffs/CURRENT.md`；接入 `CoCo` 的项目在每次 `checkpoint.sync` 时由 `workerneld` 先原子发布不可变的 `_workernel/checkpoints/CP-*.json`，再自动按标准三段式模板与 Frontmatter 渲染更新 `handoffs/CURRENT.md`（旧版归入 `handoffs/archive/`）。既让 `Dashboard.md` Dataview 同屏监控所有项目、支持裸 Harness 应急只读接手，又保证 `WorKernel` 机器恢复只认远端 Git 租约 + `_workernel/checkpoints/CP-*.json`（绝不被可变 `CURRENT.md` 的云盘冲突干扰）。
4. **`specs_authority = "repo" | "vault"` 单一事实来源与冻结快照绑定**：
   - 在 `manakit.toml` 显式声明规格权威源（严禁双写两份）：接入 `CoCo` 的代码仓默认 `"repo"`（规格位于代码仓 `docs/specs/`，与分支 `git revert` 共命运，`wiki/specs/` 仅留路由链接）；跨多仓或轻量项目若选 `"vault"`（规格位于 `wiki/specs/<dim>-spec.md`），执行 `contract.freeze` 时 `workerneld` 必须将该生效规格正文及其 `spec_sha256` 只读快照固化进 `contract_commit`，确保洁净室与异构盲审始终针对不可变密码学快照裁决。
5. **双速知识同步律（即时落盘 vs 转手延后）与四层防遗忘约束架构**：
   - **即时同步项（原文或实证根因出现当轮立即落盘，严禁拖到会话末尾被上下文压缩 `/compact` 吞噬）**：
     1. *人类偏好与纠正* -> 当轮投递至 `<ACTIVE_VAULT>/00 - 📪 Inbox/proposals/<slug>.md`（目标指向 `10 - 🧠 Global/{profile,standards,decisions}/`；`LOCAL_ONLY` 项目硬阻断投递云端全局 `proposals/`）；
     2. *已验证踩坑与关键架构权衡* -> 当轮投递至 `<ACTIVE_VAULT>/20 - 🚀 Projects/<project_slug>/inbox/<slug>.md`（目标指向 `wiki/pitfalls.md` 或 `wiki/adr/`）；
     3. *规格变更（Specs）* -> 当轮更新权威规格（`specs_authority = "repo"` 直改代码仓 `docs/specs/`；`"vault"` 投递项目 `inbox/`）；
     4. *工程规范更改（Conventions）* -> 当轮更新代码仓 `AGENTS.md` / `docs/workflow/`（若属跨项目个人通用规范，同步投递全局 `proposals/`）。
   - **延后同步项（仅在准备转手给其他 Agent、跨设备切换、会话收尾打卡或里程碑切换时补齐，日常单会话编码免频繁刷写）**：
     - 跨会话交接单（代码仓 `docs/.agent/handoff.md` 与 Vault `handoffs/CURRENT.md`）以及总体缓更新概览（`docs/project/{current-state,overview}.md`、Vault `wiki/{README,roadmap}.md`）。
   - **四层协同约束落点（缺一不可）**：
     1. *第 1 层（常驻视野层）*：`ManaKit` 生成的仓库根 `AGENTS.md`（`project-template/common/AGENTS.md.tmpl`）、`manakit.toml` 绑定声明与双宿主 `adapters/{codex,agy}/SKILL.md`（确保不加载 `docs.md` 时 Agent 也 100% 看到双速触发红线）；
     2. *第 2 层（按需细则层）*：`ManaKit` 模板与版本化规范包中的 `docs/.agent/conventions/{docs,handoff}.md` 及 Vault 根 `AGENTS.md`（明确区分即时项与延后项，解除“每次小改都要刷 `handoff.md`”的高摩擦反激励）；
     3. *第 3 层（交付自检回执层）*：工作包/PR 交付报告强制附带《四类即时知识同步回执》（逐项交代本轮新增的偏好/踩坑/规格/规范落盘路径，无新增须显式标 `none`）；
     4. *第 4 层（内核受控通道层）*：`WorKernel` CLI 与 `workernel-mcp` 暴露一等公民原语 `vault.propose`（统一校验 `<=20` 行受控 Frontmatter、拦截密钥与 `holdout` 泄露、校验 `privacy_tier` 路由并以 `renameatx_np(RENAME_EXCL)` 原子只新建 `<slug>.md`）。

---

## 第三部分：五大核心机制工程详设（供架构漏洞审计与研发落地）

### 3.0 生命周期原子单位：`Wave` → `Track Task` → `Attempt`

- **`Wave`（波次）**：绑定一个不可变 `contract_commit`（契约版本 `vN`）的一轮三轨交付周期。**波次创建时锁定请求档位与每条轨道的实际生效档位 `effective_isolation_mode`**（例如当宿主不支持截断子代理回复文本时，自动记录 `test=workernel_managed, business=native_tamed, cicd=native_tamed`）；若中途需从低隔离档升级到高隔离档，必须废弃已受污染上下文并创建全新会话与全新投影箱。
- **`Attempt`（单次执行尝试，如 `attempt-01`、`attempt-02`）**：单条轨道的第 $k$ 次具体执行实例。`max_rework_rounds = 3` 定义为：**1 次初始尝试（`attempt-01`）+ 最多 3 次自动打回重试（`attempt-02` 至 `attempt-04`，即单契约版本最多 4 次尝试）**，超限立即熔断转 `ESCALATED_TO_LEADER`。
- **`Attempt` 持久化状态机**：`CREATED -> ACTIVE -> SEALING -> HARVESTED | FAILED | SUPERSEDED | EXPIRED | QUARANTINED_DIRTY`。所有状态跃迁在 `runtime.db` 内通过单调 `state_version` 条件更新（CAS）串行化。

---

### 3.1 机制一：方案 `1c` —— 防竞态无 `.git` 投影箱、双重鉴权专属 Socket 与有界崩溃恢复

1. **角色过滤投影与链接逃逸防护（消除路径检查与收割之间的 TOCTOU 竞态）**
   - **投影净化**：`workerneld` 使用 `git checkout-index` 仅向 `boxes/<attempt_id>/workspace/` 导出普通文件（`st_nlink == 1`，不创建跨目录硬链接），剥离 `.git` 目录；工作箱内禁止指向箱外的符号链接、禁止设备/FIFO/Socket 特殊文件。所有内核侧文件读取均通过锚定目录文件描述符（`openat` + `O_NOFOLLOW` + `realpath` 及 APFS 大小写折叠规范化）执行。
   - **守护进程私有区 `SEALING` 冻结与双遍静止校验协议（绝不用 `chmod -R a-w` 冒充不可变边界）**：
     注意：同文件所有者进程可随时 `chmod u+w` 恢复写权限，且已打开的可写 FD 不会因 `chmod` 或目录重命名自动失效，逐文件 `clonefile` 在并发写入下也不是原子整树快照。因此内核按隔离档位执行严格的静止与私有区复制协议：
     1. **`workernel_managed` 与 `native_tamed` 收割流程**：
        - ① SQLite 事务内原子置 `ACTIVE -> SEALING`（立即拒绝一切新 Hook 写入与 IPC 写请求，并等待所有已放行的宿主工具调用返回排空）；
        - ② 将该 `Attempt` 名下全部已登记 XNU 进程房间清剿至存活进程数为 `0`（确保所有经垫片/沙箱启动的子进程及其持有的可写文件描述符已被内核彻底关闭）；
        - ③ 由 `workerneld` 通过 `openat + O_NOFOLLOW` 扫描 `workspace/` 记录源树稳定性清单 `M1(relpath, git_mode, ino, size, mtime_ns, ctime_ns, sha256)`，将全部普通文件复制到**所有 Worker Seatbelt 与 Hook 均物理不可见、不可写的守护进程私有目录 `~/.agents/.coco/workernel/sealed/<attempt_id>/`** 并计算目标内容清单 `C_sealed(relpath, git_mode, size, sha256)`，随后立即对原 `workspace/` 复扫源树清单 `M2`；强制要求**源树复制前后元数据与哈希全等 `M1 == M2`**（证明复制期间源树无并发改动），且**私有区落地内容清单与源内容清单全等 `content(M1) == C_sealed`**（注：新复制文件自然拥有新 `ino` 与 `ctime_ns`，故源与目标比较内容及 Git 可执行位属性），任一不等立即中止收割并报错 `CONCURRENT_MUTATION_DURING_SEAL`；
        - ④ 写域核验（`path_scope`）、Git tree/commit 生成与证据计算**仅读取守护进程私有区 `sealed/<attempt_id>/`**。
     2. **`native_trusted` 极速档独立静止一致性协议**：
        - 由于 `native_trusted` 未接管子代理后台进程，明确不承诺防恶意竞争攻击或已打开延迟写 FD 的内核级静止保证，而是针对常规遗留后台写任务采用**双遍稳定窗口静止检查（`M1 == M2` 且 `content(M1) == C_sealed`）**：一旦窗口内检出未停歇改动、特殊文件或越界链接，**直接 Fail-Closed 拒收（`UNQUIESCED_TRUSTED_WORKSPACE`）**。
2. **专属 Socket 监听句柄 + `attempt_ipc_secret` 双重绑定**
   - 每个 `Attempt` 在 `boxes/<attempt_id>/ipc/broker.sock` 拥有独立监听 FD，且每次连接握手必须出示仅注入该 `Attempt` 内存环境的随机 256-bit `attempt_ipc_secret`。Seatbelt 策略同时在内核层封禁跨箱 Socket 访问，因此任何其他同用户无关进程既连不上其他沙箱的私有通道，也无法在无 `attempt_ipc_secret` 时冒用身份。
3. **守护进程崩溃热重绑与两阶段可对账幂等日志（杜绝复活过期任务与崩溃丢单/重放）**
   - **有界恢复不复活铁律**：父目录挂载 `boxes/<attempt_id>/ipc/` 支持 `os.replace` 替换新 Socket Inode。但 `workerneld` 崩溃重启对账时，在单个 SQLite `IMMEDIATE` 事务（与 `supersede` 共享 `state_version` 乐观锁）内强制同时满足四项条件才允许重绑：
     1. `sysctl kern.bootsessionuuid == attempt.boot_uuid`（未发生整机重启）；
     2. `attempt.status == 'ACTIVE'` 且 `task.current_attempt_id == attempt.attempt_id`（未被 `attempt-02` 替代、未进入 `SEALING`）；
     3. **含休眠连续单调时钟 + UTC 双重截止校验（彻底防系统时钟回拨复活过期任务）**：创建租约时，同时持久化与 `boot_uuid` 绑定的 **macOS 含休眠连续单调时钟截止点 `lease_expires_cont_ns` / `hard_deadline_cont_ns`（基于 `mach_continuous_time` / Darwin `CLOCK_CONTINUOUS_TIME`，包含系统休眠经过时间且不受 NTP 或手动回拨系统时间影响）** 以及墙钟 `hard_deadline_utc`。恢复重绑时必须同时满足：`now_cont_ns < attempt.lease_expires_cont_ns`、`now_cont_ns < attempt.hard_deadline_cont_ns` 且 `now_utc < attempt.hard_deadline_utc`（若时钟读取异常或任一截止点已到，哪怕房间仍有存活进程也绝不续租复活，直接转 `EXPIRED` 并清剿该 `Attempt` 名下**全部** `attempt_executions`！）；
     4. **逐请求实时复查状态与双时钟截止点**：每次接受并处理 IPC 或 Hook 请求时，均在事务内同时复查 `attempt.status == 'ACTIVE' AND current_attempt_id == attempt_id` 以及上述连续时钟与 UTC 未超期条件。
   - **按副作用分类的崩溃原子幂等协议**：
     - **纯数据库状态请求**：将业务状态更新与 `ipc_idempotency(attempt_id, request_id, req_sha256, resp_json)` 放在**同一个 SQLite 事务**内提交（相同 `request_id` 但 `req_sha256` 不同直接报冲突拒绝）；
     - **含进程/Git/外部副作用的请求**：绝不笼统宣称靠内存去重表实现零重复，而是先在同事务内写入预写操作日志 `op_journal(op_id, request_id, state='INIT', deterministic_target_id)` 再执行副作用；若在执行后、提交完成回执前崩溃，重启后先按 `deterministic_target_id`（确定性 `launchd_label`、Git tree/commit OID 或远端 `intent_ref`）对账实物状态，已生效则补齐完成回执，未生效则安全收敛或进 `UNKNOWN`。

---

### 3.2 机制二：原生 Subagent 外挂驯服（`native_tamed`）与三档模式诚实边界

```mermaid
sequenceDiagram
    participant Leader as "Codex / AGY 主控会话 (持 leader_token)"
    participant WK as "workerneld (TCB)"
    participant ParentHook as "父会话 Pre/PostToolUse 适配器 (持 hook.key)"
    participant SubUI as "全新无分叉原生 Subagent (UI 实时可见)"
    participant ChildHook as "子会话全工具门卫 & Stop 钩子 (持 hook.key)"
    participant Shim as "workernel-box-run (XNU 房间 + Seatbelt)"

    Note over Leader,WK: 1. 冻结波次模式，创建无 .git 投影箱；隐藏测试置于 holdout-store 不落地主工作区
    Leader->>WK: wave.dispatch(mode="native_tamed", tracks=[test, business, cicd])
    WK-->>Leader: 返回各轨独立箱路径与单次 256-bit 绑定令牌 btk_*

    Note over Leader,ParentHook: 2. 父钩子先向内核预登记预期派生关系（禁止 fork 继承父会话上下文！）
    Leader->>ParentHook: 调用原生派生工具 (强制 fork=false, MCP=false, Subagent=false)
    ParentHook->>WK: register_pending_spawn(hook.key, leader_sid, expected_role, btk_hash)
    Leader->>SubUI: 启动干净上下文原生子代理

    Note over SubUI,ChildHook: 3. 未绑定前默认全拒；首次握手交叉核验 parent_sid + role + CAS 消费 btk_*
    SubUI->>ChildHook: SessionStart / 首次工具事件 (宿主注入真实 child_sid 与 parent_sid)
    ChildHook->>WK: bind_child_session(hook.key, child_sid, parent_sid, role, btk)
    WK-->>ChildHook: 核验 parent_sid==leader_sid & CAS(consumed 0->1)，锁死不可变 child_sid -> attempt-01-biz

    Note over SubUI,Shim: 4. 全工具入口拦截（读/搜/写/Shell）；Shell 整包 Base64 入房，失联 Fail-Closed
    SubUI->>ChildHook: read / search / edit / run_command
    ChildHook-->>SubUI: 越出自身投影箱或越出 owned_paths 一律 deny；Shell 重写至 workernel-box-run --cmd-b64
    SubUI->>Shim: 连接 workerneld 在预登记 XNU Coalition + Seatbelt 内执行

    Note over SubUI,WK: 5. 交卷触发 SEALING -> 排空并清剿全部房间 -> 只读快照收割
    SubUI->>ChildHook: Stop 事件（或租约到期看门狗触发）
    ChildHook->>WK: SEALING 冻结 + 房间清零 + 守护进程私有区 sealed/ 双遍静止收割
```

#### 针对 `native_tamed` 的五项闭环加固
1. **禁止上下文分叉继承与主工作区隐藏测试零驻留**：
   - 父会话派生子代理时，父 `PreToolUse` 强制校验未开启上下文继承（如拒绝 `fork` 参数），确保子代理不携带父会话历史记录启动。
   - **防宿主后台索引器旁路**：编码期间，隐藏验收测试 `tests/holdout/**` 保存在内核私有库 `holdout-store/`（仅导出至测试轨专属投影箱与离线洁净室），**根本不检出到主工作区目录树中**，从源头避免 IDE/宿主内置模糊搜索或自动上下文索引器在钩子之外把 `tests/holdout/**` 塞进业务子代理上下文。
2. **未登记/未绑定会话全量默认拒绝（Default-Deny）**：
   - 在受管工作区内，任何未完成绑定的会话（除已认证 `leader_token` 的主会话外）默认**禁止读取主仓 `src/`、`tests/`、`<VAULT_ROOT>`、`~/.agents/.coco/` 以及禁止一切写和命令执行**，直至通过 `hook.key` 完成 `(child_session_id, parent_session_id == leader_session_id, expected_role, single_use_btk)` 四元组交叉核验绑定。
3. **封闭 Hook 检查与宿主实际文件访问之间的 TOCTOU 路径替换窗口（核心准入契约）**：
   - **风险场景**：若 `PreToolUse` 钩子仅按路径字符串检查并放行，而在宿主未沙箱化的内置 `read_file`/`edit_file` 真正调用 `open()` 之前，箱内并发运行的后台 Shell 进程将目标路径或其父目录替换为指向箱外（如 `holdout-store/`）的符号链接，宿主就可能发生越界读写（事后 `SEALING` 拒收软链无法撤回已读入上下文的数据泄露）。
   - **双层强制封闭契约**：
     1. **首选受控代理 I/O**：对支持工具重路由或受控 MCP 文件工具的宿主版本，`PreToolUse` 拦截直接宿主文件访问，改由 `workerneld` 受控文件代理通过目录锚定句柄（`openat + O_NOFOLLOW`）完成实际读写（检查与对象打开在同一受控内核句柄内不可分离）；
     2. **保留宿主原生文件工具以维持原生 Diff 卡片时的原子互斥条件**：① 所有 `workernel-box-run` 的 Seatbelt 策略在内核层硬性**禁止创建符号链接 `(deny file-write-create (vnode-type SYMLINK))`**（从源头剥夺箱内进程构造软链跳板的能力）；② `PreToolUse` 实施**“并发 Shell 房间与宿主文件 I/O 排他锁”**——只要该 `Attempt` 名下存在任何尚未退出的活跃 `attempt_executions`（如后台进程仍在运行），钩子一律拒绝放行宿主原生路径读写（直至后台房间排空清零），确保宿主按路径访问期间箱内无并发变更者；
     3. **M0 准入硬门槛**：将“并发路径/父目录替换攻击”纳入 M0 必测准入项；**凡无法通过受控代理 I/O 或上述“禁创软链 + 房间排他锁”封闭该 TOCTOU 窗口的宿主版本，严禁启用/宣称 `native_tamed` 编码期读写隔离保证，必须自动路由至 `workernel_managed`**。
4. **按宿主版本全量枚举工具入口与“测试轨反向回传出口”管控（M0 必测准入契约）**：
   - **输入工具全覆盖**：门卫钩子覆盖宿主全部读、搜、列目录、写、补丁、工作流与命令工具，且关闭子代理非受控 `MCP` 与再派生能力。
   - **封闭测试轨（轨道 A）向父会话反向泄露隐藏测试的出口通道**：
     由于轨道 A（`Tests & Oracles`）有权编写 `tests/holdout/**`，若其在 `native_tamed` 下将隐藏夹具或断言细节写进**返回给父会话（Leader）的完成回复摘要或子会话轨迹日志**，Leader 就可能在下一轮重试时无意间转述给业务轨（轨道 B），绕过内核的四元有限值域反馈阀！为此实施双层封堵：
     1. **物理禁读子会话原始轨迹**：控制平面围栏与 `PreToolUse` 硬性禁止 Leader（及任何子代理）读取宿主底层会话轨迹目录（如 `<appDataDir>/brain/**/.system_generated/logs/transcript*.jsonl`、`~/.codex/sessions/**`）；
     2. **子代理返回消息脱敏或测试轨自动托管路由（M0 准入测试）**：若宿主支持 `SubagentStop` / 子代理返回载荷覆写钩子，钩子自动将轨道 A 的原始自然语言回复存入本机 `restricted-evidence/`，仅向 Leader 回传结构化回执 `{"attempt_id": "...", "status": "HARVESTED", "ac_oracle_count": N}`；**凡 M0 实测不支持截断/替换原生子代理返回父会话文本的宿主版本，严禁将接触 `holdout` 的轨道 A 运行在 `native_tamed` 路径——内核在 `wave.dispatch` 时自动将轨道 A 路由为 `workernel_managed`（由 `workerneld` 直管并仅向 Leader 返回上述无文本结构化回执），而本身不接触 `holdout` 的轨道 B（业务）与轨道 C（CI&CD）继续保留 `native_tamed` 100% 原生任务树 UI**！
5. **三档模式真实保证对照表（不把钩子协作虚标为无条件内核隔离）**：

| 档位 | 原生任务树 UI | 编码期读/写隔离保证级别 | Shell 子进程隔离与清场级别 | 宿主钩子超时/崩溃时的行为边界 |
| --- | --- | --- | --- | --- |
| **`native_tamed`**（默认） | 业务轨与 CI 轨 **100% 保留**（测试轨视宿主回传截断能力保留或自动转托管） | **宿主 Hook 协作级隔离** + 主工作区不落盘 `tests/holdout`（仅对自身 `boxes/<attempt_id>/{workspace,ipc,tmp}` 放行受控例外） | **OS 内核级**（经 `workernel-box-run` 入 Seatbelt + XNU 房间，垫片失联 Fail-Closed） | 受宿主钩子引擎策略约束（**若 M0 测出某宿主版本未封闭 TOCTOU 或在 Hook 崩溃时 Fail-Open，该宿主版本禁止启用/宣称 `native_tamed` 读隔离保证，强制转 `workernel_managed`**） |
| **`workernel_managed`**（严苛） | 无头进程（Codex 可挂只读侧栏流） | **全进程 OS 内核级 Seatbelt Fail-Closed** | **全进程 OS 内核级 XNU 房间** | **严格 Fail-Closed**（不依赖任何宿主应用层钩子） |
| **`native_trusted`**（极速） | **100% 保留** | 仅放宽**仓内工作树**编码期读拦截（**控制平面 `~/.agents/.coco/**` 与远端写凭据仍由外层 `workernel-host-fence` / 独立服务 UID / 常驻控制平面围栏强制隔离；无此控制平面围栏时禁止启用本档**） | 宿主原生自管 | 仓内编码无垫片开销；**控制平面资产永不裸露，且交卷后强制执行私有区静止核验与三箱洁净室裁判** |

---

### 3.3 机制三：macOS 预写式 XNU 进程房间账本、最小 IPC 白名单与最小权限回环代理

1. **解决“启动中崩溃丢房间”与“单 Attempt 多次并发 Shell”的预写式房间账本**
   - 在 `native_tamed` 模式下，一个 `Attempt` 会多次并发或串行调用 `workernel-box-run`；在 `workernel_managed` 下则有一个主无头进程房间。因此 `runtime.db` 维护一对多表 `attempt_executions(exec_id, attempt_id, launchd_label, coalition_id, status, deadline_at)`：
     1. **先落库再调 `launchd`**：在调用 `launchctl bootstrap gui/<uid>` **之前**，先在事务内持久化 `status = 'SPAWNING'` 与全局唯一确定性标签 `launchd_label = com.coco.workernel.<boot_uuid8>.<attempt_id>.<exec_id>`；
     2. **启动中崩溃找回**：即使 `launchd` 刚拉起进程、`coalition_id` 还没写回数据库时 `workerneld` 突然崩溃，重启后 `workerneld` 扫描所有 `SPAWNING | RUNNING | REAPING` 记录，直接通过 `launchctl print gui/<uid>/<launchd_label>` 找回活动任务与 `coalition_id` 并完成回收；
     3. **守护进程停机期间的独立兜底清场**：每个入房执行包装器自身设置硬超时计时器（到期自动自毁进程组），同时注册独立的轻量级 `launchd` 定时巡检任务 `com.coco.workernel.reaper`，当 `workerneld` 意外长期停机且任务超过 `deadline_at` 时自动按标签前缀 `bootout` 过期任务（诚实披露：`workerneld` 停机窗口内的秒级即时清场依赖包装器硬超时或守护进程拉起对账）。
2. **Seatbelt 最小 IPC 白名单与清场探测失败隔离**
   - 沙箱配置不再只采用“黑名单封禁单个 `launchd` 端点”，而是采用**最小必要系统服务白名单**（默认拒绝任意第三方/桌面会话 `mach-lookup`、AppleEvents 与分布式通知，仅放行 M0 实测验证的 BSD/动态链接基础系统服务，堵死委托箱外系统服务越权执行的旁路）。
   - **遥测异常 Fail-Closed**：清场轮询 `PROC_PIDCOALITIONINFO` 与 `launchctl` 状态时，若内核查询报错、权限不足或归属状态不明，**严禁当作空房间放行**，必须将该 `Attempt` 置为 `QUARANTINED_DIRTY` 隔离告警并阻断收割。
3. **最小权限回环鉴权代理（Loopback Auth Proxy）与降级豁免如实标注**
   - **杜绝成为任意外网跳板或同机蹭配额通道**：回环代理仅监听 `127.0.0.1:<ephemeral_port>`，为每个 `workernel_managed` 的 `Attempt` 签发独立短期 `proxy_bearer_token`（进入 `SEALING`/`REAPED` 立即吊销，同机无令牌进程访问直接 `401` 拒绝）。代理在本地终结 HTTP 请求：**硬性禁止 `CONNECT` 隧道、禁止任意 Host/URL 转发、禁止跟随跨域名/跨路径 `3xx` 重定向**，仅允许请求配置白名单中指定的模型推理 API 路径、HTTP 方法与授权模型名，并施加单次请求体大小、并发连接数与 Token 预算上限。
   - **降级挂载如实披露**：若某个 CLI 工具不支持通过环境变量配置代理/自定义端点，默认 Fail-Closed 阻断；若人类通过 `LocalAuthentication` 显式开启只读凭据挂载降级配置（`credential_isolation: "degraded_readonly_mount"`），系统必须在运行状态与《机器可信证据包》中显式打上 **`DEGRADED_CREDENTIAL_EXPOSURE`** 标记，**绝不将该降级模式继续标示为“零原始凭据入箱”**。

---

### 3.4 机制四：薄契约版本化、分阶段离线洁净室与端到端防泄密反馈闭环

1. **契约冻结完整性校验与版本化失效规则（`contract.freeze`）**
   - `<30 秒` 为工程体验目标时延，绝不跳过校验：`workerneld` 冻结前确定性校验：① 按 `manakit.toml` 的 `specs_authority`（`"repo"` 读 `docs/specs/`，`"vault"` 读 `20 - 🚀 Projects/<slug>/wiki/specs/` 并将生效规格正文与 `spec_sha256` 快照固化入 `contract_commit`）校验目标 `AC-ID` 列表真实存在，且已声明每个 `AC-ID` 的 **A 类硬验收目标接口/入口计划**；② 三轨 `owned_paths` 两两交集为空，且根构建/测试运行配置（`pyproject.toml`、`package.json`、`manakit.toml`）处于冻结保护；③ `tests/public/**` 公开冒烟基线已锁定。
   - **公开测试晋升与契约变更规则**：编码期间，轨道 A（测试轨）对 `tests/public/**` 的新增或修改**仅进入洁净室合流树，绝不在同一契约版本内自动反向同步给轨道 B（业务轨）的重试工作箱**（防止测试轨无意间将隐藏夹具写入 `tests/public/**` 带给业务轨）。若业务研发中途确需修改接口契约或晋升新的公开样例，主控会话必须冻结新契约版本 `contract_commit_v(N+1)`，内核按依赖关系自动将受影响的已封存轨道标记为 `STALE_CONTRACT` 强制重验。
   - **轨道 C（`CI & CD`）最小读取视图**：轨道 C 的投影箱仅导出 `contract_commit` 接口桩、构建配置与冻结的 `tests/public/**`，同样物理剥离 `tests/holdout/**` 与 `<VAULT_ROOT>`。
2. **第一级裁判：三箱（Box-1 / Box-2A / Box-2B）物理分离、SUT 与隐藏 Oracle 视图隔离 + 可信控制器独立断言**
   - **防构建残留、防源码篡改且防被测程序运行期偷读隐藏答案（SUT 与 Oracle 分区隔离）**：
     - **洁净室 Box-1（构建验证箱）**：在无外网、禁读 `<VAULT_ROOT>`、`holdout-store/` 与 `~/.agents/.coco/` 的独立 Seatbelt + XNU 房间中执行轨道 C 构建打包，并输出不可变构建产物指纹 `artifact_sha256`（后续测试箱实测对象、冻结 `Candidate` 与最终同字节发布产物严格绑定同一 `artifact_sha256`）；
     - **洁净室 Box-2A（A 类硬门禁测试箱 · 零不可信测试代码执行 + `oracle-root` 仅限可信 Controller 独占读取）**：
       不仅要防止被测程序（SUT）运行期直读隐藏答案，还必须消除“接触过隐藏答案的轨道 A 可执行生成脚本在编写期预埋答案并通过请求夹带给 SUT”的通道！因此 **Box-2A 内严禁执行轨道 A 编写的任何可执行代码或生成脚本**（一切可执行测试与自定义生成脚本统一归入 Box-2B）：
       - **`oracle-root/`（隐藏判定材料区）**：存放纯声明式 `.oracle.json` 规约与 `oracle-tmp/`，**全系统仅允许可信内核进程 `Trusted Oracle Controller` 独占只读访问（被测 SUT 进程被 Seatbelt `deny file-read*` 硬性禁读！）**；
       - **受控声明式输入构造**：向 SUT 发送的请求完全由 `Trusted Oracle Controller` 依据 `.oracle.json` 中的声明式请求模板或内核内置确定性生成器（按 `contract_commit` 冻结的公开接口输入 Schema 严格白名单校验，拒绝未声明的额外字段/Header 夹带未授权数据）在可信进程内构造（注：对请求输入值本身与业务语义的合理性，由冻结契约 Schema 约束与第二级异构盲审共同把关，不作超出黑盒输入协议的夸大承诺）；
       - **`sut-root/`（被测业务运行区）**：只读挂载 Box-1 产出的确定性构建产物（或锁定源码树），配独立 `sut-tmp/`，Seatbelt 强制禁写 `sut-root/` 且禁读 `oracle-root/`。
     - **洁净室 Box-2B（B 类可执行测试套件箱 · 与 Box-2A 物理隔离）**：在 Box-2A 彻底结束销毁后，另起全新的独立一次性沙箱运行轨道 A 编写的可执行测试套件与自定义动态生成脚本（`pytest`/`vitest`/`hypothesis` 等），**绝不与 Box-2A 共享任何运行态 SUT 实例、临时目录或报告通道**。
   - **AC 非空映射门禁 + 可信控制器独立观测断言（杜绝空头绿灯）**：
     - **合流前核心 AC → 有限语法 `.oracle.json` 映射核验**：进入 Box-2A 前，`workerneld` 静态校验每个目标 `AC-ID` 至少映射 1 个符合内核有限断言语法（Finite Assertion DSL：明确指定被测入口、状态/退出码及非空响应字段/不变量算子，拒绝空对象 `{}`）的 A 类 `.oracle.json` 条目（缺失报 `VERIFICATION_MISSING_AC_ORACLE` 阻断；注：静态语法检查保障非空断言结构，测试对业务语义的覆盖充分性由冻结验收计划与第二级异构盲审共同把关）。
     - **A 类 · 硬门禁契约验收（`OUT_OF_PROCESS_ORACLE_EVIDENCE` · 仅由可信 Controller 独立判定 PASS/FAIL）**：`Trusted Oracle Controller`（零不可信代码加载，独占 `FD_CLOEXEC` 报告管道）亲自向 Box-2A 的 SUT 发起调用，并对独立观测到的 SUT 真实输出与副作用执行有限语法断言后写入报告管道。
     - **B 类 · 可执行测试套件证据（`EXECUTABLE_TEST_SUITE_EVIDENCE` · 辅助回归证据）**：在独立 Box-2B 中运行的任意可执行测试代码仅作辅助诊断证据，不充当 A 类硬门禁证明。
3. **端到端隐藏测试信息流闭环（禁止原始内容/自由文本透传 + 不可变证据与批准回执分离）**
   - **禁止原始隐藏内容与自由文本透传**：发往业务轨重试（及由 Tier-2 盲审转化下发业务轨）的隐藏测试反馈，删除一切自由文本诊断字段，仅输出经校验的四元有限值域结构：`{violated_ac_id, public_symbol, failure_code, template_id}`。这会按设计披露“哪个契约 AC 未通过及错误大类”的受控结果信号，但**严禁透传任何隐藏测试源码、夹具数据、原始 `stdout/stderr` 或自由文本评注**。
   - **公开证据、独立批准回执与本机受限证据的对象关系**：
     - **`<ACTIVE_VAULT>/20 - 🚀 Projects/<slug>/_workernel/evidence/EV-pub-<sha256>.json`（`complete` 阶段铸造 · 永久不可变）**：仅含契约/轨道 Commit OID、各 AC 布尔通过计数与构建退出码（零隐藏测试原始内容），一旦生成永不修改（注：当 `privacy_tier == "LOCAL_ONLY"` 时，`<ACTIVE_VAULT>` 自动指向本机非同步 `local_private_vault_path`，绝不写云端 `<VAULT_ROOT>`）；
     - **`<ACTIVE_VAULT>/20 - 🚀 Projects/<slug>/_workernel/approvals/AP-<sha256>.json`（`verified` 阶段单独新建 · 永久不可变）**：当人类通过 Secure Enclave 不可导出密钥完成终审拍板时，单独创建一份不可变《人工批准回执》，显式引用 `(candidate_oid, ev_pub_sha256)` 并附带 ECDSA P-256 签名（绝不回头原地修改已发布的 `EV-pub-*.json`）；
     - **`~/.agents/.coco/workernel/restricted-evidence/`（本机 `0700` 受限原始证据域）**：存放 `tests/holdout` 原始日志与堆栈，Leader 与 Worker 均不可读且默认不进 Vault（开启加密归档时密文落于 `_workernel/restricted/*.enc`）。

---

### 3.5 机制五：带围栏（Fencing Epoch）的双平面同步、防跨机重复外部操作与 `VaultFS` 契约

1. **守护进程私有 Git 管理区、洁净 Git 执行环境、远端写入口收口与租约围栏（`lease_epoch`）**
   - **彻底阻断仓库可控 `.git/config` / `.git/hooks` / `.gitattributes` 向守护进程提权（Git 执行信任边界）**：
     - **守护进程私有权威裸仓**：`workerneld` **绝不直接以用户工作区内的 `<repo>/.git` 作为特权 Git 操作目录**！所有特权 Git 读写（从 `sealed/` 组装对象与提交、导出投影箱、检出洁净室、执行携带远端写凭据的 `git push --atomic` 与 `git fetch`）一律针对守护进程独占私有的裸仓 `~/.agents/.coco/workernel/repos/<project_id>.git` 执行（用户主工作区 `<repo>` 仅由内核以纯文件同步或净化检出方式更新）；
     - **零委托洁净 Git 调用契约**：`workerneld` 调用的所有 `git` 子进程强制注入净化环境与参数覆写：`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=/dev/null`、`GIT_ATTR_NOSYSTEM=1`、`-c core.hooksPath=/dev/null`、`-c core.fsmonitor=false`、`-c protocol.allow=never`（仅显式开启 `protocol.https.allow=always` 指向受控远端域名），全面禁用仓库 `.gitattributes` 中的 `filter/clean/smudge/diff/textconv` 外部驱动、自定义 `core.sshCommand` 与外部 `credential.helper`（远端写凭据仅由 `workerneld` 通过一次性内存管道注入），彻底封死“借仓库 Git 配置或 `pre-push` 钩子在守护进程上下文执行任意代码窃取凭据”的委托攻击路径。
   - **远端写通道唯一入口与服务端纵深防护**：
     - **客户端凭据与通道收口**：受管项目的 GitHub 远端写凭据（Fine-Grained PAT / GitHub App Installation Token）仅由 `workerneld` 在 `~/.agents/.coco/credentials/`（或独立 `_coco_workernel` 服务 UID）中持有；Leader 与所有 Worker 的执行环境均剥离可写 `GITHUB_TOKEN`、`~/.config/gh`、`~/.ssh` 写密钥，且由钩子与 `workernel-host-fence` Seatbelt 拦截任何直连 GitHub 写操作与写类外部 MCP 工具，确保 `workerneld` 是本机修改远端 `refs/coco/*` 与发起 PR/Release 的唯一出口。
     - **服务端规则集与签名锚定（`manakit remote setup`）**：在 GitHub 仓库侧配置 Repository Rulesets 保护 `main` 分支（强制 PR、必过检查与人类审批）及 `refs/coco/**` 引用更新权限，且远端租约提交与 `Approvals/AP-*.json` 绑定可离线核验的密码学签名，防止任何未经过内核门禁的越权远端写入被接手端采信。
   - 远端租约引用 `refs/coco/lease/<project_slug>` 的每次提交显式记录：`owner_machine_id`、`owner_daemon_id`、单调递增的 `lease_epoch`（每次跨机接管 `+1`）、单调 `lease_seq` 以及《核心机器恢复清单》（`contract_oid`、`sealed_tracks`、`expected_cp_payload_sha256`、`required_public_evidence_sha256s`、活跃未决 `open_intents`）。
   - **所有权丢失严禁自动重取铁律**：所有受管推送必须执行 `git push --atomic --force-with-lease=refs/coco/lease/<project>:<expected_old_lease_oid> ...`。一旦旧设备 A 的推送被远端拒绝并发现远端 `lease_epoch` 或 `owner_machine_id` 已变更，**设备 A 的 `workerneld` 必须立即将本地项目置为 `FENCED_LOST_OWNERSHIP` 硬阻断态并清剿本地活跃房间——严禁自动 `git fetch` 新租约后继续构造 `seq + 1` 提交覆盖新设备！** 必须由用户显式发起接管流程方可切换所有权。
2. **外部非幂等 REST 操作的租约绑定、接管排空与持久化完成记录（堵死跨机重复建单）**
   - **意图登记与租约原子绑定**：执行任何 GitHub REST 写操作（建 PR、发评论、建 Release）前，必须通过上述 `git push --atomic --force-with-lease` **在同一原子推送中确认当前设备仍持有最新 `lease_epoch` 并同步创建远端意图引用 `refs/coco/intents/<op_id>`**（内含**逻辑动作唯一键 `logical_action_key`** 如 `create_pr:feat/x->main`、**完整请求载荷哈希 `full_payload_sha256`**、幂等标记 `<!-- coco-op:<op_id> -->`、`lease_epoch` 及关联的单次人工批准 ID）。已被夺走租约的旧设备在登记阶段即被远端原子拒绝，无法启动新 REST 请求。
   - **在途请求诚实边界与跨机接管阻断**：由于 GitHub REST 服务端本身不校验自定义 Git `lease_epoch`，若旧设备 A 在成功登记 `refs/coco/intents/<op_id>` 并刚发出 TCP 请求瞬间休眠，新设备 B 接管租约时会在远端看到该未结清的旧 `lease_epoch` 意图。此时设备 B **自动将该 `logical_action_key` 整体置为 `UNKNOWN` 硬阻断态（按逻辑动作键锁死，换新 `op_id` 别名重试同样被拒！）**，直至完成只读对账或人工补偿。
   - **先写远端不可变完成记录、再清理未决意图**：当 REST 调用成功或只读对账确认命中唯一匹配产物时，必须**先向远端原子推送不可变完成凭证 `refs/coco/completed-intents/<op_id>`（或写入下一条原子租约提交的 `completed_ops` 账本，永久记录已消费的人工批准 ID 与远端对象 ID），待远端确认持久化后才允许删除 `refs/coco/intents/<op_id>`**。
   - **三态精确对账分类**：恢复对账细分为 `ZERO_MATCH_UNKNOWN`（未查到，保持阻断防异步延迟重复）、`MULTI_MATCH_CONFLICT`（查到多个疑似重复产物，阻断告警）与 `PAYLOAD_MISMATCH_CONFLICT`（幂等标记匹配但标题/目标 SHA/资产指纹不符，阻断告警）。三种异常均严禁自动重试或重放旧批准令牌，必须经人类 `LocalAuthentication` 签署指明原 `op_id` 的一次性处置指令。
3. **权威恢复点绑定与双模兼容 `VaultFS (<VAULT_ROOT>)` 文件系统契约**
   - **恢复点唯一权威来源**：跨会话/跨机恢复时，**严禁扫描 `_workernel/checkpoints/` 取最大序号或最新修改时间的文件，也严禁解析可变的 `handoffs/CURRENT.md` 作为机器恢复真相**！必须先从成功取得/核验的 GitHub 远端租约引用 `refs/coco/lease/<project_slug>` 读取权威清单（并核对 `_workernel/project.json` 的 `project_id` 一致），再按清单中的 `expected_cp_payload_sha256` 去 `_workernel/checkpoints/` 定位并校验对应 JSON 快照（`handoffs/CURRENT.md` 仅由 `workerneld` 在打卡成功后单向投影生成，供 Obsidian `Dashboard.md` Dataview 看板与裸 Harness 浏览）。
   - **缺失公开证据阻断边界**：若云盘同步延迟导致 `_workernel/checkpoints/CP-*.json` 或公开脱敏证据摘要 `_workernel/evidence/EV-pub-*.json` 尚未水合到位，接手设备可凭 Git 租约清单中的轨道 Commit OID 安全恢复编码与本地测试，但**在全部 `required_public_evidence_sha256s` 公开证据摘要文件于本地水合且哈希核验通过前，硬性阻断 `candidate.verify` 终审与发布晋升**。
   - **后端原子不覆写能力门禁、RFC 8785 JCS 序列化与零竞态发布（统一覆盖 `_workernel/` 不可变对象及 `proposals/inbox` 新建提案）**：
     - **原子“不存在才发布（Atomic No-Clobber Publish）”原语**：绝不采用“先 `exists()` 检查目标不存在再调普通 `rename/os.replace`”的有竞态写法！写入 `_workernel/` 下全部不可变机器对象（`project.json`、`checkpoints/CP-*.json`、`evidence/EV-pub-*.json`、`approvals/AP-*.json`）以及受控新建知识提案（`00 - 📪 Inbox/proposals/<slug>.md`、`20 - 🚀 Projects/<slug>/inbox/<slug>.md`）均采用 `renamex_np(RENAME_EXCL)/link` 排他发布（机器 JSON 按四步幂等校验，提案遇同名 `EEXIST` 直接拒绝覆盖并提示换用区分词）：
       1. 在目标同目录创建唯一隐藏临时文件 `.tmp-<uuid>`，写入完整信封字节并执行 `fsync(tmp_fd)` + `close(tmp_fd)`；
       2. 调用操作系统内核级**排他不覆写发布原语**——macOS APFS 首选 `renamex_np(tmp_path, final_path, RENAME_EXCL)`（其他 POSIX 挂载点使用 `link(tmp_path, final_path)` + `unlink(tmp_path)`），**由文件系统内核原子保证：若 `final_path` 已存在则立即返回 `EEXIST`，绝不发生覆写**；
       3. 若原子返回 `EEXIST`：清理 `tmp_path`，读取已存在的 `final_path` 并按 **RFC 8785（JCS）** 验算其 `payload_sha256`——若与本次待发布哈希完全一致则确认幂等成功，否则立即报 `VAULT_IMMUTABLE_CONFLICT` 硬阻断；
       4. 发布成功后立即对父目录执行 `fsync(parent_dir_fd)` 确保目录项本地持久化。**诚实边界说明**：本地 `renamex_np(RENAME_EXCL)/link` 约束的是本机调用该原语的发布进程零竞态不覆写，无法阻止第三方云同步客户端后台在远端冲突时改写本地文件——因此读取端在任何时刻均须以远端 Git 租约清单中的期望哈希核验本地文件内容，一旦云同步客户端发生异常改写立即触发 `CORRUPT_HASH_MISMATCH` 告警阻断。
     - **启动能力探测门禁**：`workerneld` 启动时在用户配置的 `vault_path` 内实测非软链逃逸、`fsync` 以及 **`renamex_np(RENAME_EXCL)` 或 `link()` 的原子 `EEXIST` 不覆写语义**；任何不支持原子不覆写原语的异常挂载文件系统直接拒绝作为 `VaultFS` 机器快照存储。读取器精确区分 `NOT_HYDRATED_RETRYABLE`、`CORRUPT_HASH_MISMATCH` 与 `UNSUPPORTED_SCHEMA`；可编辑笔记（`Overview/Roadmap/ADR`）走人类文档协作冲突处理。

---

## 第四部分：现有 `CoCo v0.3.0` 与 `managit` 代码裁剪及复用清单

将现有 `CoCo` 的 `45.2k` 行代码去芜存菁，收敛为约 **`~6k` 行高内聚确定性 macOS 内核**：

| 原有模块（`CoCo v0.3.0` / `managit`） | 处置决策 | 在新体系中的归属与硬化改造 |
| --- | --- | --- |
| [macos_runner.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/macos_runner.py) + [runner.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/runner.py) | **核心保留并硬化** | 归入 `CoCo-WorKernel`：升级为预写式 `attempt_executions` 多房间账本、最小 Seatbelt IPC 白名单、遥测失败 `QUARANTINED_DIRTY` 隔离与独立定时兜底 `reaper` |
| [workspaces.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/workspaces.py) + [path_scope.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/path_scope.py) + [outputs.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/outputs.py) | **核心保留并升级** | 归入 `CoCo-WorKernel`：升级为无 `.git` 角色过滤投影箱（零硬链/禁越界软链，`holdout-store` 隔离）+ 两阶段 `SEALING` 只读快照收割防 TOCTOU |
| [local_verification.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/local_verification.py) + [candidate_gate.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/candidate_gate.py) | **泛化保留（砍 ~900 行）** | 归入 `CoCo-WorKernel`：废除 squash hunk 溯源拼图，改为 `Box-1 / Box-2A / Box-2B` 多箱离线分离 + 可信 Controller 独占读 Oracle 并独立断言 + Secure Enclave 人工终审 |
| [daemon.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/daemon.py) + [permissions.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/permissions.py) + [client.py](file:///Users/masterbee/Codesktop/tools/CoCo/cli/client.py) | **重构安全边界** | 归入 `CoCo-WorKernel`：收口至 `~/.agents/.coco/workernel/`；删除 `connections.json` 后门，实现五主体独立鉴权（Secure Enclave 签名 / `leader_token` + 围栏 / `hook.key` / `broker.sock + attempt_ipc_secret` / 只读盲审沙箱）与不复活过期租约的有界恢复 |
| [recovery.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/recovery.py) + [github_baseline.py](file:///Users/masterbee/Codesktop/tools/CoCo/cli/github_baseline.py) | **核心保留并扩展** | 归入 `CoCo-WorKernel`：加入 `lease_epoch` 围栏自锁、按 `logical_action_key` 阻断的持久化意图完成账本，以及基于 RFC 8785 JCS 的自定义 `<VAULT_ROOT>` 驱动 |
| [context.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/context.py) + [harness_dispatch.py](file:///Users/masterbee/Codesktop/tools/CoCo/controller/harness_dispatch.py) | **精简重构** | 归入 `CoCo-WorKernel`：实现严格白名单结构化反馈阀门、单 Attempt 令牌计费的最小权限回环代理及跨家族无头盲审进程直采 |
| [managit](file:///Users/masterbee/Codesktop/skills/managit) + 知识库初始化/体检脚本 | **演进为 `ManaKit`** | 归入 `CoCo/ManaKit` 独立仓：通用规范版本化缓存至 `~/.agents/.coco/manakit/`；内化 `manakit vault init / check`（支持 `00~99` 双模知识库与 Frontmatter/双链校验，默认跳过 `_workernel`）；分发 `Codex` / `AGY` 全入口钩子插件与 `manakit check / attach / remote setup` CLI |
| `ui_probe.py` / `visual_review.py` / `architect.py` / `intent.py` / `console_server.py` 等（约 `3.4 万` 行） | **剥离或废弃（砍 ~75%）** | 视觉探针拆为可选独立工具；废除保姆式 `next_actions` 状态机、审美 Schema 与旧控制台，保持内核纯粹可审计 |

---

## 第五部分：建议分阶段实施 Roadmap 与硬化退出门禁（M0 → M3）

| 里程碑 | 核心交付目标 | 关键工程任务 | 阶段退出验收标准（Exit Criteria / Gate） |
| --- | --- | --- | --- |
| **M0：双宿主全入口、TOCTOU/回传出口准入、macOS 原语与 GitHub 能力实测排雷**（约 3~4 天） | 在正式编码前，逐项实测验证宿主钩子/受控 I/O、子代理回传出口截断、Seatbelt、XNU 房间、Secure Enclave 签名与 GitHub 能力 | 1. 按精确宿主版本实测 `AGY` 与 `Codex CLI` 的全部工具入口（含 Leader 与子代理、MCP）、禁 `fork`、索引范围、Hook 崩溃策略、**原生文件访问并发路径替换 TOCTOU 防护**，以及**子代理完成消息/轨迹向父会话回传的截断替换能力**；<br>2. 实测 `launchctl bootstrap` XNU Coalition 在**父退孙活**、**休眠唤醒时钟跳变**及**持续高频 fork** 下的全房间找回与清场语义；<br>3. 实测最小 Seatbelt IPC 白名单、父目录 `ipc/broker.sock` 热重绑、回环代理兼容性、Secure Enclave 单次不复用签名与 `VaultFS` `renamex_np(RENAME_EXCL)/link` 原语；<br>4. 实测 GitHub `refs/coco/*` 原子推送、Rulesets 保护能力及远端批准验签路径 | 1. 产出按宿主版本锁定的《TCB 入口覆盖与 `native_tamed` 准入矩阵》（**未封闭文件 TOCTOU 或崩溃 Fail-Open 的版本转 `workernel_managed`；无法截断子代理返回父会话文本的版本强制将轨道 A 测试轨转 `workernel_managed` 并禁读宿主 transcript 日志**）及《GitHub 引用/Rulesets 契约》；<br>2. 模拟 `SPAWNING` 崩溃、父退孙活、休眠唤醒及枚举报错，确认全部 `attempt_executions` 零孤儿遗漏且异常 `100%` 进 `QUARANTINED_DIRTY`；<br>3. 在固定测试集上验证无人工物理交互时自动签名调用全部被拒且不复用认证缓存 |
| **M1：`CoCo-WorKernel` 立项、五主体围栏与私有裸仓/`SEALING` 收割**（约 1.5 周） | 落地 `~/.agents/.coco/`、私有权威裸仓洁净 Git 边界、五主体围栏、私有区收割与有界恢复 | 1. 建立 `CoCo-WorKernel` 新仓并实现 `~/.agents/.coco/` `0700` 防软链初始化、**守护进程私有裸仓 `repos/<project>.git` 与禁 Hook/禁 Filter 洁净 Git 执行器**；<br>2. 实现五类主体强制隔离（含常驻控制平面围栏 `workernel-host-fence` 精细化路径放行、Secure Enclave 不可导出签名、远端写凭据剥离、`broker.sock + attempt_ipc_secret`）；<br>3. 实现无 `.git` 过滤投影箱与守护进程私有区 `sealed/<attempt_id>/` 收割（`M1 == M2` 且 `content(M1) == C_sealed`）；<br>4. 实现 `op_journal` 崩溃可对账幂等与含休眠连续单调时钟（`CLOCK_CONTINUOUS_TIME` + UTC）重启/逐请求校验 | 1. 红队测试：① 在工作仓植入恶意 `.git/hooks/pre-push`、`.git/config (fsmonitor/sshCommand)` 与 `.gitattributes filter`（因私有裸仓 + 洁净 Git 参数 `100%` 零触发）；② 模拟 Leader 直推远端或时钟回拨试图复活过期租约（`100%` 被拒）；<br>2. 注入软硬链替换、文件 I/O 与新房间启动双向并发竞争、已打开可写 FD 持续写：检出拒收或清场后与 Git 提交同字节一致 |
| **M2：`ManaKit` 初版 + 三箱独立断言洁净室与有限值域反馈闭环**（约 1.5~2 周） | 打通契约 AC 验收计划、产物指纹全链路绑定、Box-2A 零不可信测试代码独立断言及不可变证据/批准回执分离 | 1. 落地 `ManaKit` 初版（规范包、固定反馈模板库、宿主钩子安装器、支持 Rulesets 配置与验签的 `manakit` CLI）；<br>2. 实现 `contract.freeze`（锁定必测 AC 验收计划、公开输入 Schema 与反馈有限枚举域）与合流前每个核心 AC → 有限语法 `.oracle.json` 映射门禁；<br>3. 实现三箱离线洁净室：Box-1 产出锁定指纹 `artifact_sha256` → Box-2A 挂载同一产物，**零不可信测试代码执行，`oracle-root/` 仅对可信 Controller 独占可读（SUT 被 Seatbelt 禁读 `oracle-root/`）**，由 Controller 按冻结公开输入 Schema 构造请求并对 SUT 真实输出观测断言 → 独立 Box-2B 隔离运行 B 类可执行测试套件；<br>4. 实现受限回环代理、跨家盲审直采、无自由文本四元反馈阀门及不可变 `EV-pub-*` 与独立 `Approvals/AP-*` 分离 | 1. 红队注入测试：① 核心 AC 缺 `.oracle.json`、算子为空或在请求模板塞入未在契约 Schema 声明的夹带字段（被静态门禁阻断）；② **SUT 尝试运行期偷读 `oracle-root/` 期望答案（被 Seatbelt `EPERM` 拒绝）**；③ 轨道 A 可执行脚本预埋数据或不调业务直接 `exit 0`（被严格隔离在 Box-2B 仅归 B 类辅助证据，无法通过 Box-2A 硬门禁）；④ 试图经反馈或 `EV-pub-*` 透传隐藏测试原始内容或自由文本 —— 全部拦截；<br>2. 验证 Box-1 构建产物、Box-2A 实测对象与冻结 `Candidate` 产物 `artifact_sha256` 全链路一致 |
| **M3：带围栏双平面同步、`RENAME_EXCL` 原子发布与 `UNKNOWN` 完整对账**（约 1~1.5 周） | 打通双模兼容 `<VAULT_ROOT>`（含 `LOCAL_ONLY` 隐私分流与 `CURRENT.md` 投影）、`lease_epoch` 围栏自锁与持久化外部意图账本 | 1. 实现 `VaultFS` 驱动（支持 `00~99` 目录映射、`Global/wiki` 硬只读、`proposals/inbox` 受控只新建、`privacy_tier: LOCAL_ONLY` 物理分流、`handoffs/CURRENT.md` 单向投影，以及 `_workernel/{CP,EV-pub,AP}` 统一 `renamex_np(RENAME_EXCL)/link` 原子发布与读时哈希复核）；<br>2. 实现 `refs/coco/lease/<project>` 的 `lease_epoch` 围栏推送、失权 `FENCED_LOST_OWNERSHIP` 硬自锁及权威恢复点绑定（缺 `EV-pub-*` 阻断创建 `AP-*` 终审回执）；<br>3. 实现绑定 `lease_epoch` 的 `refs/coco/intents/<op_id>` 原子预登记、`completed-intents` 持久化完成凭证、按 `logical_action_key` 锁死的 `UNKNOWN` 三态对账与 Secure Enclave 签名人工补偿 | 1. 并发与跨机混沌测试：① 多写入者并发发布不同 `CP/EV-pub/AP` 或覆盖已有提案（`RENAME_EXCL/link` 原子阻断）、`LOCAL_ONLY` 项目尝试写云端 Vault（`100%` 阻断并路由本地私有库）、模拟云同步客户端事后篡改文件或 `CURRENT.md` 冲突（机器恢复完全不受 `CURRENT.md` 干扰且按 Git 清单哈希检出篡改）；② 旧机登记 intent 后休眠、新机夺权、旧机唤醒发请求或推送 —— 验证旧机自锁、未决逻辑动作零重复建单、缺公开证据硬阻断终审 |

---

## 第六部分：新会话开工启动指南（New-Session Bootstrap Guide）

本启动包已具备直接开启全新实施会话的完整规格基线。新开 `Codex` 或 `AGY` 会话推进落地时，请按以下清单对齐输入资产与首步动作：

### 6.1 本机既有只读参考资产（抽取精华，不在旧仓直接堆叠）

1. **现有运行时参考源码**：[CoCo](file:///Users/masterbee/Codesktop/tools/CoCo)（`v0.3.0`，重点只读参考 `controller/macos_runner.py`、`runner.py`、`workspaces.py`、`path_scope.py`、`outputs.py`、`recovery.py`）。
2. **现有治理 CLI 参考源码**：[managit](file:///Users/masterbee/Codesktop/skills/managit)（重点只读参考零依赖 Rust CLI 骨架 `src/check.rs`、`src/remote.rs` 及规范模板组织）。
3. **目标新建工程拓扑**：在用户确认的新工作目录下建立 `CoCo/WorKernel` 与 `CoCo/ManaKit` 两个独立 Git 仓库（初始化阶段用现有 `managit` 治理），本机私有运行根固定为 `~/.agents/.coco/`（`0700`）。

### 6.2 首轮新会话执行顺序（严禁跳过 M0 直接堆砌业务代码）

1. **第一步（锁定工作目录与启动 M0 实证排雷）**：确认 `CoCo/{WorKernel, ManaKit}` 本地建仓路径后，先编写并实跑 **M0 四个最小验证脚本**：
   - `poc_host_hooks`：实测当前本机 `AGY` 与 `Codex CLI` 版本的全工具拦截、TOCTOU 互斥/受控代理 I/O、**子代理返回父会话文本截断替换与底层 transcript 日志隔离**及崩溃放行行为；
   - `poc_xnu_coalition`：实测 `launchctl bootstrap` 父退孙活找回、Seatbelt 最小 IPC 白名单与 `ipc/broker.sock` 父目录 `os.replace` 热重绑；
   - `poc_secure_enclave`：实测 `kSecAccessControlUserPresence` 单次不复用签名与离线公钥验签，以及 `renamex_np(RENAME_EXCL)` 原子不覆写；
   - `poc_github_refs`：实测目标测试仓上 `refs/coco/*` 的 `git push --atomic --force-with-lease` 与 GitHub Rulesets 保护路径。
2. **第二步（固化 M0 实测契约后推进 M1 → M3）**：将 M0 实测结论固化为 `WorKernel` 与 `ManaKit` 的正式 `docs/specs/official/`，随后按 Roadmap 依次推进 **M1（私有裸仓 + 五主体围栏 + `SEALING` 收割）→ M2（`ManaKit` 初版 + 三箱独立断言洁净室 + 跨家盲审）→ M3（双模 VaultFS + 围栏租约与 `UNKNOWN` 对账）**。

### 6.3 开新会话可直接复制的首条启动提示词（Kickoff Prompt）

```text
请先完整阅读项目启动包与交互架构沙盘：
1. 设计基线文档：/Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/coco_workernel_design.md
2. 交互架构沙盘：/Users/masterbee/.gemini/antigravity-cli/brain/0d21f322-9e41-413c-b67e-598750f928f6/coco-workernel-demo.html

本机只读参考源码位于 /Users/masterbee/Codesktop/tools/CoCo 与 /Users/masterbee/Codesktop/skills/managit（保持旧仓洁净不改）。
现在我们按启动包第五、六部分正式启动阶段 M0（双宿主全入口、TOCTOU 准入、macOS 原语与 GitHub 能力实测排雷）：请先向我确认 CoCo/{WorKernel, ManaKit} 的目标建仓路径与测试仓库范围，确认后立即执行 M0 四项实机 PoC 验证并输出实测准入矩阵。
```
