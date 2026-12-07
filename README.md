# Campus Pulse Lite

Campus Pulse Lite 是一个本地优先的角色聊天、长期关系记忆和小说工坊实验项目。当前结构可以按“四块能力”理解：

- `characters`：角色卡和角色工坊，负责自建 AI 角色、题材类型和可转译故事素材。
- `chat`：会话、消息收发、prompt slots 和 Story Pane 入口。
- `relationship`：memory、短期 state、长期 bond、关系事件 reducer 和 postprocess diagnostics。
- `novel`：短篇草稿、长篇项目、Story Canvas、项目事件池、章节版本和 Novel State。

项目不是只服务校园题材。校园轻伴是内置模板之一，新的自建角色和小说项目可以使用现代日常、职场、武侠修仙、悬疑、科幻、奇幻旅伴等题材。

## Stack

- Backend: Python, FastAPI, SQLite
- Frontend: Vite, Vue 3, TypeScript
- LLM: OpenAI-compatible router first, then DashScope / DeepSeek / ARK-compatible providers
- Retrieval fallback: SQLite FTS plus keyword ranking; embeddings are optional

## Layout

```text
backend/
  campus_lite/
    api.py
    characters.py
    composer.py
    features/
      chat/
      novel/
      relationship/
    llm_parts/
    storage_parts/
characters/
  *.json
frontend/
  src/
    features/
      characters/
      chat/
      novel/
      relationship/
scripts/
data/
```

Detailed notes live beside each module. Start with `backend/README.md`, `frontend/README.md`, then the README inside the feature folder you are changing.

## Main Flows

1. Character Workshop creates or edits standard `CharacterCard` JSON, including `setting_type`, `setting_notes`, behavior policy, voice, and `story_seed_pool`.
2. Chat creates or restores a `visitor_id + character_id` session, recalls memory, composes prompt slots, saves the assistant reply, and returns quickly.
3. Relationship postprocess runs in background stages: memory, state, and bond. Bond uses remote JSON extraction only for relationship events; local reducer decides scores, stages, and freezing.
4. Story Pane turns chat into reusable story material. Novel Studio consumes chat, memory, story items, character seeds, and project settings.
5. Long-form novel generation first chooses or binds a project event, builds an `event_contract`, syncs chapter canvas and scene card, optimizes the generation instruction, then generates body text.

## Read Next

- Current branch delivery: [改进分支交付状态（2026-12-07）](docs/project-improvement-delivery-2026-12-07.md)
- Project improvement: [项目改造方案](docs/project-improvement-plan.md) · [执行清单](docs/project-improvement-tasks.md)
- Long-form workflow redesign: [小说工作流重构设计](docs/novel-workflow-redesign.md) · [M1 数据层](docs/novel-workflow-m1.md) · [M2 页面与迁移](docs/novel-workflow-m2.md) · [M3 单章模型闭环](docs/novel-workflow-m3.md)
- Frontend domains: `frontend/README.md`, `frontend/src/features/README.md`
- Backend domains: `backend/README.md`
- Chat: `frontend/src/features/chat/README.md`, `backend/campus_lite/features/chat/README.md`
- Relationship: `frontend/src/features/relationship/README.md`, `backend/campus_lite/features/relationship/README.md`
- Novel: `frontend/src/features/novel/README.md`, `backend/campus_lite/features/novel/README.md`
- Character cards: `characters/README.md`, `frontend/src/features/characters/README.md`

## Run

首次安装以 **Windows x64、Python 3.12、Node.js 24、npm 11** 为验证基线。
版本系列记录在 `.python-version`、`.node-version` 和 `frontend/package.json`。
在项目根目录运行以下命令，任一步失败时先处理错误，再继续：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-lock.txt
.\.venv\Scripts\python.exe -m pip check
npm.cmd ci --prefix frontend
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1 -NoLocalConfig
```

如果没有 Windows Python Launcher，可用已确认是 3.12 的 `python` 替代 `py -3.12`。
首次安装不需要模型密钥；离线检查不验证真实模型的输出质量。
依赖目录、构建结果、缓存和数据库不入库。前端图片原文件保留在 `frontend/public/`，构建时自动复制。

Optional local configuration: copy `config.example.ps1` to `config.local.ps1` and edit it.
Do not overwrite an existing local config. It is ignored by Git. The PowerShell startup/test
scripts load this file; direct Python/npm commands only read their inherited environment.
See [scripts/README.md](scripts/README.md) for ports, interpreter selection and logs.

One-shot local dev startup:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-dev.ps1
```

Stop local dev servers:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stop-dev.ps1
```

Backend:

```powershell
.\.venv\Scripts\python.exe backend\run.py
```

Frontend:

```powershell
cd frontend
npm ci
npm run dev
```

The backend defaults to `http://127.0.0.1:8766`; the frontend dev server uses `http://127.0.0.1:5176`.
Managed startup waits for readiness and records process identities under `runtime/`.
Managed stop only stops those recorded processes; manually launched services should be stopped
in their original terminal. Use `start-dev.ps1 -Preview` after a build for local preview on 4176.

## Test

Unified offline check (backend tests, frontend regression tests, type check and build):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
```

This check uses temporary test databases, blocks real HTTP requests from tests,
and rebuilds `frontend/dist`. It does not start services or call live model providers.
Use `-Python "path\to\python.exe"` to select an interpreter explicitly.

`.github/workflows/check.yml` 在推送、PR 或手动触发时，从锁文件安装到独立环境，
运行上述检查及临时服务启停、API 代理和预览验证。流水线使用 Windows，与当前启动脚本一致；
不加载本地配置、不需要模型密钥、不部署应用。
`python scripts/check-repository.py` 检查是否误将忽略的依赖、缓存或运行数据重新加入 Git。
工作流文件提交到本地并不代表远程检查已执行；需要推送到 GitHub 后查看实际结果。

Backend tests:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test-backend.ps1
```

Frontend build:

```powershell
cd frontend
npm run build
```

## Local Data Backup and Recovery

```powershell
python scripts/data_tools.py backup
```

Creates a verified SQLite snapshot in `data/backups/` without changing the live database.
The tool also supports `verify`, `restore` to a new path, and read-only `inventory`.
See [data/README.md](data/README.md) for recovery rehearsal and finding old sessions or novels.
Database backups do not include browser localStorage or model configuration and are not committed to Git.

## Environment

The provider layer checks chat providers in this order:

- `LLM_ROUTER_API_KEY`, `LLM_ROUTER_BASE_URL`, `LLM_ROUTER_MODEL`
- `DASHSCOPE_API_KEY`, `DASHSCOPE_BASE_URL`, `DASHSCOPE_MODEL`
- `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL`
- `ARK_API_KEY`, `ARK_BASE_URL`, `ARK_MODEL`

When `LLM_ROUTER_*` is configured it wins over direct providers, so chat, story extraction, relationship analysis, character draft generation, and novel generation can share one OpenAI-compatible gateway. `/api/health` reports selected chat and embedding provider names.

DashScope chat defaults to `qwen4-35b-a3b` when `DASHSCOPE_MODEL` is unset.
DeepSeek chat requests explicitly send `thinking: {"type": "disabled"}`; this also applies to explicitly named DeepSeek models behind a router. Other providers do not receive this option. Restart an already running backend to apply code/configuration changes.

Embedding is optional:

- `LLM_ROUTER_EMBEDDING_MODEL` uses the router embedding endpoint.
- `DASHSCOPE_EMBEDDING_MODEL` defaults to `text-embedding-v4` when `DASHSCOPE_API_KEY` is present.
- `ARK_EMBEDDING_MODEL` and `DEEPSEEK_EMBEDDING_MODEL` can be configured for compatible endpoints.

If no embedding provider works, memory recall continues with SQLite FTS and keyword ranking.

## Character Cards

Character cards follow a lightweight SillyTavern-inspired shape plus project-specific fields:

- Stable identity: `name`, `archetype`, `bio`, `personality`, `scenario`.
- Setting: `setting_type`, `setting_notes`.
- Conversation behavior: `speech_style`, `relationship_pace`, `opening_line`, `interaction_policy`, `anti_patterns`.
- Story support: `story_seed_pool` as a default translatable material pack, not fixed plot.
- Voice and visual: `voice`, `visual`, `mes_example`.

The backend maps character card sections into separate prompt slots. Novel Studio may translate `story_seed_pool` into project-specific events, but project state and chapter contracts still decide what happens in the current novel.

## Relationship Model

The app separates short-term state and long-term relationship growth:

- `sessions.character_state_json` stores current turn-level mood, tone, focus, energy, and behavior mapping.
- `character_bonds` stores durable `visitor_id + character_id` relationship context.
- `relationship_events` records accepted relationship events and local deltas.

Remote LLM extraction may return structured relationship events, but local code validates evidence, applies fixed weights, clamps dimensions, decides stage changes, and records diagnostics. Frontend panels show stage counts and reducer effects; raw event payloads remain in structured backend diagnostics and storage.

## Novel Model

Long-form projects use layered planning:

- Story Bible and materials preserve stable facts from chat and memory.
- Story Canvas stores acts, chapters, scenes, threads, and project event pool.
- Project event pool stores active candidates with score reasons, time anchors, theme markers, and use modes.
- A chapter `event_contract` records the event actually adopted by the current chapter.
- Scene card stages how the chapter plays out.
- Generation instruction compiles the current canvas, event contract, scene card, handoff, and Novel State.

Chapter versions are immutable. `planning_snapshot` stores the current chapter planning state, including canvas chapter, scene card, bound event, and event contract, so restoring a version can roll back the chapter plan without replacing the whole project canvas.

Chapter creation and body saves commit their version snapshots in the same transaction. The chapter save, draft save, restore, and delete endpoints also include dependent canvas changes, affected-chapter flags, and synchronous Novel State rebuilding in that transaction. A failure rolls back the entire operation. `Storage.transaction()` joins synchronous calls on the same storage instance; never hold it across an `await` or pass it to another task/thread.

Version metadata uses the normalized body actually stored. Clearing a body removes its active state markers while retaining history. Restoring a snapshot preserves deliberately empty fields, follows the chapter's current order after earlier chapter deletions, and recalculates event bindings from the current canvas. If all ten active event slots are still in use, restoring an additional event fails without changing the project. State rebuilding only trusts a version belonging to the current chapter with matching body text.

Long-running chapter generation, background handoff, canvas planning, remote event binding, and state summarization check a persistent project revision before committing. SQLite triggers advance it for project, chapter, material, and version changes; runtime progress alone does not invalidate work. The check and writes share a short transaction, with no database lock held while waiting for a model. A newer generation supersedes the older one; saved edits or version restores reject outdated results with HTTP 409. Deferred jobs are bound to the revision and run that produced their chapter, and duplicate job delivery does not repeat the handoff.

The frontend invalidates pending responses when the session, project, chapter, or operation changes. It also preserves draft edits made while a request is pending. Background polling updates progress only until completion, stops on draft changes, and never accepts a different server run. Switching views or stopping refresh does not cancel an already submitted model request: the server may still finish it. Unsaved browser edits are protected locally; saving them also invalidates older backend work. Concurrency protection is conservative at project scope, so changing a different chapter can require restarting an older generation.

On first startup, existing databases receive a `novel_projects.revision` column and revision triggers. The migration preserves chapter text and immutable version history. Regression tests cover legacy-schema upgrades in temporary databases; development checks do not initialize or migrate the live database.

## 页面验收记录（2026-11-06，第八批）

使用独立 SQLite 数据库和临时端口，从浏览器完成角色 AI 扩写与创建、聊天、后台记忆与关系整理、聊天重载和 JSON 导出；实际选中的模型供应方为 DashScope。也验证了短篇生成与 Markdown 导出、长篇章节生成、后台交接与后续两章画布规划、人工修订保存、刷新恢复、历史版本恢复和项目 Markdown 导出。恢复后的正文与原生成正文逐字一致，导出内容与数据库中的恢复正文一致。

本批修复：新建项目保留作者填写的大纲，空画布中的故事规则按实际项目设定补齐；窄窗口下小说编辑区与资料区不再重叠；短篇提示只描述短篇请求和返回结果，不再展示长篇交接、滚动画布阶段，收起结果后可返回生成入口。两项新增后端回归用例先复现失败，再验证修复。

离线检查通过：173 项后端测试、32 项前端测试、类型检查及生产构建。真实模型验收与这些离线测试分开运行，不依赖 CI 中的模型密钥。原业务数据库的 SHA-256 在验收前后保持一致。

本机证据保存在被 Git 忽略的 `runtime/stage8-ui/`，包括独立验收库、下载文件副本、检查日志、截图和 `verification.json`。本次只验证了自动选中的供应方，不代表环境中其他供应方均已联网验证。短篇结果目前只在当前页面内保留，需要导出留存；长篇保存内容与历史版本可重新加载。生成内容的文学质量、滚动规划的事件顺序与耗时仍需要单独优化，本次通过的是功能流程验收。

## 功能审查修复（2026-11-06，第十批）

- 修复连续聊天后处理的旧状态覆盖、冻结记忆后仍写入尚未落库结果的问题；同会话顺序处理，并从最新已提交状态累计。
- 小说切章暂存正文、场景和指令，提示未保存修改；重新加载读取已保存指令，明确恢复版本时采用版本内指令。
- 指令优化、短篇生成、角色扩写的旧响应不得覆盖新编辑对象，后台记忆刷新保留手工备注草稿。
- 新增 4 项后端、11 项前端回归测试；共 188 项后端和 43 项前端测试通过，类型检查、生产构建、临时服务启停及代理验证均通过。本轮使用隔离数据和可控假模型，没有新增真实模型质量验收。
- 章节和备注暂存只在当前页面内。后处理顺序队列面向当前单进程本地服务，不提供多 worker 调度或进程重启续跑。详细行为见 `frontend/README.md` 和 `backend/README.md`，本机检查日志位于被忽略的 `runtime/stage10/`。

## 页面复验（2026-11-06，第十一批）

使用独立数据库副本、实际浏览器页面及可控模型替身，复验第十批修复。两轮聊天在首轮后处理尚未完成时连续发送，状态从 33% 正确累计到 37%；处理中冻结记忆后没有新增提取记录，未保存备注仍保留。

小说正文及自定义指令切章暂存、保存后刷新、恢复原版本和 Markdown 导出均通过；指令优化、短篇和角色扩写的延迟结果未覆盖切换后的对象。停止独立验收后端时，保存显示失败且草稿保留；恢复服务重试后，刷新可读回保存结果。原业务库校验值保持一致。

本机证据位于被忽略的 `runtime/stage11-ui/`，包含隔离验收库、模型延迟事件、导出文件、页面截图和 `verification.json`。本轮验证交互和异步保护逻辑，不作为真实模型连通性或文学质量的新证据。

## 章节草稿恢复（2026-11-06，第十二批）

长篇章节编辑内容和写作指令现会同步暂存到当前浏览器，刷新或关闭页面后重新打开本章可恢复。恢复提示明确区分本机草稿和项目已保存内容；服务端章节有变化时提示核对，提供可取消的“放弃草稿，载入已保存内容”操作。正式保存、版本恢复和删除后清理相应暂存。

新增 14 项前端回归用例，覆盖多章节与访客隔离、空正文、恢复冲突、保存/恢复/删除清理、损坏记录、存储失败和旧页面覆盖保护。浏览器使用隔离验收库实测关闭重开、刷新恢复、取消/确认放弃和正式保存后刷新。本机证据在被忽略的 `runtime/stage12-ui/`，不调用真实模型、不改动原业务库。

暂存依赖同一浏览器及地址，清除网站数据会影响恢复，不替代正式保存。项目设定、独立画布编辑、短篇结果、角色卡和记忆备注仍保持原有保存方式。

验证通过：188 项后端、57 项前端测试、类型检查、生产构建，以及临时服务启停和代理检查。当前前端主包约 500 kB，构建出现体积提示但无错误；后续可按功能拆分加载。

## 真实长篇质量验收（2026-11-06，第十三批）

第十二批提交 `141fc6f` 已推送，GitHub Actions `42224915455` 通过。第十三批使用隔离数据库和 DashScope `qwen-plus-character`，通过真实 API 连续生成三章，并测试人工修订及恢复版本后的续写。基线初始规划耗时约 139 秒，三章完整流程分别约 190、103、210 秒（含后台交接和滚动规划，非网页首屏出字耗时），共 18 次模型调用。

已修复：作者大纲未进入规划且被画布更新覆盖；人工修订后的正文被排除在下一章上下文之外；审稿/重写未获得最新前文，可能把正确续写改回旧场景；默认场景卡错误引用后续章节摘要。新增 5 项回归用例先复现再验证，193 项后端、57 项前端测试、类型检查和生产构建通过。大纲是未来规划，不能作为已发生事实；失效的旧交接单仍不会复用。

人工对照版本将第二章预约从“周四九点、东门”改为“周五十五点、西门”，复验正文写成周五 14:50 到西门；恢复旧版本并修复审稿链路后，最终正文为周四 08:50 到东门。二者均符合提前到场的约定，恢复正文也逐字匹配原版本。该预约是另设的人工修订对照，不是基线模型自动写出的事实。

**质量尚未全面通过。** 基线三章偏离“借阅凭条—预约—查档”主线，第三章夹入英文，而自动审稿全部通过。修复后大纲传递/保留正确，但真实规划仍可能跑题；一次供应方 500 导致本地画布降级，已单独记录。篇幅控制、文风一致性和审稿漏检仍需改进。下一优先级是检查规划是否落实作者主线，再补语言、篇幅和事实承接检查。

完整结果、计时和修复前后证据在被忽略的 `runtime/stage13-model/`，包括 `report.md`、`metrics.json`、`verification.json`、虚构样章、独立数据库及请求响应记录。不修改原业务库，不记录密钥；单次采样不代表其他模型或多次生成的稳定质量。

## 章节计划保存与保护（2026-11-06，第十四批）

- 保存章节和直接生成使用相同的草稿请求，由后端统一处理章节与画布。画布修改、单章修改和手动新增章节也使用相同的计划同步规则；项目、章节与版本写入保留事务保护。
- 作者修改过的计划自动受到保护；改变事件或目标时解除旧事件绑定，避免旧契约继续控制新计划。清空场景字段会作为明确编辑保存，重新加载和生成时不再补回旧默认值。
- 滚动规划只更新指定窗口内未受保护且没有正文的章节，保留窗口外计划、场景和已有正文。前文变化后，后续计划显示“需复核”；修改计划并保存会解除该章的复核标记，不会自动解除保护。
- 大纲通过画布中的来源标记区分作者文本与自动派生文本，不再通过文本相等判断。旧项目中无法确认来源的已有计划和非空大纲保守保留，首次相关操作时补充标记，无需数据库迁移。

本批为保存和规划边界修复，不包含“大纲主线是否被落实”的语义验收。保护计划不代表计划质量已通过；显式重建初始画布仍遵循原来的版本限制。离线测试使用临时数据库与可控模型，未追加真实模型调用。

验证：新增 14 项后端、3 项前端回归用例；207 项后端、60 项前端测试，以及类型检查和生产构建通过。原业务数据库 SHA-256 保持不变。

## 作者大纲规划验收（2026-11-07，第十五批）

初始规划和滚动规划在采用之前，增加独立模型审查，核对主线覆盖、因果顺序、重复发现、提前回收和正文事实冲突。通过必须包含严格布尔检查结果，以及每个待审章节与作者大纲对应的可核对原文。异常、超时、无法确认或证据不足均不视为通过。

未通过的候选保存为 `story_canvas.pending_plan`，保留当前计划、大纲和章节正文。画布页面显示提示，可展开查看问题和草案；后台完成提示也区分“正文保存完成”和“后续规划尚未采用”。没有独立作者大纲的自动派生项目跳过该项检查，并记录 `not_applicable`，不能视为语义验收通过。

真实模型复核旧的“借阅凭条—预约—查档”跑偏记录时，明确指出三章分别遗漏凭条、电话预约、到馆查证；符合这条主线的三章对照通过。首次跑偏复核因结果不满足证据格式被保守拦截，随后区分负面检查结论与通过所需证据再复验。单次对照不代表稳定准确率；尚未增加自动改写规划、全书大纲拆解或文学质量保证。

验证：214 项后端测试通过，最后调整后小说相关 67 项复验通过；61 项前端测试、类型检查及生产构建通过。真实复核使用临时数据库，记录位于被忽略的 `runtime/stage15-review/`，原业务数据库未变。

## 规划的一次修订与复审（2026-11-07，第十六批）

初审明确发现问题时，最多自动修订一次，然后独立复审；只有复审通过才能采用。检查不可用不启动修订，修订失败、复审失败或超时不再循环调用。修订仅能更新本轮待审章节和其已有场景，不得增删、重编号、写正文或更改保护计划，修改范围由本地代码验证。

真实验收同时修复了两类问题：待复核草案不再重复保存整个事件池和完整项目，容量不足时保留候选概述并明确说明；审查模型曾把字面存在但内容不相关的引用判为主线覆盖，现增加保守的共同事件词检查。后者只是拦截明显不相干引用，不能证明语义正确，远距离同义改写也可能被要求人工复核。

新增 11 项后端回归用例，225 项后端、61 项前端测试及类型检查、构建通过。真实尝试保留在 `runtime/stage16-repair/`：首次遇到附加字段及草案容量问题；第二次暴露审查漏判；最终复验初审拦住偏离规划，修订请求未成功返回，系统在一次尝试后停止并保留待复核草案。未验证真实模型修订成功率，不能据此宣称生成质量通过。原数据库未变，本批没有提交或推送。

## 第十八批：章节规划与模块交接修复（2026-11-07）

第十七批页面验收和用户截图暴露的空动作链并非纯显示问题：未采用初版规划后，系统仍能直接生成正文；动作拆解、审稿、重写和交接之间的作者目标也不完整。

- 生成前检查本章动作链和必要场景项，缺项只补空白并独立核验；原有作者内容保持不变。结构不合规最多补正一次，仍失败则停止正文。
- 作者大纲及本章目标进入动作拆解、审稿、重写和交接。正文重写后必须复审；审稿失败或不可用时保存草稿，暂停交接及滚动规划。
- 规划证据格式错误最多重新审查一次，范围外证据不替代范围内覆盖；剧情修订仍限一次，之后独立复审，失败不采用。
- 本章禁止事项留在带章序的约束中，不再自动成为下一章的全局禁令。空远程动作清单明确标记为本地兜底。
- 页面展示缺项及实际停止原因，后台刷新最长等待十五分钟，当前章字数目标随保存和恢复保持一致。

完整输入、产物、执行与跳过条件见 [小说模块交接说明](backend/campus_lite/features/novel/README.md)。最终离线验证：236 项后端测试、63 项前端测试、类型检查和生产构建通过；构建仍有约 501 kB 主包提示。

真实页面复验使用隔离数据库副本：九项空白动作链补全并刷新保留，1000 字目标保存一致，新正文 1047 字且结尾转向电话预约；旧偏离正文经新审稿被识别。后续规划确实执行了检查、一次修订及复审，但模型仍把完成预约写成准备预约，候选没有采用。另对新交接单做真实调用并用录制响应验证版本绑定与状态读取，确认本章禁令不会进入长期约束，正文未变。证据位于 `runtime/stage18-ui/`，截图位于 `output/playwright/stage18-filled-plan.jpg`。原业务数据库未变；不能据此宣称后续规划内容质量已经通过。
