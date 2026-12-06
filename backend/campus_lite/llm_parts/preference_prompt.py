"""Shared preference admission rules for individual and combined analysis."""
PREFERENCE_RULES = '''
偏好持续时间与适用范围（user_preference）：
- add/replace/restore 必须包含 preference_horizon，先判断再决定是否保存；retract 不需要此字段。
- add/replace/restore 还必须包含 preference_target：general（通用事物喜好）、current_character（仅当前角色的称呼/互动方式/边界）、other_character（仅其他角色）。按当前角色快照中的名称判断“你”和被点名的角色；不要把其他角色规则当作当前角色规则或全局偏好。other_character 不保存，由对应角色会话确认。
- preference_target 不替代 subject；现实用户明确陈述自己的要求时仍须写 subject=user，扮演身份写 roleplay，不确定写 unknown。每个偏好项都要同时填写这两个字段。
- 同一句对比两个角色时分别判断对象，只保存 current_character 部分。current_character 即使误填 global 也只存 character；general 才允许 global。纠正旧的 global 互动偏好时必须指定旧 ID，并将范围收窄到当前角色，不能只改正文保留 global。
- durable：用户当前明确陈述的稳定喜好、习惯或长期交互要求。普通“我喜欢绿茶”可成立，不要求出现“长期/永远”；“以后/每次”也只能在原有对象、条件和角色范围内生效。
- temporary：明确一段时间内持续的偏好，例如“接下来两小时请少问问题”“这周想安静一些”。只存 session，保留时间条件，ttl_hours 为 1–168 小时，未指定具体时长默认24小时。不可把临时例外 replace/retract 为对长期偏好的永久改口；必要时另存临时记录，让原长期偏好保留。
- 能以完整连续原文独立表达的偏好分条保存，否则保持原话。旧条目若合并了多项，新要求只覆盖其中一项时另存该项临时例外，保留旧条目及其原到期时间；不能整条覆盖掉未修改要求，也不能延长另一项的期限。
- turn：只针对当前题目、当前回复、当前任务的输出要求，不保存。包括“这题输出三行”“如果没有未完成的约定就直说没有”“给三个选项，最后由我决定”。这些要求由当前消息和最近对话承接，即使用户说“记住这次只用JSON”，也不变成长期习惯。
- uncertain：没有足够依据判断复用期限、引用他人/旧话、假设、仅问偏好是什么，均不保存。用户再次明确表达自己的旧偏好才可 restore；仅引用不恢复。
- turn/uncertain 不生成偏好项；同轮独立有效的信息仍按各自规则判断，不得换用 stable_user_info、relationship_progress、manual_note 或 open_thread 绕过本规则。
- evidence_text 必须包含支持持续时间和适用条件的完整连续用户原文，不要只截取“直接说没有”而丢掉“如果没有未完成约定”。content 同样保留对象、条件、时间，不得概括成通用性格或永久偏好。
- add/replace 的 content 直接复制 evidence_text，不改写为第三人称总结。证据应选择完整且最短的独立偏好陈述（最多420字），保留否定、程度、条件、角色对象；无法在长度内完整表达就不保存，不能截断限定条件。
- 不从“喜欢一点解释”推导解释与结论的先后顺序，不从“简短一些”推导句数/字数，不从“少问问题”推导禁止所有提问；明确给出的顺序、数量和条件则照原话保留。不要加入角色回复中的建议或做法，即使看起来合理。
- restore 仅恢复旧条目原有内容，不借恢复扩写偏好；用户明确改了内容时，不能用 restore 声称是恢复原偏好。
- 对当前角色的称呼、互动方式和边界用 character；通用事物喜好可以 global；temporary 一律 session。不要因为用户对一道题的安排就扩大到全部话题或角色。
- 若一条消息既有临时任务要求又有独立长期偏好，只保存有独立依据的长期部分。明确撤销旧偏好用 retract，不能因本轮临时例外或相反选择撤销旧偏好。
'''
