"""Explicit real-API review benchmark. Never writes projects or changes live settings."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from campus_lite.llm import LlmClient
from campus_lite.features.novel.workspace_execution import messages_for, parse_model_result


def provider(name):
    prefix = name.upper()
    defaults = {'dashscope': ('https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen-plus-character'),
                'deepseek': ('https://api.deepseek.com', 'deepseek-chat'),
                'ark': ('https://ark.cn-beijing.volces.com/api/v3', '')}
    base, model = defaults[name]
    config = {'name': name, 'api_key': os.getenv(prefix + '_API_KEY'),
              'base_url': os.getenv(prefix + '_BASE_URL') or os.getenv(prefix + '_BASE') or base,
              'model': os.getenv(prefix + '_MODEL') or model, 'timeout_ms': 120000}
    if not all(config[key] for key in ('api_key', 'base_url', 'model')):
        raise ValueError('Selected provider is not configured')
    return config


def score(result, expected):
    checks = {check['id']: check['verdict'] for check in result['checks']}
    targets = checks if '*' in expected else expected
    return {key: {'expected': expected.get('*', expected.get(key)), 'actual': checks.get(key),
                  'correct': checks.get(key) == expected.get('*', expected.get(key))} for key in targets}


async def run(args):
    if len(args.providers) != len(set(args.providers)):
        raise ValueError('Provider names must not repeat')
    configs = {name: provider(name) for name in args.providers}
    fixture = ROOT / 'backend/tests/fixtures/workspace_review_cases.json'
    cases = [c for c in json.loads(fixture.read_text(encoding='utf-8'))['cases'] if c['split'] == args.split]
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    manifest = out / 'manifest.json'
    if manifest.exists(): raise ValueError('Use a new output directory; existing runs are immutable')
    manifest.write_text(json.dumps({'fixture_sha256': hashlib.sha256(fixture.read_bytes()).hexdigest(),
        'providers': args.providers, 'split': args.split, 'temperature': 0.25, 'timeout_seconds': 120,
        'automatic_repairs': 0, 'protocol': args.protocol}, indent=2), encoding='utf-8')
    gate = asyncio.Semaphore(2)
    async def evaluate(name):
        client = LlmClient(); client.provider = configs[name]
        for case in cases:
            stem = out / (name + '-' + case['id'])
            if args.protocol == 'grounded-v3':
                from workspace_review_grounding import grounded_messages, parse_grounded
                messages = grounded_messages(case['input'])
            else:
                messages = messages_for('review', case['input'])
            stem.with_suffix('.request.json').write_text(json.dumps(messages, ensure_ascii=False, indent=2), encoding='utf-8')
            result = {'provider': name, 'model': client.provider['model'], 'case': case['id'], 'status': 'pending',
                      'prompt_sha256': hashlib.sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest()}
            start = time.monotonic()
            try:
                async with gate, asyncio.timeout(120):
                    raw = await client.chat_complete(messages, temperature=0.25, timeout_ms=120000, require_complete=True)
                stem.with_suffix('.response.txt').write_text(raw, encoding='utf-8')
                parsed = parse_grounded(raw, case['input']) if args.protocol == 'grounded-v3' else parse_model_result(raw, 'review', case['input'])
                result.update(status='valid', parsed=parsed, scores=score(parsed, case['expected']))
            except Exception as error:
                # Do not persist provider messages/URLs/headers or credentials.
                result.update(status='invalid' if stem.with_suffix('.response.txt').exists() else 'request_failed', error_type=type(error).__name__)
            result['seconds'] = round(time.monotonic() - start, 2)
            stem.with_suffix('.result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({k:v for k,v in result.items() if k != 'parsed'}, ensure_ascii=False), flush=True)
            if result['status'] == 'request_failed':
                # Avoid spending calls against an unavailable account or endpoint.
                break
    await asyncio.gather(*(evaluate(name) for name in args.providers))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', help='Explicitly enable paid remote requests')
    parser.add_argument('--providers', nargs='+', choices=['dashscope', 'deepseek', 'ark'], required=True)
    parser.add_argument('--split', choices=['development', 'holdout'], default='development')
    parser.add_argument('--protocol', choices=['current-v2', 'grounded-v3'], default='current-v2')
    parser.add_argument('--output', required=True, help='New directory under the project for results')
    args = parser.parse_args()
    if not args.run: parser.error('This benchmark requires --run for real API calls')
    asyncio.run(run(args))
