"""Separate frozen action-alignment and output-budget diagnostics. No production writes."""
import argparse
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import subprocess

import httpx

import evaluate_workspace_context as baseline
import validate_workspace_review as validation
from evaluate_workspace_review import ROOT, provider
from workspace_action_alignment import ALIGNMENT_PROMPT, parse_aligned_review

FIXTURE = ROOT / 'backend/tests/fixtures/workspace_action_alignment.json'
MAX_CALLS = 30


def build_jobs(models):
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    prior = {c['id']: c for c in validation.build_cases()}
    jobs = []
    for name, model in models.items():
        for index, spec in enumerate(fixture['cases']):
            case = copy.deepcopy(prior[spec['source']])
            case['input']['plan'].update(spec.get('plan_patch', {}))
            case.update(expected=spec['expected'], group='action-alignment')
            for variant in (('current', 'aligned') if index % 2 == 0 else ('aligned', 'current')):
                case_id = spec['id'] + '-' + variant
                request = baseline.request_body(model, case['input'], name)
                request['max_tokens'] = fixture['alignment_max_tokens']
                if variant == 'aligned':
                    request['messages'][0]['content'] += ALIGNMENT_PROMPT
                jobs.append({'id': case_id, 'provider': name, 'variant': variant,
                             'case': {**copy.deepcopy(case), 'id': case_id}, 'request': request})
    case = copy.deepcopy(prior[fixture['budget_case']])
    case['group'] = 'output-budget'
    for repeat in range(fixture['budget_repeats']):
        caps = fixture['budget_caps'] if repeat == 0 else list(reversed(fixture['budget_caps']))
        for cap in caps:
            case_id = f'author-budget-{cap}-repeat-{repeat + 1}'
            request = baseline.request_body(models['dashscope'], case['input'], 'dashscope')
            request['max_tokens'] = cap
            jobs.append({'id': case_id, 'provider': 'dashscope', 'variant': f'budget-{cap}',
                         'case': {**copy.deepcopy(case), 'id': case_id}, 'request': request})
    if len(jobs) != MAX_CALLS:
        raise ValueError('Expected exactly two providers and 30 jobs')
    for job in jobs:
        if not set(job['case']['expected']) <= {t['id'] for t in baseline.task_review_targets(job['case']['input'])}:
            raise ValueError('Unknown gold target')
        if len(baseline.serialize_input(job['case']['input'])) > baseline.CONTEXT_LIMIT:
            raise ValueError('Input over application capacity')
    return jobs


def summarize(results, jobs):
    summary = {}
    for name, variant in sorted({(j['provider'], j['variant']) for j in jobs}):
        chosen = [r for r in results if r['provider'] == name and r['variant'] == variant]
        summary[name + '-' + variant] = {
            'planned': sum(j['provider'] == name and j['variant'] == variant for j in jobs),
            'attempted': len(chosen), 'valid': sum(r['status'] == 'valid' for r in chosen),
            'exact_cases': sum(r['status'] == 'valid' and all(s['correct'] for s in r['scores'].values()) for r in chosen),
            'targets': sum(len(r['scores']) for r in chosen),
            'correct_targets': sum(s['correct'] for r in chosen for s in r['scores'].values()),
            'usage': {k: sum(r['usage'].get(k, 0) for r in chosen) for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
            'missing_usage': sum('total_tokens' not in r['usage'] for r in chosen),
            'failed_cases': [r['case'] for r in chosen if r['status'] != 'valid' or not all(s['correct'] for s in r['scores'].values())]}
    return summary


async def run(args):
    configs = {name: provider(name) for name in ('dashscope', 'deepseek')}
    jobs = build_jobs({n: c['model'] for n, c in configs.items()})
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    baseline.dump(out / 'jobs.json', jobs)
    paths = [FIXTURE, Path(__file__), ROOT / 'scripts/workspace_action_alignment.py',
             Path(baseline.__file__), Path(validation.__file__), validation.FIXTURE, validation.HANDOFF, baseline.LEGACY,
             ROOT / 'scripts/evaluate_workspace_diagnostics.py', ROOT / 'scripts/evaluate_workspace_review.py',
             ROOT / 'backend/campus_lite/llm_parts/providers.py',
             *[ROOT / 'backend/campus_lite/features/novel' / name for name in ('workspace_execution.py', 'workspace_results.py', 'workspace_context.py')]]
    hashes = {}
    for path in paths:
        raw = path.read_bytes()
        hashes[str(path.relative_to(ROOT))] = hashlib.sha256(raw).hexdigest()
        snapshot = out / 'sources' / path.relative_to(ROOT)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(raw)
    baseline.dump(out / 'manifest.json', {'models': {n: c['model'] for n, c in configs.items()},
        'maximum_calls': MAX_CALLS, 'network_retries': 0, 'repairs': 0, 'timeout_seconds': 120, 'concurrency': 2,
        'source_sha256': hashes, 'jobs_sha256': baseline.digest(jobs),
        'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'scope': 'Development-only, separate semantic and output-capacity gates. No automatic production promotion.'})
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
                    parse=parse_aligned_review if job['variant'] == 'aligned' else None)
                result.update(variant=job['variant'], scores=validation.score(job['case'], result))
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
