# Novel 后端域

新工作区通过 `workspace_routes.py` 提供 `/api/novel/v2` 接口，支持手动计划、正文版本、旧作品显式迁移，以及 `workspace_execution.py` 执行的独立生成、检查、明确修改和采用后事实整理。详见 [M2 实施记录](../../../../docs/novel-workflow-m2.md) 与 [M3 实施记录](../../../../docs/novel-workflow-m3.md)。下文 canvas/generation/handoff 等说明主要对应旧流程；迁移后的作品不能再通过旧写入口修改。

小说域由 `backend/campus_lite/novel.py` 组合 mixin。当前目录保存短篇、长篇项目、Story Canvas、项目事件池、章节生成、版本和 Novel State 逻辑。

## v2 正文采用用例

`workspace_acceptance.py` 的 `AcceptWorkspaceText` 负责采用条件、请求键重放、修订号、当前计划和前文依据校验。它只依赖 `AcceptanceRepository` 协议，输入为 `AcceptTextCommand`，输出为 `AcceptanceReceipt`，不执行 SQL 或模型调用。

`storage_parts/workspace_acceptance.py` 提供 SQLite 适配器：先在事务中验证作品与章节所有权，再读取版本与依据；校验通过后一次提交采用记录、章节采用指针、后续章节失效标记、旧任务失效、新事实任务和作品修订号。适配器复用现有 `Storage.transaction()`，迁移中的采用仍加入外层事务，任一步失败整体回滚。

HTTP 路由显式构造该用例，事务提交后才启动 queued 事实任务。HTTP 仍返回完整工作区；兼容入口 `Storage.accept_novel_workspace_text()` 返回原有字典收据，并由旧迁移代码调用。两条入口共用同一套采用规则。`novel_workspace_errors.py` 保存共享错误类型，旧存储模块继续导出同名类型。

同键同版本/计划的重放先于修订号校验，返回原采用记录，不重新激活已被替代的采用；同键不同内容冲突。空正文、旧模拟正文、计划不匹配、前文未就绪及过期依据不能采用。存储适配器仍负责 SQL 查询所需的依赖范围；其余工作区用例将在后续批次逐条拆分。

验证覆盖独立用例规则、两个连接并发同键只写一次、任务落库失败整体回滚、独立连接观察提交后启动，以及现有迁移采用和后续章节失效回归。数据库版本、默认库路径和 HTTP URL 均未改变。

## v2 模型任务创建与输入快照

`workspace_task_creation.py` 的 `CreateWorkspaceTask` 负责生成/检查/修改任务的参数约束、请求键重放、修订号与活动任务冲突规则。通过 `TaskCreationRepository` 开启短事务，调用上下文构建器，最后把完整输入快照与请求记录一起入库。路由显式注入 SQLite 适配器，提交后才调用执行器；原 `Storage.create_workspace_task()` 委托到同一用例，供已有脚本继续使用。

`workspace_context.py` 不执行 SQL，通过只读 `TaskInputReader` 选择输入：前文只读已采用正文，确认事实仅作为辅助信息；检查/修改读取当前工作版本，修改报告必须匹配版本、计划和前文依据。修改意见沿当前版本的明确来源链追溯，遇到新生成、计划/依据变化或来源循环停止，不借用无关任务。事实提取仍只读本章采用正文，不读取当前计划或未采用草稿。

`storage_parts/workspace_task_creation.py` 提供作品/章节/版本/事实/历史任务的读取及任务写入 SQL。原存储模块保留领取、取消、重试、发布与迟到结果校验；其中需要事实输入的操作委托给同一上下文构建器，避免两份选材规则。构建过程与任务入库使用同一连接和事务，数据库之后变化不会重写已经保存的任务输入。

容量规则仍为 `workspace_context.CONTEXT_LIMIT = 60000` 个序列化字符，`context_policy` 仍为 `accepted_body_v1`。超限先移除辅助事实并记录原因；若仍超限则拒绝创建任务，不裁剪完整前文。旧 `context_sources` 导入路径仍可用于解释历史任务，包括过去只存摘要的快照；策略阈值测试应替换新模块中的常量。

前端模型任务请求按生成、检查、修改、事实重试分别定义参数；修改请求携带明确报告 ID，事实重试只携带修订号。后端 URL、任务 JSON 结构、请求指纹、数据库 schema 和默认库路径均未改变。完整响应模型与其余用例的进一步收敛尚未完成。

## 核心数据边界

- `story_bible`：项目规则、已确认事实、关系边界和素材摘要。
- `story_canvas`：项目级规划，包括 acts、chapters、scenes、threads、event_pool 和 diagnostics。
- `event_pool`：项目事件候选库，维持 active 事件，记录来源、时间锚点、主题标记、评分原因和绑定状态。
- `event_contract`：当前章节真正采用的项目事件契约，写在 canvas chapter 和章节 scene card 中。
- `chapter.scene_card`：章节演出层，描述场景、人物欲望、张力、禁推事项和结尾 beat。
- `novel_versions.planning_snapshot_json`：章节版本快照，保存当前章节相关画布、场景卡、绑定事件和契约。
- `novel_state`：全局可信状态，只从可信章节版本或可信 handoff 重建。

作者填写的大纲会送入事件池、初始画布和滚动规划，并在画布更新时保留；只有仍与原画布摘要一致的自动大纲才随画布变化更新。大纲表达未来规划，不能作为已经发生的事实。

人工修订正文会使旧的模型 handoff/state 失效，但与当前生效人工版本逐字匹配的正文仍可作为下一章的尾段依据（含恢复人工版本）。正文生成、审稿和重写都接收最新已保存前文，防止旧场景计划把新事实改回去。受影响章节、本地模拟正文和版本不匹配的正文仍不能作为可信尾段；默认场景卡不得引用当前章或后续章摘要。

禁止把 `generation_progress`、后台 `postprocess`、临时 audit 和 active delta 写进版本规划快照。

## 文件职责

- `routes.py`：小说 API。
- `project.py`、`project_draft.py`：项目创建、项目草稿、Story Bible、素材初始化和项目响应。
- `shortform.py`：Quick Draft 短篇/番外。
- `canvas.py`：画布构建和扩展主流程。
- `canvas_prompting.py`、`canvas_parsing.py`、`canvas_planning.py`：画布 prompt、解析和滚动规划。
- `canvas_defaults.py`、`canvas_access.py`、`canvas_sync.py`：画布默认值、读取和章节同步。
- `event_pool.py`：事件池 normalization、评分、排重、滚动补池和章节自动绑定。
- `event_pool_edit.py`：事件新增、编辑、退休、删除、手动绑定、`event_contract` 和绑定后远程结构化同步。
- `generation.py`：章节生成主流程。
- `generation_context.py`、`generation_beats.py`：正文生成上下文和 scene beats，读取当前事件契约。
- `generation_postprocess.py`：章节正文返回后的 handoff、Novel State 更新和后续画布滚动。
- `generation_response.py`、`generation_mock.py`：正文响应和 fallback。
- `optimizer.py`：章节生成指令优化，读取当前绑定事件、画布和场景卡。
- `audit.py`、`quality.py`：审稿、连续性和本地质量检查。
- `handoff.py`、`state.py`：章节交接与 Novel State。
- `serialization.py`：数据库 row、JSON 和 response model 转换。
- `config.py`：小说生成、画布、规划和事件绑定相关 timeout。

## 长篇生成层级

长篇生成按固定优先级协作：

1. 已写正文、章节版本和可信 Novel State。
2. 当前章节 canvas chapter。
3. 当前章节 `event_contract`。
4. 当前章节 scene card。
5. 优化后的生成指令。

项目事件池只是候选库；未绑定事件不直接影响正文。用户手动绑定或系统自动绑定后，事件才进入 `event_contract` 并参与画布、场景卡、scene beats 和生成指令。

## 项目事件池

事件池 active 目标数量是 10 条。事件可来自：

- `character_seed`：角色 `story_seed_pool` 转译出的默认故事味道。
- `project`：项目设定、Story Bible 和用户补充。
- `remote`：画布滚动时 LLM 返回的结构化候选。
- `setting_profile`：全局题材兜底。
- `manual`：用户手动新增。

事件字段包括地点、时间锚点、外部事件、钩子、意象、`use_mode`、source reason、主题/基调 tags、selection score 和 reasons。本地评分器负责主题适配、章节相关性、素材熟悉感、关系节奏、连续性和新鲜度；LLM 不直接输出最终分数。

滚动画布时，`setting_profile` 只作为临时兜底。后端会用 `event_pool_replacement_stats()` 计算当前 active 来源占比，目标是让 `setting_profile` 最多保留 3 条；超过时，事件池 delta prompt 会要求远程至少返回 `replacement_needed` 条具体 `add` 候选，最多可补到 10 条。diagnostics 会记录：

- `event_pool_replacement_needed`：本轮需要替换的兜底数量。
- `event_pool_delta_add_count`：远程实际返回的 add 数量。
- `event_pool_update_missing`：需要补池但远程没有返回 add。
- `event_pool_update_underfilled`：远程返回了 add，但数量少于 replacement_needed。

已经使用或绑定过的事件不应被普通滚动替换。章节完成后，绑定事件会从 active 进入 retired，并保留 `used_chapter_ids` / `used_summary`；替换和排重同时查看 active 与 retired，避免用过的事件回流。仍在规划章节上绑定的 active 事件也会因为 `bound_chapter_orders` 被保护。

事件池编辑 API：

- `POST /api/novel/projects/{project_id}/event-pool/events`
- `PATCH /api/novel/projects/{project_id}/event-pool/events/{event_id}`
- `POST /api/novel/projects/{project_id}/event-pool/events/{event_id}/retire`
- `DELETE /api/novel/projects/{project_id}/event-pool/events/{event_id}`
- `POST /api/novel/projects/{project_id}/chapters/{chapter_id}/event-pool-binding`

删除只允许未绑定、未使用事件；历史相关事件应先退休。

## Event Contract 与绑定模式

绑定事件时，后端先写入 `event_contract`，再按模式同步章节画布和场景卡：

- `strict`：必须采用地点、时间、外部事件和钩子，可覆盖核心自动字段。
- `guide`：默认模式，作为主要方向；首次同步会填充画布和场景卡，后续保护用户手写字段。
- `flavor`：只借地点、意象、气氛或钩子，不覆盖主事件。
- `free`：只记录灵感，不自动同步，也不参与自动绑定。

绑定后会尝试远程结构化同步。远程只返回 `canvas_chapter_patch`、`scene_card_patch` 和 `sync_note`；本地代码校验字段、清理事件池元信息、按 use mode 应用。远程失败、未配置或超时时保留本地同步结果，并在 `event_sync.remote_status` 写入原因。

远程初版画布返回的章节状态会被清洗。若远程把尚未写正文的规划章节标成 `complete` / `completed`，解析阶段会恢复为 `planned`，避免事件池自动绑定把它误判为已完成章节而跳过。真实已有版本的完成章节仍保留完成状态。

## 生成指令优化

`optimizer.py` 只生成写作指令，不生成正文。它直接读取当前章节编辑器里的正文片段：正文开头最多 900 字，正文结尾最多 900 字，并统计当前字数，用来判断是“续写同一章”还是“补足长度和动作链”。

前面章节不会整篇全文塞入优化 prompt。前文承接通过压缩上下文进入：

- 上一章 `chapter_handoff`。
- 截至上一章的可信 `Novel State`。
- `Continuity Ledger`。
- 已完成章节的摘要和开放线索。
- 当前章节的 canvas chapter、`event_contract`、scene card 和质量诊断。

如果某个前文细节没有进入 handoff、Novel State 或 ledger，优化指令未必能知道；后续若要更强连续性，应在 Context Activator 中按关键词和当前事件召回相关正文片段，而不是无条件塞入全本正文。

## 版本与回退

章节版本是不可变记录。保存正文版本时，`planning_snapshot_json` 记录当前章节相关规划：

- `canvas_chapter`
- 当前第一张 `canvas_scene`
- `scene_card`
- 当前绑定事件、事件分数和原因
- `event_contract` 与 `event_use_mode`

恢复版本时只恢复当前章节相关画布、场景卡和事件绑定，不整张覆盖项目画布，避免误删后续章节和用户后续编辑。恢复后继续沿用现有逻辑标记后续章节 affected 并重建可信 Novel State。

## 修改原则

- 画布结构改动先放 canvas 系列文件。
- 事件池评分、绑定和编辑改动优先放 `event_pool.py` / `event_pool_edit.py`。
- 章节生成主链路放 generation 系列文件。
- 版本和可信状态改动同时检查 `storage_parts/novel_versions.py`、`storage_parts/novel_chapters.py` 和本目录 `state.py`。
- manual/mock/canvas/system/restore 默认不污染 Novel State，除非有可信 handoff。

## 第九批：滚动规划耗时与连贯性（2026-11-06）

本轮查阅了以下开源项目的一手资料，借鉴方法并按现有接口实现，没有引入其代码或新依赖：

| 参考项目 | 已核实的方法 | 本项目的采用边界 |
| --- | --- | --- |
| [Pagekin（原 AI Novel Writer）](https://github.com/EthanYoQ/Pagekin) | 写作上下文包含本章蓝图、相关人物、世界观、前文摘要和上一章正文；规划与正文分阶段。 | 现有系统已有类似分层，本轮重点保护模型返回的章节计划，避免本地整理再次覆盖剧情字段。 |
| [Show Me The Story：history_compression.go](https://github.com/Nigh/show-me-the-story/blob/f790187373f23dbaaffa0838197e972a394960d3/internal/story/history_compression.go) | 仅对较久的已接受章节分组压缩，以来源哈希复用摘要，编辑后只重算受影响部分。 | 借鉴按条件执行昂贵任务的思路：事件候选充分时跳过独立事件池刷新。这里没有新增摘要缓存，不能把候选复用说成来源哈希缓存。 |
| [Show Me The Story：outline_helpers.go](https://github.com/Nigh/show-me-the-story/blob/f790187373f23dbaaffa0838197e972a394960d3/internal/story/outline_helpers.go) | 用本地规则检查章节大纲长度，并约束场景、冲突、转折、人物和结尾。 | 加强有序章节解析与计划保存检查，不为每次本地整理增加额外审稿请求。 |
| [DOC](https://github.com/yangkevin2/doc-story-generation) | 通过细化大纲和生成控制提升大纲遵循；更强控制及候选搜索也有速度代价。 | 保留有序计划的思路适用；逐 token 控制器不适合直接接入当前托管聊天接口，本轮不引入。 |

### 当前行为

- 滚动规划先检查事件池：通用兜底数量超过既有阈值、候选已用完，或未被本地规则阻止的具体候选不足以覆盖规划章数时，仍先远程补充事件池；否则直接请求章节画布。规划请求仍可返回事件增量。
- 保留有效且不重复的显式事件绑定，不再仅因另一个候选分数更高就替换它。模型没有给出事件编号时，不继承兜底章节的编号；只有事件文本能明确匹配章节计划时才自动绑定。无法本地确认的改写保留为未绑定计划，可由作者后续绑定。
- 自动同步事件契约只补空字段，保留已有目标、动作链和场景；作者主动选择严格绑定时仍可覆盖相应字段。
- 模型数组顺序与唯一正整数 `chapter_order` 不一致时，先按明确编号排序，再映射章节和场景。提示词区分候选事件、未来计划和已发生事实，并要求前提先于后果。
- 画布诊断新增 `event_pool_refresh`、`timings_ms`、`remote_call_count`、`input_characters`，记录复用原因、远程阶段耗时和输入字符数。字符数不是 token 数，耗时不含最终数据库合并写入。原有项目修订检查继续保护模型等待期间的保存和恢复。

### 验证与限制

新增 11 项离线检查，覆盖候选复用、必要刷新、刷新失败、并发修改、事件评分重排、模型编号缺失、乱序数组、自动同步（含意象模式）和手动严格绑定。使用第八批的虚构小说数据库副本做一次 DashScope 真调用：规划两章，7 条具体候选可用，1 次请求，端到端约 34.2 秒。原业务数据库和已写第一章正文均未改变。

随后对本次模型响应做离线重放，确认所有已返回的目标、外部事件、阻碍、选择及钩子保持一致；模型漏写编号的两章不再被绑定到不相关事件。旧版本的独立副本能复现对应失败。记录位于被忽略的 `runtime/stage9/`，真实调用和录制响应重放分别记录，重放耗时不能当作模型速度。

最终检查通过：184 项后端测试、32 项前端测试、类型检查、生产构建及仓库忽略文件检查。

这里只能确认候选充分时少一次模型请求，单次 34.2 秒样本不能换算为稳定加速比例。首次建立事件池仍可能需要两次串行请求；正文生成、审稿和交接流程未删减。模型自行生成的语义矛盾仍可能存在，明确编号和文本匹配检查不能替代文学与因果审稿。后续可独立评估上下文预算、逐阶段取消，以及带来源与版本校验的摘要缓存。

## 章节计划所有权（第十四批）

`canvas_sync.prepare_author_plan_updates` 是项目画布、章节草稿、单章编辑和新增章节的共同写入规则。变化的编辑器字段覆盖对应画布字段，未变化的编辑器字段不会撤销同一次请求里的画布修改；空字符串和空列表保留清空语义。后端在事务中保存最终画布及其章节副本，前端不再维护另一套章节回写画布逻辑。

- `story_canvas.authoring.outline_source` 区分 `author` 和 `derived`。明确保存的大纲（包括空值）由作者持有；旧项目非空大纲保守视为作者文本。
- `chapters[].planning` 保存 `source`、`locked`、`needs_review`。作者修改或主动绑定事件后锁定计划；未知来源的旧计划保守锁定并提示复核。前文修改/恢复后标记后续计划需复核；实际修改该计划并保存清除复核标记。规划保护独立于正文的 `status`。
- 章节目标或事件修改后，解除未重新选择的旧事件绑定。场景卡的事件、阻碍与结尾由统一后的章节计划同步；生成时尊重作者明确清空的字段。
- `_merge_extended_canvas` 仅替换指定窗口内未锁定、没有正文的章节。窗口外章节及受保护章节的计划、场景保留；已有章节记录不会因滚动窗口缩小而删除。`replanned_orders` / `protected_orders` 记录实际采用和保留的范围，章节同步只写入采用的新计划。
- 初始画布的显式重建仍保留原有行为和版本限制。规划锁定没有自动解锁流程；作者可继续手动编辑。大纲覆盖度、因果顺序和文学质量的语义检查属于后续批次。

回归用例位于 `backend/tests/test_novel_plan_ownership.py`、既有滚动生成测试，以及前端 `novel.test.ts`；所有数据库使用临时副本，模型响应受测试控制。

## 规划语义验收（第十五批）

`plan_review.py` 在 `build_canvas` 与 `extend_canvas` 最终合并后、任何生效写入之前执行。滚动验收仅要求 `replanned_orders` 对应的新增计划提供覆盖证据，保留章节作为上下文；读取之前未受影响章节的保存正文，不用可能过期的摘要代替事实。超过 60000 字符的上下文不静默截断，而是保留为待复核草案。

`diagnostics.plan_review.status` 区分 `passed`、`needs_revision`、`unavailable`、`not_applicable` 和 `not_needed`。严格检查布尔类型；通过结果需逐章提供可在作者大纲及章节计划中找到的原文引用。明确负面结论不要求提供“已覆盖”证据。模型失败、无效 JSON 和证据不足不沿用正文审稿的默认通过行为。

未通过时仅写入一份最新 `pending_plan`（报告、候选画布、来源修订号），不递归保存旧候选；现有章节记录和作者大纲不变。并发修订检查同时保护通过结果和待复核草案的写入。页面保留并展示候选，但不会自动用它生成正文；当前版本不提供绕过审查的一键采用。它是独立模型辅助检查，不是确定性的语义证明，尚需更多模型和多次采样评估。

## 一次修订与独立复审（第十六批）

`_accept_canvas_plan` 仅在初审返回 `needs_revision` 时调用 `plan_repair.py`，每次规划操作最多修订一次，再独立调用原审查器。初审通过、未配置独立大纲、没有新计划或审查不可用时不启动修订。修订或复审异常均不默认采用，也不会递归重试；本环节最多三次模型调用（初审、修订、复审），不含此前的候选规划调用。

修订以严格局部补丁返回，必须覆盖本轮可编辑章节及其全部已有场景。代码验证章序集合、场景编号集合、字段白名单、类型和长度，拒绝额外字段、正文、增删或重编号；作者锁定或已有正文的章节不允许修订。候选副本通过全部结构验证后才替换内存候选，并解除被改写事件的旧绑定，避免旧事件契约继续控制新计划。窗口外章节、角色状态、事件池、正文及作者大纲不由修订模型改写。

复审通过后才走既有事务采用路径；失败则保留最新可用候选供人工复核。`plan_review.repair` 记录实际尝试次数、修订状态及初审问题，页面说明已尝试一次。修订请求前后、复审后仍检查项目修订号，作者在模型等待期间的保存会使旧结果失效。该上限按每次规划操作计算；用户主动重新规划属于新操作。

真实调用暴露并补充的保护：待复核候选只保存待审章节和关联场景，不复制事件池/诊断/保护章节；详细候选超过已有画布容量时保存章节概述并显示 `storage_note`，不删除活动内容腾空间。若活动内容本身已接近上限，最小报告仍可能触发既有容量错误，事务不会覆盖原数据。

引用校验除了逐字存在，还保守要求至少两个共享中文双字片段或英文词，过滤部分通用词。这是为真实出现的“电话预约”对应“后院神秘人”漏判增加的本地拦截，不是语义蕴含证明；仅有人名或题材重合仍可能漏判，同义改写也可能被误拦。结果需继续用多样案例评估，不能把该启发式当成质量保证。

## 第十八批：模块交接与执行条件

第十七批页面验收发现：候选规划未采用时动作链保持空白，但正文仍可直接生成；动作拆解与正文审稿缺少完整作者目标；重写后缺少远程复审；审稿异常默认通过；交接将偏离大纲的钩子升级为未来任务。页面的定时模拟进度也容易被误认为真实执行记录。

当前主链路及条件如下。表中的跳过是明确的条件分支，不等于模块被遗漏。

| 环节 | 依据与产物 | 执行或停止条件 |
| --- | --- | --- |
| 初版/滚动事件池 | 作者大纲、项目设定、已有具体候选 → 候选事件 | 初版先建；滚动候选足够时复用，事件不等于已采用章节 |
| 章节规划 | 大纲、可信前文、候选事件 → 章节动作链和场景 | 只规划窗口；已有正文及作者计划受保护 |
| 规划验收 | 作者大纲、候选章节、保存正文 → 审查报告 | 只有通过或明确无需独立大纲审查才采用；失败候选单独保存 |
| 审查证据补正 | 同一候选与大纲 → 新审查报告 | 格式/引用错误最多重新审查一次；服务失败不盲目重试；窗口外证据不计入覆盖 |
| 规划修订 | 具体审查问题 → 有界局部补丁 | 仅 `needs_revision` 且章节可编辑；最多一次，随后独立复审；保护章节不改写 |
| 本章计划准备 | 当前目标、已有作者字段、前文 → 缺失动作/场景字段 | 新增 `chapter_planning.py`；完整计划复用；缺项只补空白，结构不合规最多补正一次，通过规划验收后才写入；否则停止正文 |
| 动作拆解 | 作者大纲、本章目标、已采用动作链、场景卡 → Scene Beats | 不再只依赖场景卡；不得用中间动作替换本章目标 |
| 正文生成 | 上述依据与最新前文 → 草稿 | 远程失败可返回本地草稿；本地草稿不进入可信交接与滚动规划 |
| 正文审稿 | 作者大纲、本章目标、场景卡、前文和正文 → 审稿结果 | 增加目标遗漏及主线偏离检查；缺少必需检查或调用异常为未完成，不再默认通过 |
| 正文重写与复审 | 具体问题和作者目标 → 修订稿及第二次审稿 | 最多重写一次；复审仍不通过/不可用时保存草稿，但暂停交接和后续规划 |
| 交接与状态 | 已通过审稿的正文、作者大纲 → 事实/未解决项 | 钩子记录为钩子；不能将角色打算无条件升级为下一章目标；显式空承接列表不再被默认值复活 |
| 后续滚动 | 可信过去事实 + 作者未来目标 → 后两章候选 | 经独立验收后才采用；候选未采用不改变当前有效计划 |

`generation_progress.detail` 说明真实停止位置，`stopped_at` 防止未执行的后续环节显示为已完成。`chapter_audit.review_status` 区分通过、需要修订和不可用；`postprocess.reason=review_not_passed` 表示正文已存但后续暂停，不应显示为本地模型兜底。

单次规划验收最多两次调用（原审查 + 证据补正）；若还涉及一次剧情修订及复审，最多五次。单章空项补全最多两次调用，之后仍需规划验收。所有调用保留项目修订号检查，作者并发修改使旧结果失效。新增检查会增加等待时间，不宣称提升速度。

前端：去掉初版画布的伪百分比推进，仅显示等待和实际结果；后台轮询窗口由两分钟扩为十五分钟，仍在作者编辑、切换项目或任务被替换时停止刷新；当前章目标字数随章节草稿保存/恢复，不再刷新成页面默认值。作者修改后，旧候选标记失效并说明需重新规划。

交接范围另作修正：当前场景 `forbidden_progress` 不能成为全局 `forbidden_contradictions`。新交接将前者记录在带章序的 `chapter_constraints`，不把模型从本章节奏边界推导出的禁令传给未来章节；过去事实仍由 `locked_facts` 约束，作品边界仍从 Story Bible 提供。此修正不批量改写历史交接单，旧项目需通过重新生成有效交接来刷新状态。空远程 Scene Beats 也明确标为本地兜底，不能再报告为采用远程动作清单。
