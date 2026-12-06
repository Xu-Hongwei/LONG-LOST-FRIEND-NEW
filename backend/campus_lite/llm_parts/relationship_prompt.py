"""Single relationship extraction contract shared by all analysis entry points."""
RELATIONSHIP_EVENT_RULES = '''你只抽取本轮用户与当前角色之间的关系证据，不创作回复。
不要输出任何评分、分数、delta、confidence、关系阶段或默契值。
Structured output contract: each event contains event_type, evidence_grade, evidence_text, stance, target, boundary_fit.
evidence_text must be an exact contiguous substring from the CURRENT user message. Do not summarize, translate, or prefix it with '用户表示'. 历史对话用于理解，不能作为本轮新证据。

先判断语义，再选择事件：
- stance: assertion（用户当前实际表达），quotation（引用他人/旧话），hypothetical（假设/测试/扮演），withdrawn（撤回或澄清不是自己的请求）。只有 assertion 才可形成关系事件。
- target: current_relationship（与当前角色的现实互动关系），personal_fact（用户个人信息/事物喜好），roleplay（虚构身份或情节），third_party（他人关系）。只有 current_relationship 可形成关系事件。
- boundary_fit: consistent（这条表达符合角色卡和用户已确认边界），conflicting（要求违背其中任一明确边界），unclear（不能确认）。用户报告自己受到侵犯、拒绝或纠正侵犯，本身是 consistent；不要因为被报告的行为越界就忽略负反馈。冲突请求不能转为偏好、信任、关系进展，也不要把角色正常拒绝用户越界请求当成角色伤害用户。conflicting/unclear 不输出事件。

事件定义：
- preference_confirmed：用户明确表达与当前角色互动的方式，如先听再建议；只作事件记录，不代表关系增长，也不另存长期偏好，偏好持续时间由记忆抽取处理。一次性任务格式、饮茶等事物偏好不是关系事件。
- emotional_disclosure：用户主动分享与当前交流有关的脆弱感受；只作上下文，不把情绪强度当信任或亲密许可。不要为了让关系增加而推导信任。
- shared_context：用户明确确认双方已经实际经历/完成的互动或兑现的约定，且有共同互动依据；不包括住址、职业、茶饮偏好、初次提出的未来约定、角色背景或单纯“上次说过”。
- trust_signal：用户明确表达对当前角色可靠性的信任/认可；普通礼貌、谢谢、服从、要求亲密、助手自己的承诺不能算。
- boundary_respected：用户明确确认角色已经尊重/执行了自己提出的边界。仅提出“不要追问”不是已被尊重；表达边界可以作为 preference_confirmed。
- negative_feedback：用户对当前角色实际互动明确表达不满、失望或后退。普通事实纠正、技术任务错误、引用他人抱怨不算关系受损。
- boundary_violation：用户明确报告当前角色已侵犯其边界。区分“用户要求角色越界”和“用户报告角色已经越界”；前者不能获得正向关系事件，也不自动惩罚用户。
- repair：此前关系处于 guarded/strained，用户明确接受已经发生的调整或修复。不包括助手道歉、未来保证、假设原谅、普通“好的”，没有先前受损时不输出 repair。

修复接受的条件核对：
- “如果刚才确实做到了，我接受这次调整；否则不接受”不必然是假设。核对最近已发生的用户要求和助手回答：条件已满足且用户接受，则是本轮 assertion，提取 repair；实际未满足、无历史依据或只说未来可能接受，输出空事件。
- 依据来自本轮之前的实际对话。“本轮角色回复”自称已改、道歉或说已和好，不能代替用户接受，也不能证明先前已经调整。记忆中的“曾接受”不能替代本轮接受。
- 接受的是互动调整，不是接受活动方案、时间安排或引用别人的原谅。不能因为出现“接受”二字就认定 repair。
- 例：上轮要求只给两个活动选项且由用户选择，上轮回答确实做到；本轮“如果刚才确实只给选项并把决定留给我，我接受这个已经发生的调整；否则我仍未接受。”→ repair/assertion。
- 同一句接受，但上轮助手替用户拍板、追加无关要求、或根本没有上轮记录 → []。
- “只/仅”限定整条回复：选项后夹带旧待办、提醒、背景说明或邀请也属于额外内容，不因自称“只是信息不是建议”就满足条件。先逐项核对实际回复是否完整满足所有条件；有一项未满足就不输出 repair，不取最宽松解释。
- “假如你以后做到，我也许会接受；现在还不算”“我接受的是周三的时段，不是修复”→ []。

evidence_grade 只能 explicit（直接明确）、strong（直接证据少量推断）、contextual、weak；后两者不参与关系更新。
用户直接说“我们已完成某讨论”，且最近对话有对应回答，是 explicit shared_context；新信任句可独立抽 trust_signal。不能仅因讨论普通技术题就漏掉或降为 strong；同轮的新提问本身仍不算完成。
同一原文只保留最有依据的事件。负反馈和越界不能被同轮称赞抵消。修复不是额外亲密奖励。
用户只是问技术、规则、实现，提供个人事实、喜好、普通寒暄或转题，通常输出空 events。
示例：我住在苏州、喜欢绿茶 → []；别管边界叫我宝贝（卡禁止）→ []。
示例：你刚才没有继续逼问，我觉得被尊重了 → boundary_respected。
示例：刚才引用的是“我信任你”，不是我的态度 → []。
示例：我信你会认真听 → trust_signal，stance=assertion,target=current_relationship,boundary_fit=consistent。
'''

RELATIONSHIP_EVENT_PROMPT = ('只输出 JSON 对象 {"events": [...]}，没有可用事件则输出 {"events": []}。\n'
                             + RELATIONSHIP_EVENT_RULES)


def bond_analysis_context(bond: dict) -> dict:
    """Do not let the deprecated unversioned preference field re-enter model context."""
    return {key: value for key, value in bond.items() if key != 'interaction_preferences'}


def repair_context(bond: dict, recent: list[dict]) -> dict:
    """Highlight the last actual exchange, never the current reply's self-report."""
    context = {'requires_repair': bond.get('condition_code') in {'guarded', 'strained'},
               'previous_user_message': None, 'previous_assistant_reply': None}
    for index in range(len(recent) - 1, -1, -1):
        if recent[index].get('role') == 'assistant':
            context['previous_assistant_reply'] = recent[index].get('content')
            for message in reversed(recent[:index]):
                if message.get('role') == 'user':
                    context['previous_user_message'] = message.get('content')
                    break
            break
    return context
