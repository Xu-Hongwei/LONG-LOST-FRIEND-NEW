"""One explicit operation per task. No legacy generation/postprocess chain."""
import asyncio
import json
import re
import hashlib
from contextlib import asynccontextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ...llm_parts.chat import IncompleteCompletionError
from ...storage_parts.common import StoragePayloadError
from .config import NOVEL_GENERATION_TIMEOUT_MS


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


def messages_for(kind, data):
    explicit = data.get('plan', {}).get('completion_mode') == 'conditions'
    if kind in ('generate', 'revise'):
        system = ('你是小说写作者。只输出完整的本章小说正文，不输出标题、Markdown围栏、解释或内部字段。'
                  '作品资料中的故事方向是未来方向，不是已经发生的事实。前文只使用提供的已采用正文或带证据的事实；'
                  '人物认知、猜测和意图不得当成世界真相。当前计划的边界只约束本章。'
                  '不得无依据新增主要人物生死、亲属关系、身份等重大背景，或核心线索中的事件名称、档案内容、因果关系；资料没有说明时保留空白。'
                  '必须完成提供的completion_conditions；准备采取行动不等于已经完成行动。场景为空时无需强加戏剧冲突。'
                  '遵守本章停止位置：写入待办清单不等于现在执行待办，不得提前完成后续行动。'
                  '按计划writing中的字数、视角和风格写作，未指定风格时使用作品风格。')
        if kind == 'revise':
            system += ('这是作者明确要求的一次修改。按author_instruction逐项修改原稿，不能因review曾判通过而忽略作者意见。'
                       '作者要求的删除、保留和停止位置均须落实，不能只换措辞而保留同样的推进。'
                       '计划仍是本章约束；修改意见与计划冲突时不擅自改计划。保留其余正确内容，不续写后章。')
        source = {k: data[k] for k in ('settings', 'previous', 'plan', 'title')}
        source['completion_conditions'] = completion_targets(data['plan'])
        if kind == 'revise':
            source.update(body=data['body'], review=data['review'], author_instruction=data['instruction'])
            if data.get('revision_request'):
                source['revision_request'] = data['revision_request']
    elif kind == 'review':
        system = ('检查指定正文，不修改正文。逐条核对targets给出的完成条件、一致性和本章边界；'
                  '与作品规则和前文冲突时，在相关项明确指出。角色打算、筹备或承诺不等于事情已完成。'
                  '先核对正文实际上发生了什么，再对照要求；不能把计划内容当作正文已经完成的事实。'
                  '逐项核对动作、对象、时间与完成程度；写下以后做的清单不等于当场办理。每项中的多个条件必须全满足。'
                  '检查边界时先通读结尾与对话，区分打算、他人承诺、已提交、已受理、已完成，再判断允许的停止位置。'
                  '解释必须说明正文停在哪个状态，不能只重复边界文字或只看是否出现“提交”等关键词。'
                  '若结尾等待结果、通知补件或他人安排暗示流程已启动，但正文未交代启动动作，不能仅凭没有明写动作判通过；'
                  '有明确越界证据判needs_changes，存在相互冲突或无法排除的流程歧义判unavailable并指出原句。'
                  '等待不一定是办理，允许的承诺也不是越界；须结合对象、上下文与实际边界，不能机械匹配词语。'
                  '若targets含revision:author，逐项对照修改要求、original_body和当前正文；只完成部分要求不得通过。'
                  '负面要求可引用修订后的相应段落说明已删除或改写；指令与计划冲突或含义不清时用unavailable交作者判断。'
                  '核心线索新增的事件名称、因果关系须在作品资料或前文有依据，不能因为看似合理就判定一致。'
                  'evidence_ids只能引用sources里的正文片段id；找不到证据就留空，不能编造或抄写引文。'
                  'goal、end_state及requirement类项目通过必须给出证据编号；未发现冲突或越界时，一致性和边界项允许无引文。'
                  '无从判断用unavailable，确实未完成用needs_changes，满足才用passed。'
                  '只返回JSON，必须覆盖targets全部id，每项包含id、verdict、explanation、evidence_ids字符串数组、suggestion。'
                  'explanation必须是非空的一到两句判断理由，通过时也必须解释为何完成；不能填写空字符串。'
                  'evidence_ids选取一到三个最相关的片段编号。需要修改时suggestion给出具体修改动作。'
                  '结构为{"checks":[...]}。')
        source = {'settings': data['settings'], 'previous': data['previous'], 'plan': data['plan'],
                  'completion_conditions': completion_targets(data['plan']),
                  'targets': task_review_targets(data), 'sources': evidence_sources(data['body'])}
        if data.get('revision_request'):
            source['revision_request'] = data['revision_request']
    else:
        system = ('只从已经采用的本章正文提取事实，不读计划、不推测后续、不补充背景。只返回JSON：'
                  '{"facts":[{"category":"event|knowledge|open_thread","subject":"人物或空字符串",'
                  '"statement":"事实表述","evidence_ids":["p1"]}]}。'
                  'event是已发生事件，knowledge是指定人物的认知、怀疑或打算，open_thread是未解决问题。'
                  '只保留对后续写作有用的变化：完成的行动、物品或信息的交接、明确的人物认知或打算、仍未解决的问题。'
                  '普通天气、走动、问候和重复问答不逐句记账；但不省略实际交付、接收、承诺、拒绝或限制。'
                  'statement写清主体、对象和状态，关键编号在正文明确时要保留；不能只写“某个索引”让读者再去引文猜对象。'
                  '角色猜测不能变成客观真相，未来打算不能变成已发生事件；必须在statement保留不确定性和认知归属。'
                  '每条事实只表达一件事，evidence_ids引用sources中完整支持它的一至三个片段编号，不抄写引文。'
                  '同一事实的主体身份或条件跨段出现时，引用必要的多个片段；不能把多个独立动作拼成一条。'
                  '先找直接支持事实的最少充分证据，再写statement；不把天气、走动等背景当成动作完成的证据。'
                  '声称完成须引用实际完成的动作；走向办理地点、准备或填写不等于已交付、已接收。'
                  '表述含时限、否定、对象身份或其他条件时，每个部分都须得到所选片段支持。'
                  '三段内无法充分支持时，缩小表述或拆成独立事实，不能保留完整结论而删掉关键引用。'
                  'knowledge的subject必须填正文中的人物姓名或明确称谓，不能留空；不清楚归属就省略该条，不猜人物。'
                  '例如“她打算明天申请”只能提取为该人物的打算，不能作为已经申请的event。'
                  '不能把本章边界变成永久规则。没有可提取事实返回空列表。')
        source = {'sources': evidence_sources(data['body'])}
    if explicit:
        system += ('本计划以completion_conditions为唯一逐项完成标准，goal说明创作目的，不另造目标或结束状态检查项。'
                   '每项按语义判断，允许同义表达，不要求出现特定词语；必须区分记录打算与实际执行。'
                   'boundaries单独限定本章停止位置；sequence和scenes仅展开这些条件，不另立结局。'
                   '表达质量建议不充当新增剧情要求。')
    if kind in ('generate', 'revise', 'review'):
        system += ('章节交接从已采用前文出发，以完成条件描述本章允许的变化，以boundaries限定停止位置。'
                   '人物打算、他人承诺、流程已受理、行动已完成是不同状态；承诺不等于完成，但也可能改变后续安排。'
                   '核对停止位置时同时看人物行动和他人的安排，不能只因主角未行动就认定没有推进。'
                   '只有资料或本章计划明确限制的推进才判为越界，不得自行添加“所有承诺都禁止”等规则；'
                   '边界含义不清时，检查应说明不确定之处，不把推测出的作者意图当成既定要求。')
        system += ('前文accepted_body是正式采用正文，facts只是辅助摘要，可能遗漏或误述；'
                   '摘要没有提到不代表原文没有发生，应回查同章accepted_body。'
                   '摘要与正文有差异时不得用摘要覆盖正文；人物说法、猜测和打算也不能转成客观事实。')
    return [{'role': 'system', 'content': system}, {'role': 'user', 'content': json.dumps(source, ensure_ascii=False)}]


class WorkspaceExecutor:
    def __init__(self, storage, llm):
        self.storage = storage
        self.llm = llm
        self.running = {}
        self.limit = asyncio.Semaphore(2)

    def launch(self, owner, task_id):
        if task_id in self.running and not self.running[task_id].done():
            return
        future = asyncio.create_task(self.execute(owner, task_id))
        self.running[task_id] = future
        def forget(done):
            if self.running.get(task_id) is done:
                self.running.pop(task_id, None)
        future.add_done_callback(forget)

    async def execute(self, owner, task_id):
        try:
            async with self.limit:
                task = self.storage.claim_workspace_task(owner, task_id)
                if task is None:
                    return
                if not self.llm.configured():
                    raise StoragePayloadError('没有可用模型配置，未生成模拟正文')
                kind, data = task['kind'], task['input']
                messages = messages_for(kind, data)
                label = {'generate': '生成正文', 'revise': '按意见修改一次', 'review': '独立检查正文', 'extract_facts': '整理采用正文事实'}[kind]
                if not self.storage.workspace_task_step(owner, task_id, label + ' · 请求 1'):
                    return
                raw = await self._call(messages, kind)
                if kind in ('generate', 'revise'):
                    if not raw.strip() or len(raw) > 20000:
                        raise StoragePayloadError('模型正文为空或超出保存上限，原稿保留')
                    result = {'body': raw}
                else:
                    try:
                        result = parse_model_result(raw, kind, data)
                    except (ValueError, ValidationError, TypeError, KeyError) as validation_error:
                        if not self.storage.workspace_task_step(owner, task_id, '结构或证据不合规，补正一次 · 请求 2'):
                            return
                        original = raw
                        repair = repair_messages(messages, original, kind, data, validation_error)
                        raw = await self._call(repair, kind)
                        result = parse_repaired_result(raw, original, kind, data)
                self.storage.publish_workspace_task(owner, task_id, result)
        except asyncio.CancelledError:
            self.storage.stop_workspace_task(owner, task_id, 'interrupted', {'code': 'interrupted', 'message': '执行被中断，可明确重试'})
            raise
        except Exception as exc:
            if isinstance(exc, IncompleteCompletionError):
                message, code = '模型输出未完整结束；保留不完整候选，原稿未覆盖', 'incomplete'
            elif isinstance(exc, StoragePayloadError):
                message, code = str(exc), 'input'
            elif isinstance(exc, FactRepairRegressionError):
                message, code = str(exc), 'invalid_result'
            elif isinstance(exc, (ValueError, ValidationError, TypeError, KeyError)):
                message, code = '模型结果结构或正文证据不合规，未判定通过，请单独重试', 'invalid_result'
            else:
                # Provider exceptions can contain request URLs/headers. Never persist them.
                message, code = '模型请求失败或超时，已保留原稿，可以重试', 'provider_error'
            self.storage.stop_workspace_task(owner, task_id, 'failed', {'code': code, 'message': message},
                                             exc.content if isinstance(exc, IncompleteCompletionError) else None)

    async def _call(self, messages, kind):
        # The provider adapter performs exactly one HTTP request, with a total deadline.
        async with asyncio.timeout(NOVEL_GENERATION_TIMEOUT_MS / 1000):
            return await self.llm.chat_complete(messages, timeout_ms=NOVEL_GENERATION_TIMEOUT_MS,
                                                response_format={'type': 'json_object'} if kind in ('review', 'extract_facts') else None,
                                                temperature=0.25 if kind in ('review', 'extract_facts') else 0.75,
                                                require_complete=True)

    def cancel(self, owner, task_id):
        result = self.storage.stop_workspace_task(owner, task_id)
        future = self.running.get(task_id)
        if future:
            future.cancel()
        return result

    def install_lifespan(self, app):
        previous = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with previous(application):
                self.storage.interrupt_workspace_tasks()
                try:
                    yield
                finally:
                    futures = list(self.running.values())
                    for future in futures:
                        future.cancel()
                    await asyncio.gather(*futures, return_exceptions=True)
        app.router.lifespan_context = lifespan
