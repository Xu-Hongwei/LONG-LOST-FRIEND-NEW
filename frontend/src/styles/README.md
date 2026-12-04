# 样式归属与加载顺序

`main.ts` 只导入 `styles.css`。该文件是有序入口，八个文件保持原全局样式中的声明顺序，均随入口加载。不要在页面组件中重复导入这些文件。

| 顺序 | 文件 | 维护范围 |
| --- | --- | --- |
| 1 | `styles/base.css` | 全局字体、重置、基础 shell、导航、字段与角色列表 |
| 2 | `features/characters/workshop.css` | 角色工坊表单、生成状态、预览和操作区 |
| 3 | `styles/page-shells.css` | 左栏角色说明、人格画像、聊天/测试/专注模式页面容器 |
| 4 | `features/novel/legacy.css` | 旧工坊、画布、章节编辑与历史；包含历史共享规则，例如 `.ghost.danger` |
| 5 | `features/relationship/personalityTest/panel.css` | 人格测试题目、结果与弹层 |
| 6 | `styles/chat-and-context.css` | 聊天、关系、记忆与上下文面板，以及按钮、表单等共享控件；保留旧章节长度面板规则的位置 |
| 7 | `styles/animations.css` | 跨页面使用的动画 |
| 8 | `styles/responsive.css` | 1040px/760px 下的跨页面网格、容器和控件覆盖 |

文件归属不等于 CSS 作用域。现有选择器和共享控件具有跨组件依赖，不能仅凭文件位于 features 下就改成延迟加载或 scoped 样式。响应式规则需要最后加载；未来移动规则时同时检查选择器使用位置、优先级及覆盖顺序。当前共享规则保留集中维护，不把 `.ghost`、表单等通用规则复制到各页面。

v2 工作区、事实编辑器和旧章节编辑器已有 scoped 样式，继续由各组件维护。v2 根容器在桌面占据 shell 第二列，在 760px 以下必须恢复 `grid-column: auto`，与 shell 单列断点一致。覆盖应放在基础规则之后，否则会被同优先级的后置规则覆盖。

本次纯拆分按原顺序拼接逐字符一致，且生产 CSS 与拆分前逐字节一致；之后仅对 v2 窄屏网格增加了单独修复。全局入口 CSS 体积保持不变，此调整改善维护边界，不宣称减少首次加载量。验证记录见 `docs/project-improvement-tasks.md`。
