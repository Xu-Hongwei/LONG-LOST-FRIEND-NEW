# Relationship 后端域

relationship 域维护聊天中的长期关系上下文：memory、短期 state、长期 bond、relationship events 和 turn 后处理。

## 文件

- `memory.py`：memory 列表、profile/recall、hybrid ranking、提取写入、embedding 存储和 pane 组装。
- `memory_policy.py`：无 I/O 的主体/范围、有效期与状态规则；存储和应用层共同使用。
- `memory_retrieval.py`：关键词/向量统一评分、向量有效性检查和有界候选选择。
- `state.py`：当前 session 的角色即时状态读取与写入，保留原服务入口。
- `state_policy.py`：无 I/O 的基准、短期状态有效期、数值限幅、行为派生和提示词转换。
- `../../persona_policy.py`：主回复与状态分析共用的约束优先级及角色约束输入。
- `bond.py`：`visitor_id + character_id` 的长期关系档案、事件 reducer、condition settling 和阶段迁移规则。
- `postprocess.py`：主回复返回后的分阶段分析任务。
- `service.py`：memory pane 读取、等待、冻结、manual note、memory 编辑和删除。

## 后处理流程

每次 chat send 返回后，后台按阶段处理：

1. `memory`：抽取可复用记忆，必要时更新 summary 和 embedding。
2. `state`：模型更新 mood、focus、energy、短期 resonance 和 evidence；tone、distance、behavior 由当前角色卡与本地规则派生。
3. `bond`：抽取关系事件，再由本地规则更新长期阶段、trust、closeness、boundary safety、condition 和关系档案文本。

三个阶段独立记录 diagnostics；某一阶段超时或失败时整体状态可为 `partial`，已经成功的阶段不回滚。

## 数据边界

- global / character / session memory scope 不混用。
- state 属于当前 session。
- bond 属于 visitor 与角色组合，不属于单条消息。
- relationship event 记录明确证据和本地 delta，供 diagnostics、回放和阶段迁移使用。
- prompt 给主回复的是 behavior-facing state/bond 文本，不是原始评分。
- state 的 resonance 是短期互动值；bond 的 resonance baseline 是长期关系值，允许长期基线落后于当前会话热度。

## 记忆召回

`Storage.iter_recall_memories` 先按访客、角色/会话范围和生命周期过滤，再以每批 128 行流式读取；只连接请求指定提供方的向量。`MemoryService.recall` 将全部有效候选交给统一评分器，按最终混合分数选出至多 limit 条不同内容，不再先按重要度截取 200 条向量或少量 FTS 命中。

重要度、置信度、类型、范围仍参与排序，但不会阻止低重要度记录参与相关性比较。没有有效正向语义信号时使用关键词权重；无向量、格式错误、非有限数值、零向量、维度不匹配时保留关键词检索能力。无关画像不作为召回补位，长期画像仍由独立的 profile 入口提供。

扫描维护两组各至多 limit 条的最佳候选（关键词/混合权重），同范围、类型、内容只保留评分最高的一条；最后按当前是否有正向语义信号选组。同分以更新时间和 ID 等字段稳定排序。原存储层 FTS 搜索和另一套文本评分已移除，FTS 表及写入同步暂留以兼容已有数据库和回退版本。直接读取向量候选的辅助方法默认不再隐含 200 条上限；生产召回使用流式入口。

这是本地精确扫描，计算量随可见有效记忆条数及向量维度增长，尚不是近似向量索引。2026-12-06 本机合成测试：1024 维、1000/5000 条的三次中位数约 276/1371 ms；不含远程 embedding 或生成耗时，不能作为生产延迟保证。

## 人格约束与短期状态

角色身份、明确边界、反模式与用户当前拒绝优先；在这些约束内先回答当前意图，再参考长期关系与记忆，最后参考短期心境。短期热度和长期熟悉阶段都不等同于亲密许可；会话备注、摘要和历史对话也不能直接改写角色卡。通用句数是闲聊默认值，不强制所有角色亲近或阻止必要的详细回答。

状态模型只输出 mood、focus、energy、resonance_delta、evidence 五个字段，输入包含真实角色边界、语气、节奏和互动规则。旧输出中的 tone/distance/behavior 不再采纳；存量状态读取时同样按当前角色卡重新派生。原有 API 字段保留，前端无需迁移。短期 resonance 不再控制亲密程度或记忆权限；主回复只接收描述性心境、关注点及派生节奏，不接收模型写出的行为命令或 evidence。

状态按来源用户消息时间生效 24 小时，到期读取时恢复当前角色基准，不回写刷新时间，也不改变 bond。缺失、非法或超前超过 5 分钟的时间戳按失效处理。空评分不延长有效期；迟到的后处理不会把很早的情绪当作刚发生。24 小时是当前明确的产品默认值，并非经真实模型实验确定的最佳值。持续对话重新观察到的心境会更新有效期。

主回复预算优先裁掉短期状态，角色反模式和避免口吻放入必须保留的边界槽。优先级提示并不构成语义正确性的程序证明；mood/focus 仍是模型文本，角色卡内部的自然语言矛盾与实际遵循率需固定场景评测。

## 结构化关系抽取

bond 不接受大模型直接输出关系分数或阶段。当前链路是：

1. 大模型只抽取 JSON：`{"events":[...]}`。
2. 事件只允许包含 `event_type`、`evidence_grade`、`evidence_text` 和来源信息。
3. 本地校验证据等级、证据文本、聊天上下文落点和重复事件。
4. 本地 reducer 按固定权重更新 `trust_level`、`closeness_level`、`boundary_safety`。
5. 本地根据历史事件、维度阈值和冻结状态判断阶段迁移。
6. 被采纳的事件写入 `relationship_events`，供 diagnostics、回放和后续阶段证据使用。

抽取器不得输出 `score`、`delta`、`stage`、`familiarity_stage`、`resonance` 或自由数值 `confidence`。

## 关系维度与阶段

新 bond 默认值：

| 字段 | 默认值 | 含义 |
| --- | ---: | --- |
| `trust_level` | `0.30` | 用户对当前角色的长期信任基线 |
| `closeness_level` | `0.20` | 长期靠近和共同关系感 |
| `boundary_safety` | `0.60` | 当前关系里边界是否被稳妥对待 |

`resonance_base` 继续表示长期默契基线，不等同于 `closeness_level`，也不是好感度。

阶段：

| `stage_code` | 展示文本 |
| --- | --- |
| `initial` | 初识 |
| `familiar` | 逐渐熟悉 |
| `trusted` | 建立信任 |
| `close` | 稳定靠近 |

condition 表示最近关系气候，不替代长期阶段：

| `condition_code` | 展示文本 | 触发 |
| --- | --- | --- |
| `steady` | 稳定 | 默认状态 |
| `warming` | 升温中 | 当前轮出现被采纳的正向事件，且关系未冻结 |
| `guarded` | 有保留 | 当前轮出现 `negative_feedback` |
| `strained` | 关系受损 | 当前轮出现 `boundary_violation` |
| `repairing` | 修复中 | 当前轮出现 `repair` |

`warming` 和 `repairing` 可在稳定无事件轮次后回到 `steady`；`guarded` 和 `strained` 需要明确 repair。

## 事件与证据等级

允许的关系事件：

- `shared_context`
- `preference_confirmed`
- `trust_signal`
- `emotional_disclosure`
- `boundary_respected`
- `negative_feedback`
- `boundary_violation`
- `repair`

证据等级：

| Evidence grade | 本地处理 |
| --- | --- |
| `explicit` | 采纳，映射 `local_confidence = 0.95` |
| `strong` | 采纳，映射 `local_confidence = 0.85` |
| `contextual` | v1 不计分，进入 diagnostics |
| `weak` | v1 不计分 |

额外采纳规则：

- 没有 `evidence_text` 的事件拒绝。
- `evidence_text` 必须逐字出现在当前用户消息中，并与实际来源消息绑定；不能只靠模型总结或重复使用历史证据计分。
- `trust_signal` 必须来自用户明确表达，助手承诺或安慰自己不能算。
- 坏 JSON 按空事件处理；无关系价值的轮次应表现为 bond succeeded 但不更新。

## 权重、限幅与阶段迁移

事件权重：

| Event | Trust | Closeness | Boundary Safety |
| --- | ---: | ---: | ---: |
| `shared_context` | `+0.01` | `+0.02` | `0` |
| `preference_confirmed` | `+0.01` | `+0.01` | `+0.01` |
| `trust_signal` | `+0.04` | `+0.01` | `0` |
| `emotional_disclosure` | `+0.03` | `+0.03` | `0` |
| `boundary_respected` | `+0.02` | `0` | `+0.04` |
| `negative_feedback` | `-0.03` | `-0.02` | `-0.02` |
| `boundary_violation` | `-0.05` | `-0.03` | `-0.08` |
| `repair` | `+0.02` | `+0.01` | `+0.03` |

每轮限幅：

| Dimension | 负向下限 | 正向上限 |
| --- | ---: | ---: |
| `trust_level` | `-0.08` | `+0.05` |
| `closeness_level` | `-0.06` | `+0.05` |
| `boundary_safety` | `-0.10` | `+0.04` |

阶段迁移由本地 reducer 判断：

- `initial -> familiar`：trust 和 closeness 达阈值，历史中至少 2 个被采纳的正向事件。
- `familiar -> trusted`：trust 和 boundary safety 达阈值，历史中存在 `trust_signal` 或 `boundary_respected`。
- `trusted -> close`：三维都达阈值，最近事件稳定正向，且没有未修复冻结。

v1 不自动降级阶段；负向事件通过三维值、condition 和 `progression_frozen` 表达。

## Diagnostics

bond diagnostics 应能说明：

- 抽取到多少事件。
- 采纳和拒绝了多少事件。
- 拒绝原因，例如证据等级、上下文不匹配或重复证据。
- 本轮 `applied_delta`。
- 阶段和 condition 是否变化。
- 是否处于 `progression_frozen`。

前端只展示阶段计数和 reducer 变化；事件 payload 保持在后端 diagnostics 和 `relationship_events` 中。

## 修改原则

- memory 写入保持保守，避免把一次性推断写成长久事实。
- state 调整短期互动节奏；bond 只接受长期价值变化。
- 大模型只抽取关系事件和证据等级；分数、限幅和阶段迁移由本地 reducer 决定。
- stage diagnostics 在 `postprocess.py`，远程分析调用和每阶段 timeout 在 `llm_parts/analysis.py`，不要把排错入口混在一起。
- 修改 memory recall 时同时检查 pane diagnostics、prompt assembly 和存储候选来源。
