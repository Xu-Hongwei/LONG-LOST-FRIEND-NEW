"""Experimental review protocol. Used only by the explicit evaluation runner."""
import json
from typing import Literal

from pydantic import Field
from campus_lite.features.novel.workspace_execution import (
    StrictResult, ReferencedCheck, evidence_sources, messages_for, parse_model_result,
)


def basis_sources(data):
    sources = []
    def add(prefix, text, role):
        for span in evidence_sources(text):
            sources.append({**span, 'id': prefix + ':' + span['id'], 'role': role})
    for key in ('protagonist', 'worldview', 'outline'):
        add('setting:' + key, data['settings'].get(key, ''), 'author_setting')
    for index, chapter in enumerate(data['previous'], 1):
        if 'accepted_body' in chapter:
            add(f'previous:{index}', chapter['accepted_body'], 'accepted_previous_body')
        else:
            for number, fact in enumerate(chapter.get('facts', {}).get('facts', []), 1):
                add(f'previous:{index}:fact:{number}', json.dumps(fact, ensure_ascii=False), 'previous_fact_with_quote')
    for key in ('goal', 'end_state', 'sequence', 'requirements', 'boundaries', 'scenes'):
        value = data['plan'].get(key)
        if value:
            add('plan:' + key, value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), 'current_plan_permission_not_completed_event')
    return sources


class Claim(StrictResult):
    statement: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(min_length=1, max_length=3)
    basis_ids: list[str] = Field(max_length=5)
    relation: Literal['supported', 'unsupported', 'conflicts', 'uncertain']
    explanation: str = Field(min_length=1, max_length=2000)


class GroundedReview(StrictResult):
    clue_claims: list[Claim] = Field(max_length=100)
    checks: list[ReferencedCheck] = Field(min_length=1, max_length=500)


def grounded_messages(data):
    original = messages_for('review', data)
    instruction = (
        '\n先列出本章核心线索事实，再判断。按此顺序输出JSON：'
        '{"clue_claims":[{"statement":"正文宣称的核心线索", "evidence_ids":["p1"], '
        '"basis_ids":["上游依据编号"], "relation":"supported|unsupported|conflicts|uncertain", '
        '"explanation":"说明上游如何支持或为何不支持"}],"checks":[原协议检查项]}。'
        'clue_claims须逐一覆盖正文文件、信件、物证等中的编号、日期、事件名、身份和关联判断，不能只选容易证明的项目。'
        '普通环境细节不算核心线索；没有核心线索则返回空数组。'
        'evidence_ids只引用待审正文sources，basis_ids只引用上游basis_sources，不能用待审正文证明自身正确。'
        'supported必须有确实支持该具体事实的上游依据，找不到则basis_ids留空并用unsupported；相反则conflicts，无法判定则uncertain。'
        '作品故事方向和当前计划允许本章推进，不能证明某行为已在正文完成；前文人物猜测不是客观事实。'
        '核对结束条件时先在explanation说明正文实际动作，再说明要求动作，最后判是否一致；不得将提问、意图、登记清单、实际办理当作同一个动作。'
    )
    content = json.loads(original[1]['content'])
    # Keep the same underlying facts/plan/settings; only add stable source addresses.
    content['basis_sources'] = basis_sources(data)
    return [{'role': 'system', 'content': original[0]['content'] + instruction},
            {'role': 'user', 'content': json.dumps(content, ensure_ascii=False)}]


def parse_grounded(raw, data):
    raw = raw.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = raw.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    value = GroundedReview.model_validate(json.loads(raw)).model_dump()
    current = {span['id']: span for span in evidence_sources(data['body'])}
    upstream = {span['id']: span for span in basis_sources(data)}
    for claim in value['clue_claims']:
        for field, available in [('evidence_ids', current), ('basis_ids', upstream)]:
            if len(claim[field]) != len(set(claim[field])) or any(key not in available for key in claim[field]):
                raise ValueError('Invalid or duplicate ' + field)
        if claim['relation'] == 'supported' and not claim['basis_ids']:
            raise ValueError('A supported core clue requires upstream evidence')
        if not claim['statement'].strip() or not claim['explanation'].strip():
            raise ValueError('Core clue and explanation must not be blank')
    result = parse_model_result(json.dumps({'checks': value['checks']}, ensure_ascii=False), 'review', data)
    failed = [claim for claim in value['clue_claims'] if claim['relation'] in ('unsupported', 'conflicts')]
    uncertain = [claim for claim in value['clue_claims'] if claim['relation'] == 'uncertain']
    for check in result['checks']:
        if check['id'] == 'clue_consistency' and (failed or uncertain):
            check['verdict'] = 'needs_changes' if failed else 'unavailable'
            check['explanation'] = '；'.join(c['statement'] + '：' + c['explanation'] for c in (failed or uncertain))[:2000]
    statuses = {check['verdict'] for check in result['checks']}
    result['status'] = 'needs_changes' if 'needs_changes' in statuses else 'unavailable' if 'unavailable' in statuses else 'passed'
    result['protocol_version'] = 3
    result['clue_claims'] = value['clue_claims']
    return result
