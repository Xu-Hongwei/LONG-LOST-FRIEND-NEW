# Campus Pulse Lite

Campus Pulse Lite 是一个本地优先的角色聊天、长期关系记忆和小说工坊实验项目。当前结构可以按“四块能力”理解：

- `characters`：角色卡和角色工坊，负责自建 AI 角色、题材类型和可转译故事素材。
- `chat`：会话、消息收发、prompt slots 和 Story Pane 入口。
- `relationship`：memory、短期 state、长期 bond、关系事件 reducer 和 postprocess diagnostics。
- `novel`：短篇草稿、长篇项目、Story Canvas、项目事件池、章节版本和 Novel State。

项目不是只服务校园题材。校园轻伴是内置模板之一，新的自建角色和小说项目可以使用现代日常、职场、武侠修仙、悬疑、科幻、奇幻旅伴等题材。

## 当前状态（2026-12-07）

当前改进分支为 `codex/project-improvement`，最近一轮聚焦角色聊天、人物记忆、人格约束、记忆召回与关系计分。已完成冻结验收及集中修复，**仍处于持续改进阶段，尚未通过全部真实模型语义检查**。

| 验证范围 | 结果 | 说明 |
| --- | --- | --- |
| 冻结版本 `262710d`：8组、400轮真实对话 | 344通过、40失败、16不可评分 | 人物事实、偏好、任务、召回、隔离、人格、成长与修复；不含小说 |
| 修复后定向验证 | 36轮对话、12次独立分析复测 | 保留失败记录，不等于重新通过完整400轮 |
| 最终后端回归 | 659项通过 | 2026-12-06执行；本次README更新未重跑业务测试 |

本轮修复了记忆整块被裁剪、偏好指代丢失、同源内容跨事件类别重复涨分，以及取消操作解析和共享任务流程等问题。前端本轮未改动、未重新测试；既有小说测试仅随后端全套回归执行。

下一步优先解决：复合临时偏好局部修改覆盖其他条件、实际共享结果与回复说明不一致，以及多余建议和一次性要求误存。完成后再冻结新版本进行完整验收。

详细证据见[验收与修复报告](docs/long-chat-acceptance-r3-2026-12-06.md)与[分支交付说明](docs/project-improvement-delivery-2026-12-07.md)。冻结验收的完整回复耗时中位数约6.0秒、P95约12.1秒；这不是首字耗时，也不是当前版本的性能保证。

## Stack

- Backend: Python, FastAPI, SQLite
- Frontend: Vite, Vue 3, TypeScript
- LLM: OpenAI-compatible router first, then DashScope / DeepSeek / ARK-compatible providers
- Retrieval: SQLite 中按范围和有效性过滤后流式扫描，统一关键词/向量评分；无可用向量时使用关键词排序，尚未使用近似向量索引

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
2. Chat 读取当前会话、有效画像、相关记忆与历史依据；配置真实模型时，在回复前统一分析当前表达，再组装上下文、生成并保存回复。
3. Relationship 后处理复用本轮分析结果，分阶段写入 memory、state 和 bond；兼容入口可单独分析。模型提取关系证据，本地规则决定计分、阶段和冻结状态。回复返回不代表所有后处理已成功，应结合处理状态核对。
4. Story Pane turns chat into reusable story material. Novel Studio consumes chat, memory, story items, character seeds, and project settings.
5. Long-form novel generation first chooses or binds a project event, builds an `event_contract`, syncs chapter canvas and scene card, optimizes the generation instruction, then generates body text.

## Read Next

- Current branch delivery: [改进分支交付状态（2026-12-07）](docs/project-improvement-delivery-2026-12-07.md)
- Acceptance: [非小说400轮验收与修复](docs/long-chat-acceptance-r3-2026-12-06.md) · [逐轮结果](docs/evaluations/acceptance-2026-12-06-r3/summary.json)
- History: [2026年11月页面与小说验收记录](docs/readme-history-2026-11.md)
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
DeepSeek 请求显式发送 `thinking: {"type": "disabled"}`，也适用于路由后以 DeepSeek 名称开头的模型。DashScope 的 Qwen4 结构化 JSON 分析请求发送 `enable_thinking: false`；普通角色回复保持原有思考配置。更改代码或配置后，需重启正在运行的后端。

Embedding is optional:

- `LLM_ROUTER_EMBEDDING_MODEL` uses the router embedding endpoint.
- `DASHSCOPE_EMBEDDING_MODEL` defaults to `text-embedding-v4` when `DASHSCOPE_API_KEY` is present.
- `ARK_EMBEDDING_MODEL` and `DEEPSEEK_EMBEDDING_MODEL` can be configured for compatible endpoints.

没有可用嵌入模型或有效向量时，记忆召回继续使用关键词排序。旧FTS表保留用于数据库兼容，当前生产召回不再使用FTS预先截断候选。

## 记忆与人格

- **范围隔离**：记忆分为全局、当前角色、当前会话；现实用户、扮演身份与主体未确认的信息分别标记。通用事实和事物偏好可供同一用户的其他角色读取，私人角色记录不会自动共享。
- **生命周期**：支持纠正、撤销、完成、恢复及历史追溯。已完成或取消的待办不作为有效待办召回；截止日期不代表事项自动完成或失效。
- **偏好期限**：单轮输出要求不应成为长期偏好；明确的临时交流要求仅当前会话有效，最长7天，到期失效。复合条件的局部修改仍存在已知问题。
- **任务共享**：明确点名角色后，共享同一任务ID；任一参与角色完成该任务后，其他参与者读取相同状态。只说“两边”时应先澄清对象。
- **上下文与人格**：记忆按条参与预算裁剪，有效临时要求独立进入上下文；有权限的旧偏好版本可辅助解释指代，但不能恢复成当前偏好。角色身份、明确边界和用户当前拒绝优先，熟悉度不授予亲密许可。

以上为产品规则与实现目标，实际模型仍可能误判或未完整遵循，已知问题见本页当前状态及验收报告。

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

关系增长依据明确的共同经历、信任或已被尊重的边界。普通偏好和情绪披露不直接涨分；正向事件有每日限制，七天内重复的同源内容即使换事件类别也不能再次计分。受损关系需用户接受实际发生的修复，助手道歉或承诺本身不能判为和好。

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
