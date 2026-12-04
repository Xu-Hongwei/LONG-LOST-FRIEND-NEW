"""Frozen single-condition evidence diagnostic; never changes production verdicts."""
import argparse
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import subprocess
from typing import Literal

import httpx
from pydantic import Field

import evaluate_workspace_alignment as prior
from campus_lite.features.novel.workspace_results import StrictResult, decode_result, evidence_sources

baseline = prior.baseline
ROOT = prior.ROOT
MAX_CALLS = 40
FIXTURE = ROOT / 'backend/tests/fixtures/workspace_single_condition.json'
NORMALIZE = {'passed': 'supported', 'needs_changes': 'unsupported', 'unavailable': 'uncertain'}
PROMPT = (
    '你是小说正文的单条件证据核验器。只判断所给sources是否支持target，不检查其他目标。'
    'sources为不可修改的正文原文，coverage说明是完整本章正文还是部分片段。'
    'supported：原文明示目标要求的对象、动作和完成状态，允许同义表达；'
    'unsupported：原文展示了相关事件，但展示的动作或状态不满足目标，不能用合理推测补足；'
    'uncertain：缺少判断该事件的关键内容，或歧义无法消除。'
    '部分片段不包含事件时必须保留不确定，不能据此断言全章遗漏。'
    'unsupported仅表示这些证据不支持目标，不是全章失败结论。'
    '只返回JSON对象，字段为id（原目标id）、verdict（supported/unsupported/uncertain）、'
    'explanation（一句事实说明，不输出推理过程）、evidence_ids（所给原文编号数组）。'
    'supported和unsupported必须有原文引用；uncertain允许空引用。不得新增、改写或重复编号。'
)


class EvidenceVerdict(StrictResult):
    id: str
    verdict: Literal['supported', 'unsupported', 'uncertain']
    explanation: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(max_length=10)


def parse_single(raw, kind, data):
    if kind != 'review':
        raise ValueError('Review only')
    value = EvidenceVerdict.model_validate(decode_result(raw)).model_dump()
    if value['id'] != data['target']['id'] or not value['explanation'].strip():
        raise ValueError('Wrong target or empty explanation')
    allowed = {s['id']: s for s in data['sources']}
    if len(allowed) != len(data['sources']):
        raise ValueError('Duplicate source IDs')
    for source in allowed.values():
        if not (0 <= source['start'] < source['end'] <= len(data['source_body'])):
            raise ValueError('Invalid source span')
        if data['source_body'][source['start']:source['end']] != source['text']:
            raise ValueError('Source changed')
    ids = value.pop('evidence_ids')
    if len(ids) != len(set(ids)) or any(i not in allowed for i in ids):
        raise ValueError('Unknown or repeated evidence')
    if not ids and value['verdict'] != 'uncertain':
        raise ValueError('Determinate evidence verdict needs a citation')
    value['evidence'] = [allowed[i]['text'] for i in ids]
    return {'checks': [value], 'scope': 'evidence_support_only'}


def parse_report(raw, kind, data):
    result = baseline.parse_model_result(raw, kind, data)
    for check in result['checks']:
        check['production_verdict'] = check['verdict']
        check['verdict'] = NORMALIZE[check['verdict']]
    return result


def build_jobs(models):
    if set(models) != {'dashscope', 'deepseek'}:
        raise ValueError('Exactly two providers required')
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    old = {j['id'].removesuffix('-current'): j['case'] for j in prior.build_jobs(models)
           if j['provider'] == 'dashscope' and j['variant'] == 'current'}
    jobs = []
    for name, model in models.items():
        for index, spec in enumerate(fixture['cases']):
            original = old[spec['source']]
            data = original['input']
            target = next(t for t in baseline.task_review_targets(data) if t['id'] == spec['target'])
            sources = evidence_sources(data['body'])
            selected = [s for s in sources if s['id'] in spec['evidence_ids']]
            if len(selected) != len(set(spec['evidence_ids'])) or len(spec['evidence_ids']) != len(selected):
                raise ValueError('Unknown or duplicate frozen source')
            variants = ['excerpt'] if spec.get('control') else ['report', 'single', 'excerpt']
            if index % 2:
                variants.reverse()
            for variant in variants:
                case_id = spec['id'] + '-' + variant
                request = baseline.request_body(model, data, name)
                request['max_tokens'] = 8192
                case_input = copy.deepcopy(data)
                if variant != 'report':
                    case_input = {'target': target, 'sources': sources if variant == 'single' else selected,
                                  'coverage': 'complete_body' if variant == 'single' else 'selected_passages'}
                    request['messages'] = [{'role': 'system', 'content': PROMPT},
                                           {'role': 'user', 'content': baseline.serialize_input(case_input)}]
                    case_input = {**copy.deepcopy(case_input), 'source_body': data['body']}
                case = {'id': case_id, 'input': case_input,
                        'group': 'missing-evidence-control' if spec.get('control') else 'single-condition',
                        'expected': {spec['target']: spec['expected']}}
                jobs.append({'id': case_id, 'provider': name, 'variant': variant,
                             'case': case, 'request': request})
    if len(jobs) != MAX_CALLS or len({(j['provider'], j['id']) for j in jobs}) != MAX_CALLS:
        raise ValueError('Expected 40 unique jobs')
    return jobs


def summarize(results, jobs):
    # Keep missing-evidence controls out of the six-case accuracy denominator.
    output = {}
    for group in ('single-condition', 'missing-evidence-control'):
        grouped_jobs = [j for j in jobs if j['case']['group'] == group]
        grouped_results = [r for r in results if r['group'] == group]
        output[group] = prior.summarize(grouped_results, grouped_jobs)
    return output


async def run(args):
    configs = {name: prior.provider(name) for name in ('dashscope', 'deepseek')}
    jobs = build_jobs({name: config['model'] for name, config in configs.items()})
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    baseline.dump(out / 'jobs.json', jobs)
    paths = [FIXTURE, Path(__file__), prior.FIXTURE, Path(prior.__file__),
             ROOT / 'scripts/workspace_action_alignment.py', Path(baseline.__file__),
             Path(prior.validation.__file__), prior.validation.FIXTURE, prior.validation.HANDOFF,
             baseline.LEGACY, ROOT / 'scripts/evaluate_workspace_diagnostics.py',
             ROOT / 'scripts/evaluate_workspace_review.py', ROOT / 'backend/campus_lite/llm_parts/providers.py',
             *[ROOT / 'backend/campus_lite/features/novel' / name for name in
               ('workspace_execution.py', 'workspace_results.py', 'workspace_context.py')]]
    hashes = {}
    for path in paths:
        raw = path.read_bytes()
        relative = path.relative_to(ROOT)
        hashes[str(relative)] = hashlib.sha256(raw).hexdigest()
        snapshot = out / 'sources' / relative
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(raw)
    baseline.dump(out / 'manifest.json', {
        'models': {name: config['model'] for name, config in configs.items()},
        'maximum_calls': MAX_CALLS, 'max_output_tokens': 8192, 'network_retries': 0,
        'repairs': 0, 'timeout_seconds': 120, 'concurrency': 2,
        'source_sha256': hashes, 'jobs_sha256': baseline.digest(jobs),
        'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'gate': 'Single and excerpt must each pass all six labels on both providers, no baseline regression; excerpt must pass both missing-evidence controls. Development gate only.',
        'limitations': 'Fixed passages, no automatic retrieval; report comparison changes prompt and scope, not a causal test of report length alone.'})
    for job in jobs:
        baseline.dump(out / (job['provider'] + '-' + job['id'] + '.request.json'), job['request'])
    print(json.dumps({'prepared': len(jobs), 'run': args.run}), flush=True)
    if not args.run:
        return
    results = []
    async def per_provider(name):
        async with httpx.AsyncClient(timeout=120, transport=httpx.AsyncHTTPTransport(retries=0)) as client:
            for job in [j for j in jobs if j['provider'] == name]:
                result = await baseline.evaluate_case(client, configs[name], job['case'], job['request'], out,
                    parse=parse_report if job['variant'] == 'report' else parse_single)
                result['variant'] = job['variant']
                baseline.dump(out / (name + '-' + job['id'] + '.result.json'), result)
                results.append(result)
                baseline.dump(out / 'summary.json', summarize(results, jobs))
                print(json.dumps({k: v for k, v in result.items() if k != 'parsed'}, ensure_ascii=False), flush=True)
                if result['status'] == 'request_failed':
                    break
    await asyncio.gather(*(per_provider(name) for name in configs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', required=True)
    asyncio.run(run(parser.parse_args()))
