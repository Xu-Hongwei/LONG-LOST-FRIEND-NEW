"""Frozen paired validation on the requested model settings; never auto-promotes prompts."""
import argparse
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import subprocess

import httpx

import evaluate_workspace_context as baseline
from evaluate_workspace_diagnostics import CANDIDATE, load
from evaluate_workspace_review import ROOT, provider

FIXTURE = ROOT / 'backend/tests/fixtures/workspace_review_validation.json'
HANDOFF = ROOT / 'backend/tests/fixtures/workspace_handoff_comparison.json'
MAX_CALLS = 48
DEFAULT_OUTPUT_TOKENS = 8192


def build_cases():
    fixture = load(FIXTURE)
    by_id = {c['id']: c for c in fixture['cases']}
    cases = []
    for item in fixture['cases']:
        data = {'settings': copy.deepcopy(fixture['settings']), 'plan': copy.deepcopy(fixture['plan']),
                'previous': copy.deepcopy(item.get('previous', by_id.get(item.get('previous_from'), {}).get('previous', []))),
                'body': item['body'], 'title': '修复安排'}
        if 'requirements' in item:
            data['plan'].update(goal='准确记录当前保管情况。', requirements=item['requirements'])
        revision = item.get('revision_request', by_id.get(item.get('revision_from'), {}).get('revision_request'))
        if revision:
            data['revision_request'] = copy.deepcopy(revision)
        cases.append({'id': item['id'], 'input': data, 'expected': copy.deepcopy(item['expected']), 'group': 'new'})
    for case in load(baseline.LEGACY)['cases']:
        if case['id'] in fixture['legacy_review']:
            cases.append({'id': case['id'], 'input': case['input'], 'expected': case['expected'], 'group': 'regression'})
    for case in load(HANDOFF)['cases']:
        if case['id'] in fixture['legacy_handoff']:
            cases.append({'id': case['id'], 'input': case['data'], 'expected': case['expected'], 'group': 'regression'})
    if len(cases) != 12 or len({c['id'] for c in cases}) != 12:
        raise ValueError('Unexpected case set')
    for case in cases:
        if not set(case['expected']) <= {t['id'] for t in baseline.task_review_targets(case['input'])}:
            raise ValueError('Gold target missing')
        if len(baseline.serialize_input(case['input'])) > baseline.CONTEXT_LIMIT:
            raise ValueError('Input exceeds application capacity')
    return cases


def build_jobs(models, max_output_tokens=DEFAULT_OUTPUT_TOKENS):
    if max_output_tokens not in (4096, 8192, 16384):
        raise ValueError('Choose a documented bounded output budget')
    jobs = []
    for name, model in models.items():
        for index, case in enumerate(build_cases()):
            for variant in (('current', 'candidate') if index % 2 == 0 else ('candidate', 'current')):
                request = baseline.request_body(model, case['input'], name)
                request['max_tokens'] = max_output_tokens
                if variant == 'candidate':
                    request['messages'][0]['content'] += CANDIDATE
                jobs.append({'id': case['id'] + '-' + variant, 'provider': name, 'variant': variant,
                             'case': {**copy.deepcopy(case), 'id': case['id'] + '-' + variant}, 'request': request})
    if len(jobs) != MAX_CALLS:
        raise ValueError('Expected two providers and a fixed call budget')
    return jobs


def score(case, result):
    actual = {c['id']: c['verdict'] for c in result.get('parsed', {}).get('checks', [])}
    return {key: {'expected': allowed, 'actual': actual.get(key),
                  'correct': actual.get(key) in (allowed if isinstance(allowed, list) else [allowed])}
            for key, allowed in case['expected'].items()}


def summary(results, jobs):
    groups = {}
    for name in sorted({j['provider'] for j in jobs}):
        for variant in ('current', 'candidate'):
            selected = [r for r in results if r['provider'] == name and r['variant'] == variant]
            groups[name + '-' + variant] = {
                'planned': sum(j['provider'] == name and j['variant'] == variant for j in jobs),
                'attempted': len(selected), 'valid': sum(r['status'] == 'valid' for r in selected),
                'exact_cases': sum(all(s['correct'] for s in r['scores'].values()) for r in selected),
                'targets': sum(len(r['scores']) for r in selected),
                'correct_targets': sum(s['correct'] for r in selected for s in r['scores'].values()),
                'failed_cases': [r['case'] for r in selected if not all(s['correct'] for s in r['scores'].values())]}
    return groups


async def run(args):
    configs = {name: provider(name) for name in ('dashscope', 'deepseek')}
    jobs = build_jobs({n: c['model'] for n, c in configs.items()}, args.max_output_tokens)
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    baseline.dump(out / 'jobs.json', jobs)
    paths = [FIXTURE, HANDOFF, baseline.LEGACY, Path(__file__), Path(baseline.__file__),
             ROOT / 'scripts/evaluate_workspace_diagnostics.py', ROOT / 'scripts/evaluate_workspace_review.py',
             ROOT / 'backend/campus_lite/llm_parts/providers.py',
             *[ROOT / 'backend/campus_lite/features/novel' / p for p in
               ('workspace_execution.py', 'workspace_results.py', 'workspace_context.py')]]
    hashes = {}
    for path in paths:
        raw = path.read_bytes()
        hashes[str(path.relative_to(ROOT))] = hashlib.sha256(raw).hexdigest()
        snapshot = out / 'sources' / path.relative_to(ROOT)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(raw)
    baseline.dump(out / 'manifest.json', {'models': {n: c['model'] for n, c in configs.items()},
        'maximum_calls': MAX_CALLS, 'repairs': 0, 'network_retries': 0, 'timeout_seconds': 120,
        'max_output_tokens': args.max_output_tokens, 'concurrency': 2, 'source_sha256': hashes,
        'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'jobs_sha256': baseline.digest(jobs), 'candidate_sha256': hashlib.sha256(CANDIDATE.encode()).hexdigest(),
        'gate': 'Candidate must complete all 12 cases per provider with valid structure and all labeled targets correct; no automatic promotion.'})
    for job in jobs:
        baseline.dump(out / (job['provider'] + '-' + job['id'] + '.request.json'), job['request'])
    print(json.dumps({'prepared': len(jobs), 'run': args.run}), flush=True)
    if not args.run:
        return
    results = []
    async def per_provider(name):
        async with httpx.AsyncClient(timeout=120, transport=httpx.AsyncHTTPTransport(retries=0)) as client:
            for job in [j for j in jobs if j['provider'] == name]:
                result = await baseline.evaluate_case(client, configs[name], job['case'], job['request'], out)
                result.update(variant=job['variant'], scores=score(job['case'], result))
                baseline.dump(out / (name + '-' + job['id'] + '.result.json'), result)
                results.append(result)
                baseline.dump(out / 'summary.json', summary(results, jobs))
                print(json.dumps({k: v for k, v in result.items() if k != 'parsed'}, ensure_ascii=False), flush=True)
                if result['status'] == 'request_failed':
                    break
    await asyncio.gather(*(per_provider(name) for name in configs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--max-output-tokens', type=int, choices=[4096, 8192, 16384], default=DEFAULT_OUTPUT_TOKENS)
    parser.add_argument('--output', required=True)
    asyncio.run(run(parser.parse_args()))
