# LLM 层说明

LLM 组合入口是 `backend/campus_lite/llm.py`，具体能力拆在当前目录。业务代码不直接写 provider 请求细节。

## 文件职责

- `providers.py`：选择聊天和 embedding provider，读取 LLM Router、DashScope、DeepSeek、ARK 相关环境变量。
- `chat.py`：统一 chat completion 请求。
- `embeddings.py`：embedding 配置和文本向量化。
- `prompts.py`：聊天后处理需要的系统 prompt，如记忆抽取、角色状态、关系、turn analysis。
- `analysis.py`：记忆抽取、角色状态评分、关系事件抽取、turn analysis、角色卡 AI 草稿。
- `parsing.py`：LLM JSON 解析、角色草稿 payload 清洗和字段规范化。
- `mock.py`：无远程 LLM 或调用失败时的本地角色化回复。
- `results.py`：每次调用独立的 `ModelResult` 与旧值接口适配。

## 调用结果与诊断

需要诊断的业务调用使用 `model_result(client, operation, ...)`，读取返回值的 `value`、`error` 和 `diagnostics`。原生分析和 embedding 实现由 `*_result` 方法返回这些信息，不再保存或读取客户端实例上的 `last_chat_error`、`last_analysis_error`、`last_embedding_error` 和 `last_character_draft_diagnostics`。

记忆提取的正常空列表与失败均可保持旧值形状，通过 error 区分；角色草稿保留 core/pack、partial、fallback 等诊断。取消异常继续向上传播。原始 `chat_complete` 仍返回文本或抛出异常，调用方在局部处理，旧小说的 fallback 继续使用本次异常生成报告。

原有值接口保留为带 `value_adapter` 标记的包装，方便只需要数据的旧调用者。`model_result` 遇到原生包装时调用对应结果接口；注入的旧实现或子类覆盖仍调用其原方法，返回普通值则包装为成功结果，返回 ModelResult 则直接使用。此类实现需要通过返回 ModelResult 或抛异常报告失败，写 last_* 字段不再有效。新业务需要诊断时不要使用值接口猜测成功或失败。

## Provider 顺序

聊天 provider 读取环境变量后选择可用配置：

1. `LLM_ROUTER_API_KEY` / `LLM_ROUTER_BASE_URL` / `LLM_ROUTER_MODEL`
2. `DASHSCOPE_API_KEY` / `DASHSCOPE_BASE_URL` / `DASHSCOPE_MODEL`
3. `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL`
4. `ARK_API_KEY` / `ARK_BASE_URL` / `ARK_MODEL`

`LLM_ROUTER_*` 配置存在时优先级最高，适合把聊天、关系分析、角色草稿和小说生成统一接到一个 OpenAI-compatible gateway。

Embedding 也走 provider 层。未配置或失败时，记忆召回退回 SQLite FTS 和关键词排序。

## 远程 JSON 调用边界

当前多处远程能力要求返回 JSON：

- 角色工坊 AI Draft：返回标准 `character` JSON，支持补全润色和整卡重写。
- relationship bond：返回 `{"events":[...]}`，只抽取事件，不给分。
- Novel Project Draft：把一句话项目方向扩写为结构化项目草稿。
- Story Canvas：生成或滚动章节画布。
- Event Pool Delta：滚动画布前补充项目事件池候选，只输出结构化 add/update/retire，不输出分数。当前策略会把 `setting_profile` 降级为临时兜底；当 active 中兜底超过 3 条时，prompt 会要求补到 `replacement_needed` 条以上。
- Event Binding Sync：绑定事件后返回 `canvas_chapter_patch`、`scene_card_patch` 和 `sync_note`。
- Handoff / Novel State：章节完成后抽取交接单和可信状态 delta。
- Instruction Optimizer：只返回优化后的写作指令；会读取当前章节正文片段、事件契约、场景卡、handoff、Novel State 和 Continuity Ledger，但不直接生成正文。

本地代码必须校验远程 JSON、裁剪字段、保留 fallback，并避免把远程未验证结论直接写成长久事实。

## Timeout

主要 timeout 在对应域配置或 provider 配置里：

- `NOVEL_GENERATION_TIMEOUT_MS`
- `NOVEL_CANVAS_TIMEOUT_MS`
- `NOVEL_PLANNING_TIMEOUT_MS`
- `NOVEL_EVENT_BINDING_TIMEOUT_MS`
- `LLM_ROUTER_TIMEOUT_MS`
- `LLM_ROUTER_EMBEDDING_TIMEOUT_MS`

relationship 分阶段分析的 timeout 和 diagnostics 在 `analysis.py` 与 `postprocess.py` 协作处理。

## 修改原则

- 新 provider 放 `providers.py`，不要散落在业务服务里。
- 新通用 prompt 放 `prompts.py`；小说专用 prompt 放 novel 域自己的 prompt 文件。
- 新 JSON 解析规则放 `parsing.py` 或对应领域的 serialization/parsing 文件。
- mock 只能作为 fallback，不应写入未验证的长期记忆。
