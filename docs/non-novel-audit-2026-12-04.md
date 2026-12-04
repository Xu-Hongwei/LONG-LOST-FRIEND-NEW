# 非小说功能与结构审查（2026-12-04）

基线：`codex/project-improvement` / `b5f5307`。三个智能体分别审查前端、后端、工程结构，主线程运行基线检查并复核发现。未修改业务代码、正式数据，未调用真实模型。小说功能不纳入结论；生产构建仍按项目原有完整入口执行。

## 验证范围与限制

- 非小说前端：47 项测试通过（聊天、请求恢复、角色转换/工坊、记忆编辑）。
- 非小说后端：101 项测试通过（角色、聊天、关系、配置、存储隔离等）。混合测试文件按方法范围筛选，选择逻辑保留在 runtime 脚本。
- 类型检查、生产构建、仓库卫生检查通过。
- 额外复现使用真实组合函数或 Storage/Service、假 API/模型响应与临时 SQLite。
- 本轮未运行真实浏览器点击、移动端布局或真实模型质量测试。组件卸载行为通过代码挂载条件和组合函数生命周期复现，不声称浏览器端到端已验收。
- 以下复现断言描述当前错误行为，不能算作修复后的回归测试。

## 已确认问题

### F1 / P1：并发初始化可能产生重复会话或访客创建错误

位置：`backend/campus_lite/storage_parts/sessions.py:10`、`:21`，`storage_parts/base.py:260`。

访客及会话初始化采用先查询再插入。同一新访客并发 resolve 可产生 `visitors.id` 唯一约束错误；同访客同角色并发创建会话可产生多个 session。审查中 12 轮、每轮 12 线程直接调用 Storage，独立 session 数量为 `[1,3,1,2,2,2,2,2,1,9,2,4]`。该数字是一次运行结果，不是概率估计。同步会话 API 可在线程池中并发执行，多标签页是实际触发场景。

影响：聊天记录分散到不同 session，后续恢复可能只显示其中一份。

建议：数据库层实现原子 get-or-create；访客插入处理冲突，会话用短事务串行完成查询与插入。若新增唯一约束，先处理已有重复数据的迁移规则，不能直接删除历史会话。

### F2 / P1：角色工坊离开页面后丢失未保存草稿

位置：`frontend/src/App.vue:319`、`:116`；`features/characters/useCharacterWorkshop.ts:11`。

工坊通过 `v-else-if` 挂载，离开即卸载；草稿仅在组件内，页面离开保护没有覆盖角色工坊。组合函数填写姓名/bio、销毁并重建后字段为空，符合当前页面挂载方式。

建议：先提供脏草稿离开保护，或将草稿保存在按访客隔离的页面状态中。无需为此引入全局状态框架。

### F3 / P1：较早的记忆保存响应清空后续编辑

位置：`frontend/src/features/relationship/useRelationshipMemory.ts:175`；`ChatMemoryPanel.vue:102`、`:118`。

保存 A 时仍可编辑 B，也可继续修改 A。保存成功后无条件 cancelEditMemory，session 未变就会清空编辑器。实际复现保存 A → 编辑 B → A 返回，B 的未保存草稿被清空。

建议：记录提交的记忆 ID 与草稿版本，仅当当前仍是同一份已提交草稿时关闭编辑；提供可见保存状态。

### F4 / P2：应用人格测试结果覆盖未保存的手动备注

位置：`frontend/src/App.vue:150`，尤其 `:157`、`:160`。

使用 `memoryPane.manual_note`（已保存内容）拼接结果，然后直接赋值给 `manualNoteDraft`。从当前 App 提取实际函数、注入假 patchMemory 执行，确认未保存内容同时从草稿和提交请求消失。

建议：基于当前草稿合并，复用手动备注的同一个保存入口和冲突保护；重复应用同一结果应有明确替换/追加规则。

### F5 / P2：聊天页切换访客后保留旧角色列表

位置：`frontend/src/App.vue:268`；`features/chat/useChatSession.ts:79`、`:90`。

聊天身份切换只 openSession，没有重新加载角色列表。假 API 复现 v1 私人角色 → v2 后，listCharacters 仍仅调用一次；旧私有角色被选中时创建会话失败，新访客角色也无法出现。未发现绕过后端所有权保护。

建议：统一访客切换入口，依次解析身份、更新角色列表、选择有效角色、打开会话；避免 App 按页面分别实现切换规则。

### F6 / P2：有效零值被当作缺失值

位置：`backend/campus_lite/storage_parts/characters.py:225`；`features/relationship/memory.py:29`；`storage_parts/memories.py:174`。

关系四项写入 0，临时库读回默认值 0.3/0.3/0.2/0.6；记忆 importance 存储为 0，列表返回 0.5。原因是 `value or default`，部分后续更新也会重置零。

建议：只对 None/缺字段应用默认值。补零值落库、读回、局部更新测试即可，不增加抽象层。

### F7 / P2：记忆编辑后向量生成失败，旧向量未失效

位置：`backend/campus_lite/features/relationship/service.py:62`；`storage_parts/memories.py:155`。

先更新文本再生成向量，生成失败返回空数组时旧向量保留。临时库和假模型复现 likes apples → hates apples 后，候选仍携带旧内容的 `[1.0, 0.0]` 向量。

建议：文本更新与旧向量失效同事务；新向量落库检查内容版本。失败时降级关键词检索。迟返覆盖风险有代码依据，但本轮未动态验证乱序落库。

### F8 / P2：独立启动前端不必要地依赖 Python

位置：`scripts/start-frontend.ps1:4`；`scripts/dev-common.ps1:15`。

将子进程 CAMPUS_PYTHON 设置为不存在的路径，再启动 frontend -NoLocalConfig，初始化阶段 Get-Command 即失败，Node/Vite 尚未启动。

建议：通用初始化只处理共用配置；在确实需要后端时解析 Python。验证无效 Python 下 frontend/preview 可用、backend 明确报错。

## 可简化的结构

1. **统一身份切换事务**：直接解决 F5，并减少 App、聊天、工坊、人格测试的分散同步规则。
2. **统一编辑保存规则**：解决 F2–F4；保留单一异步协调者，避免拆出互相独立的 busy。不要用一个通用状态机包揽所有功能。
3. **删除无效快照传递**：`features/chat/send.py:165` deepcopy previous_state/previous_bond，经 send_contracts 和调度传入后台，但 `features/relationship/postprocess.py:117` 无条件重新读取覆盖。删冗余任务字段和参数，保留发送时 prompt 读取及锁内最新状态读取。
4. **合并重复记忆 API**：`frontend/src/features/chat/api.ts:36`、`:55`、`:62` 与 relationship/api.ts 重复定义相同操作。以 relationship 为单一实现，兼容调用方可短期 re-export。
5. **诊断展示建立小型契约**：稳定定义 status/user_message_id/stages，把诊断到文案的转换提成纯函数。当前任意字典和多处强转增加修改成本；这是结构建议，不是已确认字段错误。

不建议更换技术栈、重写全部 Storage/LlmClient mixin，或仅按文件长度拆分。

## 测试缺口与执行顺序

现有前端 runner 通过 esbuild 在 Node 中运行组合函数测试，没有实际 Vue 组件挂载或浏览器交互。这解释了为什么 47 项全过仍能发现页面草稿丢失：覆盖层级不同。

建议下一阶段分为三个小批次，每批独立验收：

1. **数据一致性**：F1、F6、F7。验证并发创建唯一性、合法零值、向量失败与迟返。
2. **编辑与身份流程**：F2–F5。验证离开/返回、保存中继续输入、切换编辑对象、切换访客。
3. **必要简化与冒烟**：F8、删除无效参数、收敛重复 API；补 3–5 条真实浏览器冒烟路径，覆盖聊天恢复、角色编辑保存、记忆编辑、访客切换。

前两批修复中可顺带完成直接相关的收敛，但不扩大为框架重写。模型评测继续暂停。

## 本地证据

以下均位于忽略的 runtime 目录，不提交模型输出、密钥或正式数据：

- `runtime/audit_non_novel.py` / `audit-non-novel-backend.log`
- `runtime/audit_non_novel.mjs` / `audit-non-novel-frontend.log`
- `runtime/audit-build.log`
- `runtime/frontend-audit-run.mjs` / `frontend-audit-repro.ts`
- `runtime/audit-profile-note.mjs`
- `runtime/backend-audit-repro.py` / `backend-audit-repro.log`：保存后的再次运行同样确认四类后端问题；会话数量为 `[3,1,2,1,3,1,1,1,3,1,2,5]`，访客初始化 12 轮共出现 5 次唯一约束错误。并发结果随调度变化。

审查结论不是“项目已整体可靠”。上述条目记录审查时的行为，后续修复状态见下节。

## 第一批修复（2026-12-04）

F1、F6、F7 已实现修复：

- 访客与会话 get-or-create 复用现有 `BEGIN IMMEDIATE` 短事务；不增加唯一约束或迁移正式数据，既有重复会话保留，时间相同时按 rowid 稳定选取。
- 关系分数和记忆分值以 None/缺字段判断默认值，保留合法零值；包含提取与局部更新路径。
- 记忆文本与旧向量失效同事务，覆盖手动编辑和提取合并；新向量在事务内核对当前文本后写入。删除后的迟返结果也会被丢弃。这里采用精确文本比对，不增加数据库版本字段；相同文本仍可使用对应向量。
- 新增 `backend/tests/test_data_consistency.py`，9 项针对性回归通过，覆盖并发创建、旧重复记录保留、零值、向量失败、迟返、删除、元数据更新和提取合并。
- 后端完整离线回归 **448 项通过**（86.919 秒），仓库卫生与 diff 检查通过。共享存储影响范围较广，因此运行完整后端回归；这不扩展小说审查或修改范围。本批未改前端，不重复前端构建。

F2–F5、F8 和结构简化仍待后续批次实施。未更改模型配置、调用真实模型或处理正式数据。
