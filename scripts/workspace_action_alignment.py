"""Evaluation-only action alignment. Structural consistency is not proof of semantic truth."""
import json
from typing import Literal

from pydantic import Field

from campus_lite.features.novel.workspace_results import (
    StrictResult, ReferencedCheck, completion_targets, decode_result, parse_model_result,
)

ALIGNMENT_PROMPT = (
    '\n本次使用动作对齐检查格式。对goal、end_state、end_state:和requirement:类完成条件，'
    '先核对目标要求的对象、具体动作以及完成状态，再定位正文真正发生的动作。'
    '对每项增加alignment对象，包含required_action、observed_action、state三个字段。'
    '前两项各用一句简短事实说明，不输出推理过程。required_action保留目标中的核心谓词和时态；'
    'observed_action只描述evidence_ids对应原文实际展示的动作，不补上合理但没有发生的行动。'
    '区分“提问对象的内容”“记录将来办理对象的事项”“打算以后记录”“实际办理”。'
    '判断以当前目标为准：目标只要求写下疑问时，记录疑问可以通过；目标要求记下申请行动时，'
    '只有疑问不能补成申请安排。允许不改变动作与时态的同义表达，不匹配固定关键词。'
    'state只能是demonstrated、not_demonstrated、uncertain，分别表示目标动作已展示、尚未展示、依据不确定；'
    '对应verdict必须依次为passed、needs_changes、unavailable。多个条件须全部满足才是demonstrated。'
    '其他一致性、边界和作者修改检查仍用原规则，alignment省略或为null。'
    'checks仍须覆盖全部targets，原来的id、verdict、explanation、evidence_ids、suggestion字段全部保留。'
    'alignment示意：{"required_action":"目标要求的具体动作和状态",'
    '"observed_action":"正文实际展示的动作和状态","state":"not_demonstrated"}。'
    '示意不是任何目标的答案。只返回JSON。'
)


class ActionAlignment(StrictResult):
    required_action: str = Field(min_length=1, max_length=2000)
    observed_action: str = Field(min_length=1, max_length=2000)
    state: Literal['demonstrated', 'not_demonstrated', 'uncertain']


class AlignedCheck(ReferencedCheck):
    alignment: ActionAlignment | None = None


class AlignedReview(StrictResult):
    checks: list[AlignedCheck] = Field(min_length=1, max_length=500)


def parse_aligned_review(raw, kind, data):
    if kind != 'review':
        raise ValueError('Action alignment supports review only')
    value = AlignedReview.model_validate(decode_result(raw)).model_dump()
    required = {t['id'] for t in completion_targets(data['plan'])}
    mapping = {'demonstrated': 'passed', 'not_demonstrated': 'needs_changes', 'uncertain': 'unavailable'}
    alignments = {}
    for check in value['checks']:
        alignment = check.pop('alignment')
        if check['id'] in required:
            if alignment is None or not alignment['required_action'].strip() or not alignment['observed_action'].strip():
                raise ValueError('Completion checks require explicit non-empty action alignment')
            if check['verdict'] != mapping[alignment['state']]:
                raise ValueError('Verdict contradicts action alignment; do not silently override')
            alignments[check['id']] = alignment
        elif alignment is not None:
            raise ValueError('Alignment is limited to completion conditions in this experiment')
    result = parse_model_result(json.dumps(value, ensure_ascii=False), 'review', data)
    result['action_alignment'] = alignments  # Evaluation artifact only, never an app response.
    return result
