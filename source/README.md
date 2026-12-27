# P2A M8.2 / 0.8.4 · 本地 Skill 管理器与 Codex 插件

需要按目录、Skill 和日期核对返回内容的上下文负担时，见 [插件专项监测](docs/M8.2-插件专项监测.md)。采集和 MCP 查询分别授权，默认均关闭。

需要统计选定会话的 Token 或查看目录运行诊断时，见 [M8.1 统一监测](docs/M8.1-统一监测.md)。监测默认关闭，Skill 目录可独立运行。

日常调度使用 Codex 本地插件或直接 MCP 连接。Windows 安装、显式绑定和停用步骤见 [M5.1 Codex 安装、配置与卸载](docs/M5.1-Codex安装配置与卸载.md)。

在 Windows 上解压到可写目录，进入 `source` 后双击 **启动Skill管理器.cmd**。命令行入口为 `python -X utf8 -I -S main.py manager`。管理器使用本机 Python、SQLite 和中文控制台。

若插件绑定了独立管理库，请在 `source` 目录下用同一个 `--store` 打开管理器。将示例路径替换为已有 `manager.sqlite3` 所在的目录。

```powershell
python -X utf8 -I -S main.py manager --store "D:\P2A-data\manager"
```

启动后核对控制台顶部的「数据目录」。双击启动脚本默认使用 `source/runtime/manager`。菜单中的「已启用」只表示登记状态。要核对动态准入及作用域，按下方[调度目录说明](#稳定-id-与动态调度目录)使用同一管理目录执行 `catalog status`。撤回准入后，登记仍可显示「已启用」，已有原生入口也会保留。

## 从导入到 Codex 使用

1. 导入一个含 `SKILL.md` 的本地文件夹。首次体验可选源码里的 `examples/skills/p2a-receipt`，它是一份无需额外工具的收货回执指令。要测试附属文件，再选 `examples/skills/p2a-stock-note`，它引用了包内的 Markdown 格式说明。两者均无脚本。导入时直接回车仍会选择 M1 的加法示例。
2. 用 **3 详情** 查看元数据、正文、原始目录和资源清单，再用 **4 启用**。**9 搜索** 按名称或描述筛选。源文件改变后，用 **10 检查与刷新** 预览差异，核对并确认更新。登记快照和已安装的项目副本分别管理。
3. 用 **11 选择项目** 输入已登记项目的编号，或输入目录直接登记并切换。当前项目会保存在管理库。选中一个已启用的 Skill，用 **12 安装** 核对目标路径、文件清单和摘要，再输入“是”。目标为该项目的 `.agents/skills/<名称>/`。已有同名路径会阻止安装。
4. 从该项目打开新的 Codex 会话，选择 `$p2a-receipt`，输入「品名茶盏，共 23 只，破损 4 只，请按 Skill 格式给出回执」。预期为「榆纹·玖｜茶盏｜完好=19只｜破损=4只」。第二个示例可用「请使用 `$p2a-stock-note`。茶叶期初 12 盒，已发 5 盒，生成交接记录」核对包内引用；其完整格式依赖该会话有权读取参考文件。
5. 用 **14 卸载** 核对路径与归属并确认撤销所选副本。如果有外部修改，界面会列出保留的文件。保留的 `SKILL.md` 仍可能被 Codex 发现。可在新会话中复核撤销效果。

Codex 扫描当前工作目录到仓库根目录之间的项目级 `.agents/skills`。P2A 的启禁状态和 Codex 会话的发现状态分别记录；打开 P2A 的 Mock 测试不会发起 Codex 调用。[OpenAI 官方 Skill 文档](https://developers.openai.com/codex/skills/)

## 管理多个项目

**15 项目管理**列出已登记项目及其目录状态，可查看每个项目的受管 Skill、登记目录或移出列表。移出时保留项目文件和受管安装记录。**13 安装记录**仍可查看所有项目的副本，**3 详情**显示当前 Skill 安装到了哪些项目。历史安装记录中的项目会自动出现在列表中。

主菜单分别显示 P2A 启禁状态与当前项目的实际安装状态。P2A 禁用后停止新的 Mock 调用和安装。已安装的 Codex 副本仍可在 **14 卸载**中核对和撤销。

## 更新已安装的 Skill

1. 选中 Skill，用 **10 检查来源更新**查看源文件清单和变更。输入“是”更新 P2A 登记快照。
2. 用 **11 选择项目**切换到目标项目。主菜单显示副本与登记快照一致、有可用更新、被外部修改、文件缺失或状态无法确认。
3. 用 **16 更新项目副本**查看指定项目内将新增、修改和移除的文件。输入“是”才应用更新。其他项目可分别预览和确认。

发现文件被修改、缺失或归属无法确认时，更新会停止并报告原因。预览后如果来源或安装状态变化，需要重新预览。请根据提示核对目标目录。更新沿用原始文件字节。

## 稳定 ID 与动态调度目录

每次登记获得一个稳定的 `skill_id`。不同目录的同名 Skill 可以分别登记，来源标签默认使用源目录名。确认刷新内容后，ID 保持不变。控制台按编号选择具体登记，命令行及 MCP 优先使用返回的完整 ID。同名登记仍无法安装到同一个项目目标目录。

调度目录以管理库中的 Skill 登记快照为来源。每个 Skill 需单独确认分类和作用域，启用时才可被检索。M4 已纳入但没有作用域的记录仍保留，重新确认作用域后才出现在查询结果中。排除规则见 [M4 调度排除清单](M4-调度排除清单.md)。

以下命令使用同一个已有管理目录。先用 `status` 核对登记与调度资格，再按需选择单个 Skill。用 `hold` 可以撤回调度资格并从索引中移除。

```powershell
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" status
$skillId = Read-Host "粘贴 status 输出中的 Skill ID"
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" admit $skillId --category 收货 --global
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" admit $skillId --category 收货 --project "D:\Projects\Warehouse"
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" hold $skillId
```

以上三条操作分别示范共享、切换为项目专属、撤回调度资格，按实际需要选择。旧名称调用仅匹配当前可见且唯一的条目。出现歧义时，MCP 返回可见候选的 ID 和来源。`sk-` 加 32 位十六进制字符属于 ID 格式，同形名称须使用该条目实际分配的 ID。

## 创建和维护能力档案

先用 `profile-evidence` 读取已确认的正文和所选参考。参考参数可重复，路径来自登记附件清单。根据核对过的内容手工编写 UTF-8 JSON。可用字段为 `summary`、`scope`、`expected_output`（文本），以及 `capabilities`、`when_to_use`、`when_not_to_use`、`limitations`、`dependencies`、`tags`（文本数组）。未知内容写 `null` 或省略。档案记录能力说明，权限和运行验证仍按各自的流程确认。

```powershell
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" profile-evidence $skillId --reference references/format.md
$reviewHash = Read-Host "粘贴预览返回的 profile_source_hash"
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" profile-set $skillId --reference references/format.md --file .\profile.json --expected-hash $reviewHash
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" profile-show $skillId
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" profile-check-source $skillId
```

档案随已确认的正文和所用参考摘要标记为 `fresh`、`stale` 或 `missing`。磁盘编辑先通过 `profile-check-source` 或管理器 **10 检查来源更新**核对。确认刷新登记快照后，涉及正文或档案所用参考的变化会使档案过期。重新预览并保存即可更新档案状态。过期或缺失条目仍按调度资格可见，采用前以已确认正文和附件为准。

## 只读目录 CLI

以下命令在 stdout 输出与 MCP `structuredContent` 相同的 JSON。读取默认限于共享范围。每个子命令都可用 `--project` 显式绑定到已登记的项目。

```powershell
python -X utf8 -I -S main.py --version
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" list --view skills --limit 10
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" search "仓库盘点" --project "D:\Projects\Warehouse"
python -X utf8 -I -S main.py catalog --store "D:\P2A-data" get $skillId --attachment references/format.md
```

`list` 默认返回分类。使用 `--category` 时默认列出该分类的条目。`list` 与 `search` 都可传入 `--offset` 继续分页。`get` 默认返回正文，也可传入 `--include-profile` 读取完整能力档案。传入空附件路径会返回 `invalid_request`，非空路径对应的附件不可用时返回 `content_unavailable`。无匹配检索成功返回空列表。已解析命令的执行失败在 stderr 返回包含 `ok`、`code` 和 `message` 的 JSON，退出码为 2。诸如缺少参数或非法整数的命令行用法错误由 argparse 报告。管理命令 `catalog status` 继续用于查看登记和准入状态。

## MCP 调用

MCP 客户端以 stdio 启动 `python -X utf8 -I -S main.py mcp --store "D:\P2A-data" --project "D:\Projects\Warehouse"`。将 `main.py` 改成绝对路径可从其它目录启动。指定项目时，服务只查询该项目的专属 Skill 与明确共享的条目。省略 `--project` 只查询明确共享的目录。绑定项目须已登记且可访问，工具调用不能改派到其他项目。

| 工具 | 参数与用途 |
|---|---|
| `list_skill_catalog` | 默认返回分类及数量。指定 `category` 可分页查看该类的 ID、名称、来源和已确认用途。旧客户端仍可显式使用 `view: "skills"`。 |
| `search_skills` | 针对一项需求输入关键词或简短请求，例如 `PDF 表格`，可选 `category`。先尝试严格检索，同名条目优先。没有严格命中，或有查询词在所有严格命中中都缺少正向证据时，可补召回。已有严格命中时，补充候选须为缺证词提供正向支持。用 `match_reason` 检查命中片段，用档案的不适用场景、限制和依赖判断是否采用。无档案的正文命中标记为文本线索。若出现 `truncated_fields`，可按 ID 读取完整档案。 |
| `get_skill_content` | 传检索所得的 `skill_id` 读取已确认正文和附件清单。传入清单中的 `attachment` 相对路径读取单个附件。设 `include_profile: true` 可同时读取完整档案及状态。 |

目录、分类和检索接受 `limit` 与 `offset`。检索默认 3 条，显式设置 1–5 条，较大的正整数按 5 条处理。候选页 JSON 结果预算为 8 KiB。MCP 兼容字段及传输编码有额外开销。响应有 `next_offset` 时，将其作为下一次请求的 `offset`，其余筛选保持一致。附件只按请求读取，支持登记清单内最多 64 KiB 的 UTF-8 Markdown、纯文本、CSV、TSV、JSON、YAML、TOML 等文本。摘要与登记不符时，须回到管理器确认刷新。确认刷新、禁用、启用或取消登记后，检索以更新后的管理状态为准。[MCP stdio 与工具规范](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

### 按需检索与同任务复用

[Routing 指引](plugins/p2a-skill-dispatch/skills/p2a-skill-routing/SKILL.md)用于指导宿主选择能力。普通聊天、简单问答和情感交流可直接回应。复杂学习、复习、核验或决策有明确方法需求时再检索。遵守原生显式调用限制和宿主权限。未经许可不保存私人对话、学习记录或个人画像。

- 只查看当前需要的工具定义。已有适用指导时直接复用，避免重复检索。
- 在当前任务内保留完整返回，尽量一次提取已知必要字段。展示片段后若有追问，优先从原结果合并提取，不预先执行无关步骤。
- 同一任务已取得某个 `skill_id` 的适用正文时，直接按清单中的相对路径读取必要附件。结果缺失、不完整，或已知版本、作用域发生变化时再核对。不要为减少调用省略必要检查。

这些规则由宿主按任务执行。插件不提供跨会话结果缓存，也不保证固定的模型请求次数。

## 调度诊断

直接启动 `main.py mcp` 或市场包 `launch.py` 时可加 `--diagnostics`。默认关闭，开启后可识别的目录工具调用尝试通过 stderr 输出 JSONL。P2A 不创建诊断文件。需要采集时，调用方应持续读取 stderr 或将其重定向到有足够容量的文件，并保持 stdout 专用于 MCP。

待写队列最多保存 64 条事件。接收端过慢或停止读取时，队列满后丢弃新事件，目录请求继续处理。退出时最多等待 100 毫秒写出剩余事件，接收端关闭时也可能丢失事件。诊断适合排查调用行为，采集方应允许缺失记录。宿主消费子进程 stderr 后，是否在自己的日志或终端显示及保留记录，取决于宿主设置。

记录包括 `schema_version`（当前为 1）、UTC 时间、工具、共享或项目作用域、状态、耗时和响应字节数。成功时记录本页结果数。检索还记录本页返回的稳定 ID 和命中字段名称，正文或附件读取还记录读取类型以及成功返回的稳定 ID。空操作、内容不可用、工具错误和 RPC 错误有独立状态。RPC 错误附协议错误码。初始化、工具发现、未知工具及无法归到已知工具的格式错误不记录。

`response_bytes` 计算服务端实际写出的 JSON-RPC UTF-8 帧，含结尾换行和协议兼容字段。`duration_ms` 使用单调时钟，从读取完整输入行后计至序列化响应完成，排除输入等待、stdout 与 stderr 写入。日志不含查询、命中词、正文、附件路径或内容、项目路径、宿主请求 ID 或会话数据。服务端成功返回仅证明工具调用结果，模型采用、宿主 Token 用量以及与 Context Monitor 的会话归因均需独立证据。

## 迁移旧版管理数据

各版本默认在各自程序目录的 `runtime/manager` 保存数据。关闭正在使用该库的管理器，将旧的**整个管理数据目录**复制到新的可写位置。对副本先运行 `python -X utf8 -I -S main.py catalog --store "新目录" migrate`，再用 `status` 核对登记 ID、来源及迁移后的准入状态。M4.2 管理器打开旧库也会升级结构。只读 MCP 查询旧库前先完成升级。

迁移保留登记快照、启禁状态、项目和安装归属、已确认准入及旧调用的原字段。M6 在可写入口事务内更新排除视图和触发器，并移除已排除调度入口的旧索引项。M6 只读入口也会屏蔽这些条目。旧调用缺少足够身份信息，新增 `skill_id` 留空。普通管理器启动继续执行 30 天调用日志保留期。M1 老记录首次安装前需预览并确认资源清单。需要回退时使用原版本和原数据目录。

## 格式与复制范围

安装到 Codex 项目时，`name` 须为 1–64 个字符，仅用小写英文字母、数字和连字符（例如 `stock-note`）。连字符不得位于首尾或连续出现，安装目录名与 `name` 一致。名称不符合时仍可在 P2A 本地登记。[Agent Skills 规范](https://agentskills.io/specification#name-field)

`SKILL.md` 使用 UTF-8，最多 64 KiB，前置 YAML 的必需字段是 `name` 和 `description`，随后是 Markdown 正文。建议给 Codex 使用的名称选小写英文和连字符。支持基本文本字段、常用多行描述和一层文本键值映射。需要在映射里表达字面文本 `yes` 或数字时请加引号。复杂 YAML 结构可能被明确拒绝。导入、刷新与安装均不加载资源中的代码。安装沿用文件原始字节。

可安装资源包括 `references/`、`scripts/`、`assets/`、`agents/` 和根目录的 LICENSE/NOTICE 类许可文件。点号开头的文件、缓存目录和不在上述范围的顶层文件不会加入清单。独立 Markdown 引用的内容应放进支持的资源目录。管理器只复制清单中的字节，无需下载或执行引用内容。

## Mock 调用与日志

随附加法示例仍走原有 Supervisor、Worker、Broker、Job 与审计协议。其他指令型 Skill 的本地测试返回 Mock 接收回执。菜单可显示调用编号、当时结果和当前审计核验。管理器不会自动启动模型、调用 OpenAI API 或执行第三方脚本。项目里的 Skill 交由用户另行启动的 Codex 会话发现和使用。

## 保留的 S1.1 测试台


本开发版在 Windows 上测试内置可信 Mock Agent 与 Skill 的交互。独立审计者可从交付包中的验证说明、完整回归输出及源码差异开始复核。

## 使用

双击 `启动测试台.cmd` 打开中文菜单。使用本机已有 Python 3.13.14，只依赖标准库，无需安装。记录保存到本目录的 `runtime`。

```powershell
python -X utf8 -I -S main.py doctor
python -X utf8 -I -S main.py run --store runtime
python -X utf8 -I -S main.py run --case permission_probe --store runtime
python -X utf8 -I -S main.py run --manifest examples/timeout.json --store runtime
python -X utf8 -I -S main.py verify --store runtime <实验编号>
python -X utf8 -I -S main.py cleanup --store runtime
python -X utf8 -I -S run_tests.py --scratch <专用测试临时目录>
```

内置用例仍是加法协作、模拟越权请求、故意异常退出和等待超时。没有任意命令／模块／插件加载入口。`permission_probe` 只发出模拟请求，不实际读取用户文件、执行外部命令或联网。

## S1.1 角色会话与回包契约

Supervisor 为每轮实验分别建立 Agent 和 Skill 会话。Worker 从专用管道收到本端凭据，Broker 先核验凭据，再按绑定的角色授权和记录请求。请求中的 `actor` 只是发送者的声明。正常协作时，Agent 调用固定的 `skill.add`，Broker 内置的可信 Skill 使用自己的会话发起加法请求。凭据不明时终止处理；已认证的 Skill 自称 Agent 时，审计保留角色声明并按实际身份拒绝越权。

Agent 要求回包的 `ok` 为 JSON 布尔值。只有 `true` 进入成功分支，`false` 停止当前操作，缺失字段或类型错误按协议错误处理。对于 `skill.add`，两个输入均须是 −100 至 100 的整数；成功回包的 `result` 必须是仅含 `value` 的对象。`value` 须为 −200 至 200 的严格整数，且等于本次两个输入之和。布尔值不能充当整数。任一检查失败时，Agent 均不会发送 `artifact.put`。

## A01：进程终止不等待审计存储

Controller → Supervisor → 固定 Mock Worker。Supervisor 另启动独立、受 Windows Job 管理的 I/O 辅助进程，处理审计文件和 trace/stderr 输出。辅助进程不是独立权限域，只是用于隔离可阻塞操作。

- 单次 I/O 确认预算为 **0.5 秒**；超时／失败即停止实验，不继续处理请求。
- Supervisor 先撤销内存状态、终止 Worker、核对 Job 与原生进程句柄，再写终止日志。终止核对共用 **1 秒**预算。
- 回归验收上限为：阻塞调用开始／已到达实验期限后，**2 秒内确认 Worker 终止**；本机受控用例已通过。该时限不覆盖操作系统挂起、进程被人为暂停、内核或设备故障导致系统调用不返回。
- 不能只依赖 Python 缓存的退出码；使用 Windows 原生句柄等待进程真正退出。
- I/O 辅助进程超时后被终止并回收，读取线程随管道结束退出。Supervisor 被强制终止时，Worker Job 与 I/O Job 都由内核关闭。
- 测试中的 `io_fault` 仅为可信 Python 回归夹具入口，不是 CLI／manifest 选项。

实验开始时建立 `pending/<ID>.json`。写入助手完成日志与候选汇总的核验，将候选汇总写入该 pending 文件并刷盘。Supervisor 确认写入助手清理成功后，发布助手将候选文件移为 `evidence/<ID>.prepared`，并发送包含实验 ID 和日志链尾的正回执。

Supervisor 核对回执，等待发布助手的原生进程句柄发出退出信号并确认自然退出码为 0，然后完成进程、Job、读取线程、管道和句柄的清理检查。全部成功后，Supervisor 才在同一目录将 prepared 原子改名为 `evidence/<ID>.json`。这是唯一的正式提交点，已存在的目标文件不会被覆盖。

verify 忽略准备文件。提交前失败时尽力记录未完成状态；即便恢复写入失败，准备文件也不会自行生效。最终改名结果不明时，调用方得到 `publication_commit_unknown`，可按实验 ID 重新核验。

## A02：严格证据格式

本版实验 summary 的 `schema_version` 为 **2**；manifest 仍使用版本 1。

- 严格要求 23 个 summary 字段，拒绝缺失、未知字段、错误类型，包括把布尔值写成字符串 `"false"`、用 bool 冒充 int。
- 核对实验 ID、manifest 与摘要、事件数量、事件顺序和请求结果配对；从日志重新统计 allowed／denied，并核对状态与终止原因。
- 每条可验证链都需要且仅有一次 Worker 启动，随后允许请求，再撤销、停止、结束。新版停止事件的 outcome 记录自然退出、异常退出或强制终止。未启动、启动失败和状态未知保留为未验证诊断。
- 采用含时区的 ISO 8601 时间戳，按 UTC 比较闭区间和事件顺序，允许相同时间。结束事件使用 Supervisor 采样的逻辑完成时刻。租约、等待预算和耗时继续用单调时钟。历史 schema 2 记录适用相同的顺序及区间规则，缺少旧版停止类型时返回 `legacy_outcome_unrecorded`。
- artifact 数值写入对应结果事件；最终 `experiment_finalized` 事件绑定全部汇总声明。仅尾哈希相同不再足够。
- schema 1 证据返回 `unverified_legacy_v1`。旧发布策略 `mock-host-v1.2` 的完整有效链返回 `unverified_legacy_publication`；新策略要求 `publication_status=confirmed` 才能确认发布。
- 日志到期缺失时返回 `aggregate_only_logs_expired` 且 `result_verified=false`；未到期缺失、截断、不完整标记或内容矛盾会拒绝核验。CLI 对核验错误明确输出 `verification_status=unverified`。

对于 `verify`，只有 `result_verified` 为布尔值 `true` 且 `publication_status` 为 `confirmed` 时，CLI 才返回退出码 **0**。其他核验结果返回 **2**，标准输出保留核验器原始 JSON。`unverified_legacy_v1`、`unverified_legacy_publication` 和 `aggregate_only_logs_expired` 均返回 2。旧记录即便显示 `verified_local_chain`，只要发布状态为 `legacy_unconfirmed`，仍返回 2。核验异常的诊断 JSON 写入标准错误，退出码同为 2。此命令不会升级历史证据。

`verified_local_chain` 仅表示当前本地文件之间的完整性与一致性通过。它不是管理员防伪、外部签名、真实世界行为证明，也不表示实验本身成功：例如被正确记录的 `worker_failed` 仍是失败实验。

## 保留与故障处理

细日志仍按每轮开始计 7 天、汇总按完成计 30 天，在启动新实验或显式 cleanup 时清理；没有安装计划任务。pending 是未完成标记，不自动当成成功记录或自动解锁。若残留 `store.lock`，先检查对应进程确已退出，再由用户处理，不自动删除可能仍在使用的锁。

不要将 v0.1 的历史证据放入新记录目录并期待升级验证。原包中的示例证据和原验证报告保留在 v0.1 交付物中，不重复作为本版成功证据。

## 当前架构限制

角色会话用于可信 Mock 的协议身份绑定。当前没有第三方 Skill 执行隔离，也没有操作系统级断网、文件权限隔离、低权限账户、独立服务身份或可信外部审计。同一用户／管理员仍可以改写代码及重算整套日志。仅允许内置 Mock 和经审阅可信用例。未接入真实 LLM、未运行恶意 Skill、未做逃逸或 CPU／内存压力测试。

交付包根目录提供验证报告、修改清单、SHA256 清单及 evidence 目录。Git bundle 保留冻结基线和本次开发检查点，便于逐阶段复核。
