# 角色草稿生成

角色生成的流程、草稿清洗与补全规则归属本目录。角色保存仍通过原 HTTP 写入接口及存储实现，生成用例不保存角色。

- `draft.py`：`GenerateCharacterDraft` 编排核心字段与风格素材两次并行请求，合并结果并返回独立的 ModelResult。`DraftModel` 只声明提供方是否可用、提供方名称和一次文本模型调用。
- `draft_parsing.py`：纯 JSON 解析与字段规范化，保留原有围栏／对象提取、字段上限、性别、动作密度及素材清洗行为。
- `draft_policy.py`：纯字段筛选、重写锚点、回退卡及补全规则；不依赖模型、数据库或 HTTP。

调用链为 `/api/characters/draft` → `model_result(llm, 'generate_character_draft', ...)` → LlmClient 的兼容委托 → 独立用例 → 模型传输接口。现有 generate_character_draft 值接口、generate_character_draft_result 结果接口和被注入的旧值接口继续可用。用例自身不继承 LlmClient，也不依赖 analysis/parsing mixin；测试可直接传入只满足 DraftModel 的替身。

有效的两段系统提示词、用户提示词、两路并行、60000ms 默认单路超时、JSON 输出格式、0.55 温度和 remote/partial/fallback 诊断保持原样。`CHARACTER_DRAFT_TIMEOUT_MS` 环境变量仍在模块加载时读取；超时执行由既有模型传输负责。原来没有调用方的单请求 `CHARACTER_DRAFT_STRUCTURED_PROMPT` 已移除，不再维护闲置的第三套提示词。

补全模式继续保留可用模板内容，重写模式只传角色名、题材与题材补充锚点；单路失败继续保留另一路结果并以本地规则补齐，全部失败返回本地草稿。取消会传播到并行请求，不改写为 fallback。规则只有一份实现，原 mixin 中不保留草稿生成或清洗副本；私有 helper 的仓库内测试已迁到对应纯函数。

本轮不改前端工坊状态、角色保存协议、模型配置或真实生成质量，不增加重试与新模型调用。记忆、状态与关系分析仍留在原分析模块；本目录不依赖这些业务。
