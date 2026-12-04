"""Opt-in three-call smoke check for the requested Qwen model and DeepSeek mode."""
import argparse
import asyncio
import hashlib
from pathlib import Path
import json

import httpx

import evaluate_workspace_context as baseline
from evaluate_workspace_review import ROOT, provider


async def run(args):
    configs = {name: provider(name) for name in ('dashscope', 'deepseek')}
    if configs['dashscope']['model'] != 'qwen4-35b-a3b':
        raise ValueError('DASHSCOPE_MODEL overrides the requested model; inspect the model setting before calling')
    cases = baseline.build_cases(json.loads(baseline.FIXTURE.read_text(encoding='utf-8')),
                                 json.loads(baseline.LEGACY.read_text(encoding='utf-8')))
    selected = [('dashscope', 'short-1-clean'), ('dashscope', 'long-1-clean'),
                ('deepseek', 'invented_event_and_early_application')]
    jobs = [{'provider': name, 'case': next(c for c in cases if c['id'] == case_id)} for name, case_id in selected]
    for job in jobs:
        config = configs[job['provider']]
        job['request'] = baseline.request_body(config['model'], job['case']['input'], job['provider'])
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    baseline.dump(out / 'jobs.json', jobs)
    paths = [Path(__file__), Path(baseline.__file__), ROOT / 'scripts/evaluate_workspace_review.py',
             baseline.FIXTURE, baseline.LEGACY, ROOT / 'backend/campus_lite/llm_parts/providers.py',
             ROOT / 'backend/campus_lite/features/novel/workspace_execution.py',
             ROOT / 'backend/campus_lite/features/novel/workspace_results.py',
             ROOT / 'backend/campus_lite/features/novel/workspace_context.py']
    hashes = {}
    for path in paths:
        raw = path.read_bytes()
        hashes[str(path.relative_to(ROOT))] = hashlib.sha256(raw).hexdigest()
        snapshot = out / 'sources' / path.relative_to(ROOT)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(raw)
    baseline.dump(out / 'manifest.json', {'maximum_calls': 3, 'network_retries': 0, 'repairs': 0,
        'models': {k: v['model'] for k, v in configs.items()}, 'jobs_sha256': baseline.digest(jobs),
        'source_sha256': hashes, 'scope': 'Configuration smoke check, not a fresh quality benchmark'})
    for job in jobs:
        baseline.dump(out / (job['provider'] + '-' + job['case']['id'] + '.request.json'), job['request'])
    if not args.run:
        return
    async def evaluate(name):
        results = []
        async with httpx.AsyncClient(timeout=120, transport=httpx.AsyncHTTPTransport(retries=0)) as client:
            for job in [j for j in jobs if j['provider'] == name]:
                result = await baseline.evaluate_case(client, configs[name], job['case'], job['request'], out)
                results.append(result)
                baseline.dump(out / (name + '-results.json'), results)
                print(json.dumps({k: v for k, v in result.items() if k != 'parsed'}, ensure_ascii=False), flush=True)
                if result['status'] == 'request_failed':
                    break
    await asyncio.gather(*(evaluate(name) for name in configs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', required=True)
    asyncio.run(run(parser.parse_args()))
