# 非小说真实使用验收（2026-12-04）

基线提交：`76ee6f1`，分支 `codex/project-improvement`。本轮由三个智能体分别测试角色工坊、聊天与记忆、恢复与访客切换；主线程补测人格结果弹窗并复核截图。只记录发现，不修改业务代码。

## 范围与证据性质

- 真实 Edge 浏览器，四个独立会话，独立合成 SQLite 数据库 `runtime/ux-acceptance/synthetic.db`。没有操作正式数据、调用真实模型或测试小说功能。
- 桌面流程及 390×844 窄屏实际操作。窄屏结论来自浏览器视口模拟，不等同于实体手机或软键盘验收。
- 正常请求使用本地真实后端；角色生成/聊天使用本地兜底。503 和响应丢失由浏览器拦截器注入，以下明确区分故障注入与正常流程。
- 已关闭四个专用浏览器会话及共享测试服务；合成数据和本地证据保留在忽略目录。
- 本轮验证的是操作流程、反馈和恢复能力，不评价模型生成质量。已验证页面刷新恢复，未单独验证关闭浏览器后使用同一持久化浏览器资料重新打开。

## 优先修复的问题

### U1 / P1：工坊同页替换会静默丢失未保存草稿

填写姓名和简介后点击“空白角色”，输入直接清空；重新填写后点击模板“复制”，草稿被模板覆盖。两次均无确认。上轮已保护的是跨页面/访客离开，这次发现的是同页替换入口遗漏。

位置：`frontend/src/features/characters/CharacterWorkshopPanel.vue:66`、`:172`、`:186`；`useCharacterWorkshop.ts:48`、`:57`、`:66`。

建议：空白、复制、编辑另一角色等替换入口统一检查当前脏草稿；取消后保留内容。内部初始化和成功删除后的重置应与用户主动替换区分，避免重复确认。

证据：`runtime/ux-characters-flow.js`，实际浏览器断言确认两次替换没有确认框。

### U2 / P1：单条记忆编辑中切角色，未保存输入静默丢失

编辑已有记忆，输入新内容但不保存 → 切另一角色 → 切回，确认框为 0，恢复旧内容，新编辑丢失。手动备注草稿在准确等待切换完成后可以保留，不把它误报为同一问题。

位置：`frontend/src/features/relationship/useRelationshipMemory.ts:125` 的会话 watcher 无条件取消编辑。

建议：为单条记忆增加离开保护，或按访客/会话/记忆 ID 保留草稿；覆盖角色切换、访客切换和刷新，策略与其他编辑器一致。

证据：`runtime/ux-memory-flow.js`；[切回后的状态](../output/playwright/ux-memory-after-unsaved-switch.png)。

### U3 / P2：角色生成失败会破坏窄屏布局

390×844 正常页面 scrollWidth=390；注入角色生成 503 后变为 417。生成区挤到约 x=250 的窄条，错误提示距当时视口 top≈2811px，看不到失败原因。

位置：`frontend/src/features/characters/workshop.css:388`，错误节点仍使用 `grid-column: 2`，在单列布局产生额外列；`CharacterWorkshopPanel.vue:189` 为错误节点。

建议：错误布局跟随当前列数，生成错误靠近生成按钮显示；验证 390 宽度下成功、加载、失败三种状态均不横向溢出。

故障注入证据：`runtime/ux-characters-failure.js`；[正常布局](../output/playwright/ux-characters-mobile.png)、[失败布局](../output/playwright/ux-characters-generation-failed.png)。主线程已查看失败截图。

### U4 / P2：角色列表加载失败后缺少明确重试入口

切访客时将角色列表 GET 注入 503，旧角色和会话正确清空，但聊天头部依赖 activeCharacter，连“重新加载”按钮一起消失。页面只提示“请查看运行日志”；无会话时 Save note/Freeze 仍看似可用，点击实际无效。再次点击已选中的“聊天”导航可以恢复，但入口不明确。

位置：`frontend/src/features/chat/ChatPanel.vue:36`、`useChatSession.ts:83`；`frontend/src/lib/apiClient.ts:16`；`frontend/src/App.vue:124`。

建议：无会话错误状态独立提供“重试加载”，写入按钮同时受会话有效性约束。普通用户文案描述下一步操作，技术细节可展开。

故障注入证据：`runtime/ux-recovery-failures.js`；[无重试入口](../output/playwright/ux-recovery-no-retry.png)，主线程已查看。

### U5 / P2：角色与记忆删除缺少确认或撤销

- 自建角色保存后点击“删除”，立即从库中消失，无确认或撤销。后端是软删除，不应描述为永久物理清除，但产品没有可见恢复入口。
- 单条记忆点击 Delete，实际硬删除；浏览器记录 dialogs=0、remaining=0、undoButtons=0。

位置：`frontend/src/features/characters/CharacterWorkshopPanel.vue:30`、`:170`，`useCharacterWorkshop.ts:149`；`frontend/src/features/relationship/ChatMemoryPanel.vue:122`、`useRelationshipMemory.ts:199`。后端分别为 `storage_parts/characters.py:95` 和 `storage_parts/memories.py:223`。

建议：先提供包含目标名称/内容的明确删除确认，或实现真正可恢复的撤销；不要只弹成功提示冒充撤销。

证据：`runtime/ux-characters-delete.js`、`runtime/ux-memory-delete.js`；[角色删除后](../output/playwright/ux-characters-after-delete.png)、[记忆删除后](../output/playwright/ux-memory-after-delete.png)。

### U6 / P2：人格结果弹窗未限制键盘焦点，会误触底层重置

完成 20 题 → 关闭结果 → 点击“查看结果” → Tab，焦点进入弹窗背后的“重新测试”；Enter 直接清空答案，弹窗关闭，页面变为“还差 20 题”。另行验证 Escape 不关闭弹窗。

位置：`frontend/src/features/relationship/personalityTest/LoveTestPanel.vue:85`，普通 div/section 弹层没有焦点进入、焦点约束、返回焦点及键盘关闭处理。

建议：使用可靠的模态对话框行为，开启时聚焦内部控件，禁止背景交互，关闭后返回触发按钮，并提供 dialog 语义。不要仅添加 aria-modal 而遗漏实际焦点行为。

证据：`runtime/ux-overview-keyboard-reset.log` 明确记录 `insideModal=false`、`modalRemaining=0`、`resetVisible=1`；`runtime/ux-overview-keyboard.log` 记录 Escape 未关闭。主线程真实操作复现。

## 体验建议与既有限制

- **窄屏聊天入口较远**：390×844 下无横向溢出，但导航与角色栏占据约90vh，聊天区域 y≈759.6，记忆区域 y≈1519.2。滚动后可以操作，不是功能不可用。建议窄屏折叠角色列表，优先呈现当前对话。位置 `frontend/src/styles/responsive.css:322`；[首屏截图](../output/playwright/ux-memory-mobile.png) 已查看。
- **调试信息默认展示过多**：Analysis、skipped、llm_not_configured、Prompt Stack 等直接面向普通用户。建议保留高级诊断入口，默认显示清楚的中文状态。技术信息对调试有用，不建议删除诊断能力。
- **未发送聊天草稿刷新丢失**：实际刷新无离开提示，内存草稿清空。这是已有文档说明的边界，不列为新回归；后续可选择离开提示或持久化恢复。
- **人格弹窗关闭按钮不醒目**：窄屏截图中浅色 Close 落在浅色图片上，对比不足；可与 U6 同批改进。[结果弹窗](../output/playwright/ux-overview-result-mobile.png)。

## 已通过的流程

1. 角色本地兜底生成 → 作者编辑姓名/简介 → 真实保存 → 开始聊天。
2. 连续两轮本地兜底聊天、Freeze/Unfreeze、单条记忆保存。
3. 手动备注未保存草稿跨角色切换后保留。
4. 记忆 PATCH 注入 503 后保留输入并显示失败提示；实测提示在屏幕内。
5. 已发送聊天、访客身份在页面刷新后恢复。
6. **提交成功但响应丢失**：后端真实保存后截断 POST 响应，并让第一次回执查询失败；客户端保留输入并阻止直接重复发送。恢复网络后重新加载能确认已保存回复，用户消息仅一条，确认后的输入清空。
7. 人格测试20题完成、窄屏结果可滚动查看、导出 PNG 成功。已打开实际导出图检查，内容完整；图片装饰的裁切不作为功能故障。

## 建议实施顺序

第一批修 U1、U2、U5：统一替换/离开/删除时的用户输入保护，补真实组件操作回归。第二批修 U3、U4：让失败状态可见、布局稳定、能明确重试。第三批修 U6 与窄屏导航、诊断文案展示。

保持现有技术栈。此次发现不支持继续大规模拆文件，也不需要重新开启模型评测。以上仍是验收发现，尚未实施修复。

## 第一批修复（2026-12-06）

U1、U2、U5 已落实：

- 工坊用户操作通过 requestStartBlank/requestUseTemplate/requestEditCharacter 检查脏草稿后才替换；初始化、访客切换后的内部重置和删除成功后的清理继续走内部入口，避免重复确认。
- 单条记忆未保存编辑按会话缓存在当前页面，切换角色/访客后切回可恢复编辑器与草稿；保存旧请求的迟到结果不能清空缓存中的后续输入。刷新或关闭时若当前或缓存中仍有编辑草稿，会提示离开。没有增加自动保存或刷新后的持久化恢复。
- 角色删除确认包含角色名；记忆删除确认包含内容及无法撤销说明。取消确认不发送删除请求。仍保留原后端软删除/硬删除语义，没有迁移或处理正式数据。

验证：新增4项回归，前端 **140 项测试通过**，类型检查和生产构建通过；实际 Edge 页面验证同页空白/复制取消保留内容、角色/记忆删除取消不发请求、记忆草稿跨角色切回恢复。测试使用合成数据库、本地兜底，浏览器与测试服务已关闭；后端无修改，不重复后端全量测试。

本地证据：`runtime/ux-protection-tests.log`、`runtime/ux-protection-build.log`、`runtime/ux-protection-browser-results.log`、`runtime/ux-protection-browser.js`、`runtime/ux-protection-character.js`。

U3（窄屏失败布局）、U4（失败重试入口）、U6（人格弹窗键盘行为）仍未修复；窄屏导航和诊断文案优化仍为后续事项。

## 第二批修复（2026-12-06）

U3、U4、U6 已完成：

- 角色工坊按操作区分错误来源，生成错误靠近生成按钮显示；其他错误跨现有网格列，避免在单列布局制造第二列。390×844 实测 scrollWidth=390，生成错误距按钮约36像素，注入503后布局稳定。
- 聊天头部不再依赖已有角色才显示。无角色时提供“重试加载”，重新解析身份、拉取角色并打开会话；已有角色时重载当前会话。加载期间防止重复重试；无会话时记忆写入与导出按钮禁用。实际注入角色列表503，恢复服务后直接点击重试成功。
- 人格结果使用原生 dialog/showModal 隔离背景，关闭按钮自动聚焦，补充 Tab/Shift+Tab 首尾循环；Escape 关闭后返回触发按钮。关闭按钮改为深底白字。实际完成20题后验证多次键盘循环、Escape、重新打开及答案保留，不再误触底层重新测试。

验证：新增2项重试回归，前端 **142 项通过**；类型检查与最终生产构建通过。真实Edge窄屏注入错误与弹窗键盘流程通过，导出PNG成功并打开检查内容完整。后端无改动，不重复后端测试。无真实模型或正式数据操作；专用浏览器与测试服务已关闭。

证据：`runtime/ux-feedback-tests.log`、`ux-feedback-build.log`、`ux-feedback-retry.log`、`ux-feedback-layout.log`、`ux-feedback-dialog.log`；对应浏览器脚本保存在同目录。截图/导出位于 `output/playwright/ux-feedback-*`。

本轮U1–U6已按上述范围处理。窄屏导航折叠、诊断文案精简、未发送聊天草稿刷新恢复仍是后续体验事项，不视为已完成。
