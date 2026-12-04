"""Opt-in bounded capacity, prompt, repair and output-budget experiments; no app writes."""
import argparse
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import subprocess

import httpx

import evaluate_workspace_context as baseline
from evaluate_workspace_review import ROOT, provider
from campus_lite.features.novel.workspace_results import parse_model_result, repair_messages

FIXTURE = ROOT / 'backend/tests/fixtures/workspace_review_diagnostic_cases.json'
REPLAY = ROOT / 'backend/tests/fixtures/workspace_review_protocol_replay.json'
MAX_CALLS = 21
CANDIDATE = (
    '\n协议约束：verdict只允许原样输出英文枚举passed、needs_changes、unavailable，不得翻译成中文或增加其他状态。'
    '字段示例：{"id":"continuity","verdict":"passed","explanation":"核对依据后的理由",'
    '"evidence_ids":[],"suggestion":""}。这仅示意字段，不提供任何目标的判断；完成条件通过仍须正文证据。'
    '\n当条件要求把某对象列入日后的办理事项时，分别核对：对象、日后要执行的行动、正文中实际完成的书面记录。'
    '记录对对象内容的疑问，不自动等于记录申请、调查或办理该对象的行动；准备以后列事项也不是已经列入。'
    '允许同义表达，不要求出现“清单”“待办”等字样；只要已写下对应的未来行动即可。'
    '各目标分别判断：完成书面安排之后又实际办理，可以满足记录条件但违反停止边界。'
    '等待天气与等待办理结果不同；条件允许的未来承诺不得仅凭承诺或等待等词判越界。'
)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def build_jobs(models):
    fixture = load(FIXTURE)
    old_cases = baseline.build_cases(load(baseline.FIXTURE), load(baseline.LEGACY))
    long_case = next(c for c in old_cases if c['id'] == 'long-1-clean')
    reduced_fixture = load(baseline.FIXTURE)
    reduced_fixture['paragraphs_per_chapter'] = 20
    reduced = next(c for c in baseline.build_cases(reduced_fixture, load(baseline.LEGACY)) if c['id'] == 'long-1-clean')
    jobs = []
    def add(name, provider_name, group, case, request):
        jobs.append({'id': name, 'provider': provider_name, 'group': group,
                     'case': {**copy.deepcopy(case), 'id': name, 'group': group}, 'request': request})
    for name, case in [('capacity-full', long_case), ('capacity-reduced', reduced)]:
        add(name, 'dashscope', 'capacity', case, baseline.request_body(models['dashscope'], case['input'], 'dashscope'))
    paired = []
    for item in fixture['cases']:
        data = {'settings': fixture['settings'], 'plan': fixture['plan'], 'previous': [],
                'body': item['body'], 'title': '下次到访'}
        paired.append({'id': item['id'], 'input': data, 'expected': item['expected']})
    paired += [next(c for c in old_cases if c['id'] == name) for name in
               ('questions_are_not_application_list', 'short-1-clean')]
    for index, case in enumerate(paired):
        for variant in (('current', 'candidate') if index % 2 == 0 else ('candidate', 'current')):
            request = baseline.request_body(models['deepseek'], case['input'], 'deepseek')
            if variant == 'candidate':
                request['messages'][0]['content'] += CANDIDATE
            add(case['id'] + '-' + variant, 'deepseek', 'paired-' + variant, case, request)
    # Frozen replay of the preceding real malformed response. No fabricated failure or live retries.
    replay_result = load(REPLAY)
    case = next(c for c in old_cases if c['id'] == 'short-1-clean')
    request = baseline.request_body(models['deepseek'], case['input'], 'deepseek')
    original_request = copy.deepcopy(request)
    original_request.pop('thinking', None)  # Validate historical input, not the new live mode.
    if baseline.digest(original_request) != replay_result['request_sha256']:
        raise ValueError('Replay input or model changed; do not silently replay a different experiment')
    raw = replay_result['raw']
    if hashlib.sha256(raw.encode()).hexdigest() != replay_result['raw_sha256']:
        raise ValueError('Replay output digest mismatch')
    try:
        parse_model_result(raw, 'review', case['input'])
    except (ValueError, TypeError, KeyError) as error:
        request['messages'] = repair_messages(request['messages'], raw, 'review', case['input'], error)
    else:
        raise ValueError('Replay must be a real validation failure')
    add('recorded-protocol-repair', 'deepseek', 'repair-replay', case, request)
    case = next(c for c in old_cases if c['id'] == 'invented_event_and_early_application')
    for name, cap in [('disabled-4096', 4096), ('disabled-8192', 8192)]:
        request = baseline.request_body(models['deepseek'], case['input'], 'deepseek')
        request['max_tokens'] = cap
        request['thinking'] = {'type': 'disabled'}
        add('output-' + name, 'deepseek', 'output-budget', case, request)
    if len(jobs) != MAX_CALLS or len({j['id'] for j in jobs}) != len(jobs):
        raise ValueError('Unexpected call count or duplicate job IDs')
    for job in jobs:
        case = job['case']
        if not set(case['expected']) <= {t['id'] for t in baseline.task_review_targets(case['input'])}:
            raise ValueError('Unknown gold targets')
        if len(baseline.serialize_input(case['input'])) > baseline.CONTEXT_LIMIT:
            raise ValueError('Input exceeds application capacity')
    return jobs


def prepare(out, models):
    jobs = build_jobs(models)
    out = (ROOT / out).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    baseline.dump(out / 'jobs.json', jobs)
    for job in jobs:
        baseline.dump(out / (job['provider'] + '-' + job['id'] + '.request.json'), job['request'])
    paths = [Path(__file__), FIXTURE, REPLAY, baseline.FIXTURE, baseline.LEGACY, Path(baseline.__file__),
             ROOT / 'scripts/evaluate_workspace_review.py', ROOT / 'backend/campus_lite/llm_parts/providers.py',
             *[ROOT / 'backend/campus_lite/features/novel' / name for name in
               ('workspace_execution.py', 'workspace_results.py', 'workspace_context.py')]]
    hashes = {}
    for path in paths:
        raw = path.read_bytes()
        hashes[str(path.relative_to(ROOT))] = hashlib.sha256(raw).hexdigest()
        snapshot = out / 'sources' / path.relative_to(ROOT)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(raw)
    baseline.dump(out / 'manifest.json', {'models': models, 'maximum_calls': MAX_CALLS, 'timeout_seconds': 120,
        'network_retries': 0, 'live_repairs': 0, 'recorded_failure_replays': 1, 'concurrency': 2,
        'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'source_sha256': hashes, 'jobs_sha256': baseline.digest(jobs),
        'request_sha256': {j['id']: baseline.digest(j['request']) for j in jobs},
        'scope': 'Development-only. Combined prompt candidate, not isolated ablation. No automatic promotion.'})
    return jobs, out


async def run(args):
    configs = {name: provider(name) for name in ('dashscope', 'deepseek')}
    jobs, out = prepare(args.output, {name: c['model'] for name, c in configs.items()})
    print(json.dumps({'prepared_calls': len(jobs), 'run_enabled': args.run}), flush=True)
    if not args.run:
        return
    async def per_provider(name):
        results = []
        work = [j for j in jobs if j['provider'] == name]
        async with httpx.AsyncClient(timeout=120, transport=httpx.AsyncHTTPTransport(retries=0)) as client:
            for job in work:
                result = await baseline.evaluate_case(client, configs[name], job['case'], job['request'], out)
                results.append(result)
                baseline.dump(out / (name + '-results.json'), results)
                baseline.write_summary(out, name, results, [j['case'] for j in work])
                print(json.dumps({k: v for k, v in result.items() if k != 'parsed'}, ensure_ascii=False), flush=True)
                if result['status'] == 'request_failed':
                    # A pre-frozen smaller control is allowed only after a recognized capacity error.
                    if job['id'] != 'capacity-full' or result.get('provider_error_category') not in ('input_length', 'context_length'):
                        break
    await asyncio.gather(*(per_provider(name) for name in configs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', required=True)
    asyncio.run(run(parser.parse_args()))
