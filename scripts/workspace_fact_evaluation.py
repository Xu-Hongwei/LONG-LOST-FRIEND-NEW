"""Evaluation-only atomic facts and citation support. Never imported by the app."""
import json
from typing import Literal

from pydantic import Field
from campus_lite.features.novel.workspace_execution import StrictResult, evidence_sources


class AtomicFact(StrictResult):
    category: Literal['event', 'knowledge', 'open_thread']
    subject: str = Field(max_length=200)
    statement: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(min_length=1, max_length=3)


class AtomicFacts(StrictResult):
    facts: list[AtomicFact] = Field(max_length=100)


class SupportCheck(StrictResult):
    id: str
    verdict: Literal['supported', 'unsupported', 'uncertain']
    explanation: str = Field(min_length=1, max_length=2000)


class SupportResult(StrictResult):
    checks: list[SupportCheck] = Field(min_length=1, max_length=100)


def decode(raw):
    raw = raw.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = raw.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    return json.loads(raw)


def atomic_messages(body):
    return [{'role': 'system', 'content': (
        '只从给定正文整理后续写作需要的事实，不补充背景或后续。'
        '先定位原文，再表述一件事。独立成立的动作分别记录，不把多个动作或动作与心理打算拼成一条。'
        '保留动作状态：决定离开不是已经离开；他人承诺办理不是已经受理或办妥。'
        'event记录已经发生的事，包括某人说出承诺，但不能把承诺内容写成已经执行；'
        'knowledge记录明确归属于人物的认知、猜测或打算，subject不能为空；open_thread记录未解决问题。'
        '只返回JSON：{"facts":[{"category":"event|knowledge|open_thread","subject":"人物或空字符串",'
        '"statement":"单件事实","evidence_ids":["p1"]}]}。'
        '引用须完整支持该条陈述。通常只需一个片段；同一事实确需跨段确认主体或关系时，可引用一至三个片段。'
        '例如一段说明盒子的编号，下一段说明它的颜色，两段可共同支持该编号盒子的颜色。'
        '多个引用不能用来把无关动作合并为一条。不要抄写引文，不遗漏核心事件、状态或未决问题；无事实返回空列表。')},
        {'role': 'user', 'content': json.dumps({'sources': evidence_sources(body)}, ensure_ascii=False)}]


def parse_atomic(raw, body):
    result = AtomicFacts.model_validate(decode(raw)).model_dump()
    sources = {s['id']: s for s in evidence_sources(body)}
    for fact in result['facts']:
        ids = fact['evidence_ids']
        if len(ids) != len(set(ids)) or any(key not in sources for key in ids):
            raise ValueError('Evidence must reference unique existing sources')
        if not fact['statement'].strip() or (fact['category'] == 'knowledge' and not fact['subject'].strip()):
            raise ValueError('Empty statement or missing knowledge subject')
        # Preserve disjoint exact spans: never join them into a fabricated quote.
        fact['evidence_spans'] = [sources[key] for key in ids]
    return result  # Structure/source alignment only; NOT semantic validation.


def support_messages(cases):
    # Each item is independent. Never send the rest of its chapter or gold labels.
    items = []
    for case in cases:
        sources = {s['id']: s for s in evidence_sources(case['body'])}
        items.append({'id': case['id'], 'statement': case['statement'],
                      'evidence': [sources[key]['text'] for key in case['evidence_ids']]})
    return [{'role': 'system', 'content': (
        '逐条判断statement是否完全由该项的evidence支持。各项独立，禁止借用其他项或常识补证。'
        '先在判断中分清陈述包含的各个主张；每个主张都获支持才是supported。'
        '只支持一部分、把决定写成完成、把猜测写成真相、把承诺写成执行，均为unsupported。'
        '允许不改变含义的同义表达和有证据的跨段指代；无法确定为uncertain。'
        '只返回JSON：{"checks":[{"id":"输入编号","verdict":"supported|unsupported|uncertain",'
        '"explanation":"说明哪些主张被支持或不被支持"}]}。必须覆盖所有编号且不能重复。')},
        {'role': 'user', 'content': json.dumps({'items': items}, ensure_ascii=False)}]


def parse_support(raw, cases):
    result = SupportResult.model_validate(decode(raw)).model_dump()
    checks = result['checks']
    if len(checks) != len(cases) or {c['id'] for c in checks} != {c['id'] for c in cases}:
        raise ValueError('Support checks must cover every item exactly once')
    if any(not c['explanation'].strip() for c in checks):
        raise ValueError('Support checks need an explanation')
    return result
