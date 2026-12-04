# Chat 后端域

chat 域负责会话和用户可见消息链路，前端入口在 `frontend/src/features/chat/`。

## 文件

- `routes.py`：注册 session、chat send、story pane、memory 兼容路由和 export 路由。
- `service.py`：创建/恢复会话、导出与 Story Pane；组装发送依赖，发送兼容入口只委托。
- `send.py`：`SendMessage` 负责请求领取、重放、上下文、主回复与原子提交；`ChatPostprocessRunner` 负责已提交任务的后处理状态，不依赖 HTTP 框架。
- `send_contracts.py`：发送结果、具名后处理任务、空消息及资源不存在的业务错误。
- `send_http.py`：将业务错误映射为 HTTP 错误，提交后登记 BackgroundTasks；登记失败单独记录，不撤销已提交回复。
- `time_awareness.py`：根据上一条消息时间生成轻量时间感上下文。

## 主流程

1. `POST /api/sessions` 以 `visitor_id + character_id` 创建或恢复 session。
2. `POST /api/chat/send` 通过发送用例领取请求并保存用户消息；重复请求返回已有状态或回复。
3. 发送用例召回 profile/recall memory，读取近期消息、当前 state 和长期 bond。
4. `ContextComposer` 组装 prompt slots。
5. `LlmClient` 返回远程回复，失败时使用 persona-shaped mock reply。
6. assistant 消息、回复快照和后处理待办在同一事务提交；用例在提交成功后返回响应与具名任务。
7. HTTP 适配登记后台任务后返回前端，后台通过 `ChatPostprocessRunner` 交给 `features/relationship/postprocess.py` 处理 memory、state 和 bond。主回复不等待分析结束。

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

## 发送用例与任务交接（R1）

非 HTTP 调用使用 `service.sender.execute(payload)`，返回 `SendOutcome`：`response` 为 ChatResponse 或 ChatRequestStatus，`postprocess` 仅在新回复提交成功时存在。调用方负责将该任务交给 `service.postprocess_runner.run`；本地用例不启动后台工作。HTTP 路径仍使用 `service.send_message(payload, background_tasks)`，由适配器完成交接；处理中返回值现在是有类型的 ChatRequestStatus，HTTP JSON 与状态码保持不变。

后处理任务不携带旧 state/bond 快照；关系服务取得会话锁后读取数据库中的最新状态，避免与发送时用于 prompt 的状态混淆。轮次顺序和锁内重读保持不变。

任务使用具名字段及上下文副本，避免多位置参数错配、返回响应修改影响延后执行。runner 仍按原规则在会话锁内读取已提交的最新关系状态，不改关系算法或原有排序。事务中只构建任务数据，提交成功后才将任务交出；回滚和重放均不会登记新任务。

登记失败时记录日志，原子更新独立的 `postprocess_status=failed` 与会话诊断 `reason=registration_failed`，只持久化错误类型。回复及其快照保持成功，重放不重新登记。原响应中的 queued 是提交时的快照，当前状态以请求查询及后处理诊断为准。若连失败记录也无法落库，异常继续上抛，已提交回复仍可查询／重放，未落库的失败记录不伪装为成功；启动时仍按原策略将遗留 queued/running 标为 interrupted。此改造没有增加自动重试或持久化任务队列。

## 领域边界

- chat 域不实现 memory 编辑、state 评分或 bond reducer。
- 主回复不能等待 relationship 后处理结束。
- Story Pane 是聊天沉淀出的素材窗口，但章节、版本、事件池和 Novel State 不回写到 chat 状态。
- 角色卡题材和 persona slots 由 composer 使用；chat 域不直接生成或修改角色卡。
