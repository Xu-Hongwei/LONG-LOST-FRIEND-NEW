"""Shared preference admission rules for individual and combined analysis."""
PREFERENCE_RULES = '''
偏好持续时间与适用范围（user_preference）：
- add/replace/restore 必须包含 preference_horizon，先判断再决定是否保存；retract 不需要此字段。
- durable：用户当前明确陈述的稳定喜好、习惯或长期交互要求。普通“我喜欢绿茶”可成立，不要求出现“长期/永远”；“以后/每次”也只能在原有对象、条件和角色范围内生效。
- temporary：明确一段时间内持续的偏好，例如“接下来两小时请少问问题”“这周想安静一些”。只存 session，保留时间条件，ttl_hours 为 1–168 小时，未指定具体时长默认24小时。不可把临时例外 replace/retract 为对长期偏好的永久改口；必要时另存临时记录，让原长期偏好保留。
- turn：只针对当前题目、当前回复、当前任务的输出要求，不保存。包括“这题输出三行”“如果没有未完成的约定就直说没有”“给三个选项，最后由我决定”。这些要求由当前消息和最近对话承接，即使用户说“记住这次只用JSON”，也不变成长期习惯。
- uncertain：没有足够依据判断复用期限、引用他人/旧话、假设、仅问偏好是什么，均不保存。用户再次明确表达自己的旧偏好才可 restore；仅引用不恢复。
- turn/uncertain 输出 []；不得换用 stable_user_info、relationship_progress、manual_note 或 open_thread 绕过本规则。
- evidence_text 必须包含支持持续时间和适用条件的完整连续用户原文，不要只截取“直接说没有”而丢掉“如果没有未完成约定”。content 同样保留对象、条件、时间，不得概括成通用性格或永久偏好。
- 对当前角色的称呼、互动方式和边界用 character；通用事物喜好可以 global；temporary 一律 session。不要因为用户对一道题的安排就扩大到全部话题或角色。
- 若一条消息既有临时任务要求又有独立长期偏好，只保存有独立依据的长期部分。明确撤销旧偏好用 retract，不能因本轮临时例外或相反选择撤销旧偏好。
'''
