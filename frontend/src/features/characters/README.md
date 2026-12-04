# Characters 前端域

角色工坊负责用户自建 AI 角色。保存后的自建角色仍是标准 `CharacterCard`，会进入聊天、relationship、memory 和 novel 链路。

## 文件

- `api.ts`：自建角色创建、更新、删除和 AI 草稿生成。
- `draft.ts`：无 Vue 或网络运行时依赖的角色卡→表单、保存请求、补全模板、重写锚点和生成结果规范化；题材标签及分组也在此维护。
- `useCharacterWorkshop.ts`：持有唯一的响应式草稿与请求代次，协调模板选择、AI 扩写、保存和删除，不再内嵌字段转换规则。
- `CharacterWorkshopPanel.vue`：角色工坊页面编排、模板列表和 AI Draft 面板。
- `CharacterForm.vue`：标准角色卡表单。

内置角色只作为模板展示，不在前端直接编辑或删除。

## 数据转换与异步所有权（R3）

`cardToDraft` 返回新的表单值，由协调层通过 Object.assign 更新既有 reactive 对象，组件绑定不变。`draftToWritePayload` 保留保存时的空字段与完整默认值；`currentDraftTemplate` 省略无信息的占位值；`rewriteDraftTemplate` 只保留名字与题材锚点。三者语义不同，不合并为一个通用映射。`prepareGeneratedCard` 以新对象补齐题材，避免修改 API 返回对象。

生成、保存、删除仍共用一个 requestId 和 busy 状态，不拆成相互独立的请求状态。身份／选择变化和 scope 销毁会使旧请求失效；旧结果不能安装到新草稿，也不能解除新请求的 busy。生成过程中表单内容发生变化时保留作者输入，不载入生成结果。保存失败保留当前草稿；保存成功只更新 ID，不用返回卡覆盖等待期间继续输入的字段。

组件的草稿类型和题材标签直接从 draft.ts 导入。模板、页面布局、API URL、请求和响应字段均保持兼容。本轮不改写浏览器未保存草稿的持久化策略，也不新增自动保存或请求重试。

## AI 扩写模式

角色工坊支持两种 AI 草稿模式：

- `complete`：补全润色。参考当前表单已有内容，尽量填补空字段并保留用户已写设定。
- `rewrite`：整卡重写。只保留名字、题材和用户一句话核心，允许大幅重写整张角色卡。

AI 草稿请求会携带 `setting_type`、`setting_notes` 和当前 template。返回结果填入表单，但用户仍可手动编辑所有文本字段。

## 题材类型

角色卡包含 `setting_type` 和 `setting_notes`。题材用于聊天 prompt、角色草稿、小说项目和故事素材转译。校园轻伴只是 `campus` 题材模板，不是无 scenario 角色的默认世界观。

当前题材类型包括：

- `campus`
- `modern_daily`
- `workplace`
- `xianxia_wuxia`
- `urban_fantasy`
- `mystery`
- `sci_fi`
- `historical`
- `fantasy_adventure`
- `custom`

## 可编辑内容

表单覆盖稳定角色卡核心字段：

- 基础设定：名字、定位、一句话、性别、强调色、题材补充、简介。
- 人格与关系：性格底色、场景语境、说话风格、关系节奏、开场白、喜欢、不喜欢、边界、反模式。
- 默认故事素材包：可转译场域、事件模式、关系钩子、角色意象、避免套用。
- 行为策略：主动程度、动作密度、动作风格、安慰方式、追问方式、记忆方式。
- 声音样例：句式节奏、标志动作、避免项和样例台词。

`story_seed_pool` 只是角色默认灵感素材。创建小说时可以被项目化转译，不应直接锁死某本小说的剧情。
