"""Pure evidence validation and one-repair policy; no executor or storage dependency."""
import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class StrictResult(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ReviewCheck(StrictResult):
    id: str
    verdict: Literal['passed', 'needs_changes', 'unavailable']
    explanation: str = Field(min_length=1, max_length=2000)
    evidence: list[str] = Field(max_length=10)
    suggestion: str = Field(max_length=2000)


class ReviewResult(StrictResult):
    checks: list[ReviewCheck] = Field(min_length=1, max_length=500)


class FactEvidence(StrictResult):
    text: str = Field(min_length=1, max_length=2000)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)


class StoryFact(StrictResult):
    category: Literal['event', 'knowledge', 'open_thread']
    subject: str = Field(max_length=200)
    statement: str = Field(min_length=1, max_length=2000)
    # Historical single quotes remain readable and editable without rewriting history.
    evidence: str | list[FactEvidence] = Field(min_length=1, max_length=2000)

    @model_validator(mode='after')
    def evidence_limit(self):
        if isinstance(self.evidence, list) and len(self.evidence) > 3:
            raise ValueError('每条事实最多引用三个片段')
        return self


class FactResult(StrictResult):
    facts: list[StoryFact] = Field(max_length=100)


class ReferencedCheck(StrictResult):
    id: str
    verdict: Literal['passed', 'needs_changes', 'unavailable']
    explanation: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(max_length=10)
    suggestion: str = Field(default='', max_length=2000)


class ReferencedReview(StrictResult):
    checks: list[ReferencedCheck] = Field(min_length=1, max_length=500)


class ReferencedFact(StrictResult):
    category: Literal['event', 'knowledge', 'open_thread']
    subject: str = Field(max_length=200)
    statement: str = Field(min_length=1, max_length=2000)
    evidence_id: str | None = None
    evidence_ids: list[str] | None = Field(default=None, min_length=1, max_length=3)

    @model_validator(mode='after')
    def one_reference_format(self):
        if (self.evidence_id is None) == (self.evidence_ids is None):
            raise ValueError('必须提供一种证据编号格式，不可混用')
        return self


class ReferencedFacts(StrictResult):
    facts: list[ReferencedFact] = Field(max_length=100)


def evidence_sources(body):
    """Deterministic, exact spans in this immutable task's body, never model offsets."""
    sources = []
    for paragraph in re.finditer(r'[^\r\n]+', body):
        start, end = paragraph.span()
        while start < end:
            stop = min(start + 600, end)
            # Prefer a sentence boundary without dropping punctuation or whitespace.
            if stop < end:
                boundary = max(body.rfind(mark, start, stop) for mark in '。！？；.!?;')
                if boundary >= start:
                    stop = boundary + 1
            if body[start:stop].strip():
                sources.append({'id': f'p{len(sources) + 1}', 'start': start, 'end': stop,
                                'text': body[start:stop]})
            start = stop
    return sources


def end_state_targets(text):
    # Split explicit clauses only; never let a model silently rewrite the author's plan.
    clauses = [part.strip() for part in re.split(r'[；;。\n]+', text, maxsplit=99) if part.strip()]
    if len(clauses) <= 1:
        return [{'id': 'end_state', 'text': text}]
    return [{'id': f'end_state:{i + 1}', 'text': clause} for i, clause in enumerate(clauses)]


def completion_targets(plan):
    conditions = [{'id': 'requirement:' + r['id'], 'text': r['text']} for r in plan['requirements']]
    if plan.get('completion_mode') == 'conditions':
        return conditions
    return [{'id': 'goal', 'text': plan['goal']}, *end_state_targets(plan['end_state']), *conditions]


def review_targets(plan):
    return [*completion_targets(plan),
            {'id': 'continuity', 'text': '与作品资料和已采用前文一致；不擅自增设主要人物生死、亲属关系、身份或核心线索中的事件、名称、因果关系；不把猜测当真相'},
            {'id': 'clue_consistency', 'text': '单独核对本章的核心线索：正文是否为文件、信件、档案、物证或回忆新增了未在资料、前文或本章计划允许的事件名称、内容、身份或因果关系？逐一比对来源，新增关键事实而没有依据时判 needs_changes；普通环境描写不算核心线索。'},
            *[{'id': f'boundary:{i}', 'text': text} for i, text in enumerate(plan['boundaries']) if text.strip()]]


def task_review_targets(data):
    targets = review_targets(data['plan'])
    request = data.get('revision_request')
    if request and request.get('instruction', '').strip():
        targets.append({'id': 'revision:author', 'text': request['instruction']})
    return targets


def source_quote(quote, body):
    """Locate unchanged characters across whitespace formatting; store the original span."""
    compact = ''.join(char for char in quote if not char.isspace())
    if not compact:
        raise ValueError('证据不能为空')
    offsets = [index for index, char in enumerate(body) if not char.isspace()]
    source = ''.join(body[index] for index in offsets)
    start = source.find(compact)
    if start < 0:
        raise ValueError('证据文字不在正文中，不能替换代词或改写：' + quote[:200])
    return body[offsets[start]:offsets[start + len(compact) - 1] + 1]


def decode_result(raw):
    # Accept a single JSON code fence, never regex-extract a guessed object.
    raw = raw.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = raw.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    return json.loads(raw)


def parse_result(raw, kind, data):
    value = decode_result(raw)
    if kind == 'review':
        result = ReviewResult.model_validate(value).model_dump()
        checks = result['checks']
        targets = task_review_targets(data)
        expected = {r['id'] for r in targets}
        if len(checks) != len(expected) or {r['id'] for r in checks} != expected:
            raise ValueError('检查项必须完整且不可重复')
        for check in checks:
            if not check['explanation'].strip():
                raise ValueError('每项检查必须解释判断理由')
            check['evidence'] = [source_quote(quote, data['body']) for quote in check['evidence']]
            positive = check['id'] in ('goal', 'end_state', 'revision:author') or check['id'].startswith(('end_state:', 'requirement:'))
            if check['verdict'] == 'passed' and positive and not check['evidence']:
                raise ValueError(f"检查项 {check['id']} 通过必须有正文证据编号；如未完成应判 needs_changes")
        verdicts = {r['verdict'] for r in checks}
        result['status'] = 'needs_changes' if 'needs_changes' in verdicts else 'unavailable' if 'unavailable' in verdicts else 'passed'
        result['targets'] = targets
        return result
    result = FactResult.model_validate(value).model_dump()
    for fact in result['facts']:
        if not fact['statement'].strip():
            raise ValueError('事实必须有可定位的正文原文依据')
        if isinstance(fact['evidence'], str):
            fact['evidence'] = source_quote(fact['evidence'], data['body'])
        else:
            seen = set()
            for span in fact['evidence']:
                start, end = span['start'], span['end']
                if start is None and end is None:
                    span['text'] = source_quote(span['text'], data['body'])
                    start = data['body'].find(span['text'])
                    end = start + len(span['text'])
                elif start is None or end is None or end <= start or data['body'][start:end] != span['text'] or end > len(data['body']):
                    raise ValueError('证据位置与采用正文不一致')
                if not span['text'].strip() or (start, end) in seen:
                    raise ValueError('证据片段不能为空或重复')
                seen.add((start, end))
                span.update(start=start, end=end)
        if fact['category'] == 'knowledge' and not fact['subject'].strip():
            raise ValueError('人物认知必须注明人物，不能当作客观真相')
    return result


def parse_model_result(raw, kind, data):
    """Resolve model references into the existing quote-based storage/UI contract.

    Manual fact corrections still use parse_result and cannot supply fabricated IDs.
    Historical reports keep their original content; new facts can use separate spans.
    """
    value = decode_result(raw)
    sources = evidence_sources(data['body'])
    by_id = {source['id']: source for source in sources}

    def quote(key):
        if key not in by_id:
            raise ValueError(f'不存在的正文证据编号：{key}；只能引用 sources 中的 id')
        return by_id[key]['text']

    if kind == 'review':
        value = ReferencedReview.model_validate(value).model_dump()
        for check in value['checks']:
            ids = check.pop('evidence_ids')
            if len(ids) != len(set(ids)):
                raise ValueError('同一检查项的证据编号不能重复')
            check['evidence'] = [quote(key) for key in ids]
    else:
        value = ReferencedFacts.model_validate(value).model_dump(exclude_none=True)
        for fact in value['facts']:
            if 'evidence_ids' in fact:
                ids = fact.pop('evidence_ids')
                if len(ids) != len(set(ids)):
                    raise ValueError('同一事实的证据编号不能重复')
                fact['evidence'] = [{'text': quote(key), 'start': by_id[key]['start'], 'end': by_id[key]['end']} for key in ids]
            else:
                fact['evidence'] = quote(fact.pop('evidence_id'))
    result = parse_result(json.dumps(value, ensure_ascii=False), kind, data)
    result['protocol_version'] = 3 if kind != 'review' and any(isinstance(f['evidence'], list) for f in result['facts']) else 2
    result['source_body_sha256'] = hashlib.sha256(data['body'].encode('utf-8')).hexdigest()
    return result


class FactRepairRegressionError(ValueError):
    """A structural repair must not silently weaken an unchanged claim's citations."""


def fact_repair_scope(raw, data):
    """Freeze structurally valid rows, not semantically verified facts.

    An undecodable document has no reliable row boundaries; repair it as a whole.
    Never guess/extract a JSON object out of malformed output.
    """
    try:
        value = decode_result(raw)
    except (ValueError, TypeError, IndexError):
        return None
    if not isinstance(value, dict) or set(value) != {'facts'} or not isinstance(value['facts'], list) or len(value['facts']) > 100:
        return None
    preserved, invalid = [], []
    for fact in value['facts']:
        try:
            parse_model_result(json.dumps({'facts': [fact]}, ensure_ascii=False), 'extract_facts', data)
        except (ValueError, TypeError, KeyError):
            invalid.append(fact)
        else:
            preserved.append(fact)
    return preserved, invalid


def repair_messages(messages, raw, kind, data, error):
    instruction = ('上次验证失败：' + str(error)[:1500] +
                   '\n请按原始正文sources修正，只返回JSON。证据只填编号，不返回evidence原文。')
    if kind == 'review':
        instruction += '重新给出全部检查项，explanation必须非空，每项都保留suggestion字段。'
    else:
        instruction += ('修正格式时仍须逐项核对证据是否支持整条statement，不能为通过条数限制丢掉关键证据。'
                        '同一结论不得减少原有有效引用；超过三段时，缩小表述或拆成分别有充分证据的独立事实，不能只换同义说法。'
                        '优先选择直接说明动作及完成程度、主体身份、对象和条件的片段，去掉与结论无关的背景描写。'
                        '知识、时限、否定、承诺和不确定性也须有相应证据；knowledge必须注明人物subject。')
        scope = fact_repair_scope(raw, data)
        if scope is not None:
            instruction += ('只返回下面待修条目的替代facts列表；服务器保留其余条目，不要重复、改写或重排它们。'
                            '替代条目仍只使用category、subject、statement、evidence_ids字段。待修条目：' +
                            json.dumps(scope[1], ensure_ascii=False))
        else:
            instruction += '上次JSON无法可靠分条，请从完整sources重新提取全部facts，不沿用无法验证的内容。'
    return messages + [{'role': 'assistant', 'content': raw[:40000]}, {'role': 'user', 'content': instruction}]


def parse_repaired_result(raw, original, kind, data):
    if kind == 'review':
        return parse_model_result(raw, kind, data)
    # Validate the replacement before merging; never truncate to fit the limit.
    parse_model_result(raw, kind, data)
    scope = fact_repair_scope(original, data)
    if scope is None:
        return parse_model_result(raw, kind, data)
    preserved, invalid = scope
    replacements = decode_result(raw)['facts']

    def claim(fact):
        if not isinstance(fact, dict) or not all(isinstance(fact.get(k), str) for k in ('category', 'subject', 'statement')):
            return None
        return tuple(''.join(fact[k].split()) for k in ('category', 'subject', 'statement'))

    source_ids = {s['id'] for s in evidence_sources(data['body'])}

    def valid_ids(fact):
        ids = fact.get('evidence_ids', [fact.get('evidence_id')])
        return {key for key in ids if isinstance(key, str) and key in source_ids} if isinstance(ids, list) else set()

    preserved_claims = {claim(fact) for fact in preserved}
    changed_rows = []
    for fact in replacements:
        # Some models echo the entire list despite the targeted request. An exact
        # echo is harmless; keep the original once, never accept a modified echo.
        if fact in preserved:
            continue
        if claim(fact) in preserved_claims:
            raise FactRepairRegressionError('事实补正重复或改写了无需补正的条目，未保存候选；可重试或手工补录。')
        for before in invalid:
            if claim(before) == claim(fact) and not valid_ids(before) <= valid_ids(fact):
                raise FactRepairRegressionError('事实补正保留原结论却减少了有效引用，未保存候选；请缩小或拆分表述并核对证据。')
        changed_rows.append(fact)
    return parse_model_result(json.dumps({'facts': preserved + changed_rows}, ensure_ascii=False), kind, data)
