# Chat 后端域

chat 域负责会话和用户可见消息链路，前端入口在 `frontend/src/features/chat/`。

## 文件

- `routes.py`：注册 session、chat send、story pane、memory 兼容路由和 export 路由。
- `service.py`：创建/恢复会话、召回上下文、组装 prompt、生成主回复、排队 relationship postprocess。
- `time_awareness.py`：根据上一条消息时间生成轻量时间感上下文。

## 主流程

1. `POST /api/sessions` 以 `visitor_id + character_id` 创建或恢复 session。
2. `POST /api/chat/send` 保存用户消息。
3. chat service 召回 profile/recall memory，读取近期消息、当前 state 和长期 bond。
4. `ContextComposer` 组装 prompt slots。
5. `LlmClient` 返回远程回复，失败时使用 persona-shaped mock reply。
6. assistant 消息保存后立即返回前端。
7. 后台任务交给 `features/relationship/postprocess.py` 处理 memory、state 和 bond。

## API

- `POST /api/sessions`
- `POST /api/chat/send`
- `GET /api/sessions/{session_id}/story`
- `POST /api/sessions/{session_id}/story/refresh`
- `GET /api/sessions/{session_id}/export`

memory 路由仍在 chat 路由文件注册以保持 URL 不变，但处理者是 `RelationshipService`：

- `GET /api/sessions/{session_id}/memory`
- `GET /api/sessions/{session_id}/memory/wait`
- `PATCH /api/sessions/{session_id}/memory`
- `PATCH /api/sessions/{session_id}/memory/items/{memory_id}`
- `DELETE /api/sessions/{session_id}/memory/items/{memory_id}`

## 发送请求与恢复

`POST /api/chat/send` 支持可选 `request_key`。同一会话、同一键和同一规范化文本复用原结果；同键不同文本返回 409。缺少键的旧客户端仍可发送，但不具备跨请求幂等保证。

成功返回原 `ChatResponse`；同键仍处理中返回 HTTP 202 与 `ChatRequestStatus`。同会话另一个活动发送返回 409，不写第二条用户消息。`GET /api/sessions/{session_id}/requests/{request_key}?visitor_id=...` 校验会话归属并返回状态；不存在或归属不符均为 404。

请求记录与用户消息在同一事务创建；回复、结果快照和后处理待办在同一事务提交，模型等待期间不持有事务。启动时将遗留 processing 标为 interrupted，遗留 queued/running 后处理也标为 interrupted；不自动再次调用模型。

明确重试 failed/interrupted 请求时，发送原 request_key、原文本及查询得到的 `retry_attempt`（上次 attempt_id）。复用原用户消息，新的尝试标识阻止迟到结果。若已出现后续用户轮次，则拒绝旧轮次重试。finished 后处理状态只表示执行结束，阶段是否失败以 memory diagnostics 为准。重复获取回复不会重复排队后处理。

前端在发请求前按身份和会话保存恢复记录；网络失败后先查询状态。重新加载会话会核对未确认请求，processing 或查询失败时继续阻止发送；失败或中断时保留原内容供用户明确重试。模型失败仍按原规则返回带来源标记的本地备用回复。本地消息的幂等不代表第三方模型只计费一次。

当前恢复语义适用于单后端进程；同一数据库不应同时运行多个应用进程。本次仅新增 schema_migrations 版本 5 与 chat_requests 表及索引，不移动数据库，不改写已有消息。

## 领域边界

- chat 域不实现 memory 编辑、state 评分或 bond reducer。
- 主回复不能等待 relationship 后处理结束。
- Story Pane 是聊天沉淀出的素材窗口，但章节、版本、事件池和 Novel State 不回写到 chat 状态。
- 角色卡题材和 persona slots 由 composer 使用；chat 域不直接生成或修改角色卡。
