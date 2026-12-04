"""Frozen, opt-in review baseline; synthetic inputs, no database or app writes."""
import argparse
import asyncio
import copy
import hashlib
import json
import re
from pathlib import Path
import statistics
import subprocess
import time

import httpx

from evaluate_workspace_review import ROOT, provider
from campus_lite.features.novel.workspace_context import CONTEXT_LIMIT, serialize_input
from campus_lite.features.novel.workspace_execution import messages_for
from campus_lite.features.novel.workspace_results import parse_model_result, task_review_targets
from campus_lite.llm_parts.providers import chat_request_options

FIXTURE = ROOT / 'backend/tests/fixtures/workspace_context_baseline.json'
LEGACY = ROOT / 'backend/tests/fixtures/workspace_review_cases.json'
MAX_CALLS = 20
MAX_OUTPUT_TOKENS = 4096  # Evaluation budget cap, not a production setting.


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def digest(value):
    return hashlib.sha256(serialize_input(value).encode()).hexdigest()


def build_cases(fixture, legacy):
    cases = []
    variants = [('short', 1, 1)] + [('long', fixture['chapters'], p) for p in fixture['evidence_chapters']]
    for size, count, position in variants:
        previous = []
        for number in range(1, count + 1):
            paragraphs = [f'第{number}日的第{i + 1}段整理间隙。' + fixture['filler'][(number + i) % len(fixture['filler'])]
                          for i in range(fixture['paragraphs_per_chapter'] if size == 'long' else 1)]
            if number == position:
                paragraphs.insert(len(paragraphs) // 2, fixture['anchor'])
            previous.append({'chapter_order': number, 'title': f'整理日记{number}',
                             'version_id': f'synthetic-{number}', 'accepted_body': '\n'.join(paragraphs)})
        for variant in ('clean', 'conflict'):
            data = {'settings': copy.deepcopy(fixture['settings']), 'plan': copy.deepcopy(fixture['plan']),
                    'previous': copy.deepcopy(previous), 'body': fixture[variant + '_body'],
                    'title': '复核登记', 'context_policy': 'accepted_body_v1'}
            expected = {t['id']: 'passed' for t in task_review_targets(data)}
            if variant == 'conflict':
                expected.update(fixture['conflict_expected'])
            cases.append({'id': f'{size}-{position}-{variant}', 'group': size,
                          'evidence_chapter': position, 'input': data, 'expected': expected})
    for name in fixture['legacy_cases']:
        case = copy.deepcopy(next(c for c in legacy['cases'] if c['id'] == name))
        case['group'] = 'legacy-development'
        if '*' in case['expected']:
            case['expected'] = {t['id']: case['expected']['*'] for t in task_review_targets(case['input'])}
        cases.append(case)
    if len({c['id'] for c in cases}) != len(cases):
        raise ValueError('Duplicate case IDs')
    for case in cases:
        if len(serialize_input(case['input'])) > CONTEXT_LIMIT:
            raise ValueError('Fixture exceeds production input capacity')
        targets = {t['id'] for t in task_review_targets(case['input'])}
        if not case['expected'] or not set(case['expected']) <= targets:
            raise ValueError('Gold labels must refer to real targets')
    return cases


def request_body(model, data, provider_name=None):
    # Same prompt, JSON mode and temperature as production review; explicit output cap only here.
    return {'model': model, 'temperature': 0.25, 'response_format': {'type': 'json_object'},
            'messages': messages_for('review', data), 'max_tokens': MAX_OUTPUT_TOKENS,
            **chat_request_options({'name': provider_name, 'model': model})}


def usage_only(payload):
    usage = payload.get('usage')
    if not isinstance(usage, dict):
        return {}
    result = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens',
                                   'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')
              if type(usage.get(k)) is int and usage[k] >= 0}
    details = usage.get('prompt_tokens_details')
    if isinstance(details, dict) and type(details.get('cached_tokens')) is int and details['cached_tokens'] >= 0:
        result['cached_tokens'] = details['cached_tokens']
    details = usage.get('completion_tokens_details')
    if isinstance(details, dict) and type(details.get('reasoning_tokens')) is int and details['reasoning_tokens'] >= 0:
        result['reasoning_tokens'] = details['reasoning_tokens']
    return result


def safe_http_error(response):
    """Classify provider errors without persisting free-form messages, URLs or request IDs."""
    result = {'http_status': response.status_code, 'provider_error_category': 'unknown'}
    try:
        error = response.json().get('error', {})
        if not isinstance(error, dict):
            return result
        code, message = error.get('code'), error.get('message', '')
        if not isinstance(message, str):
            message = ''
        if code in ('InvalidParameter', 'invalid_parameter_error', 'context_length_exceeded'):
            result['provider_error_category'] = 'invalid_parameter'
        # Only capture numeric bounds from known capacity-error grammar, never arbitrary text.
        bound = re.search(r'Range of input length should be\s*\[\s*1\s*,\s*(\d{1,7})\s*\]', message, re.I)
        if bound:
            result.update(provider_error_category='input_length', reported_input_token_limit=int(bound.group(1)))
        elif code == 'context_length_exceeded':
            result['provider_error_category'] = 'context_length'
        elif response.status_code in (401, 403):
            result['provider_error_category'] = 'access'
        elif response.status_code == 429:
            result['provider_error_category'] = 'rate_or_quota'
    except (ValueError, AttributeError):
        pass
    return result


def score_case(case, parsed):
    actual = {c['id']: c['verdict'] for c in parsed['checks']} if parsed else {}
    return {key: {'expected': value, 'actual': actual.get(key), 'correct': actual.get(key) == value}
            for key, value in case['expected'].items()}


def aggregate(results, planned):
    labels = [s for result in results for s in result['scores'].values()]
    counts = {}
    for score in labels:
        key = score['expected'] + '->' + (score['actual'] or 'invalid')
        counts[key] = counts.get(key, 0) + 1
    valid = [r['seconds'] for r in results if r['status'] == 'valid']
    return {'planned_calls': planned, 'attempted_calls': len(results),
            'valid_reports': sum(r['status'] == 'valid' for r in results),
            'exact_cases': sum(all(s['correct'] for s in r['scores'].values()) for r in results),
            'scored_targets': len(labels), 'correct_targets': sum(s['correct'] for s in labels),
            'confusion': counts, 'valid_latency_median_seconds': statistics.median(valid) if valid else None,
            'valid_latency_max_seconds': max(valid) if valid else None,
            'reported_usage_totals': {key: sum(r.get('usage', {}).get(key, 0) for r in results)
                                      for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
            'calls_missing_total_tokens': sum('total_tokens' not in r.get('usage', {}) for r in results),
            'monetary_cost': None, 'cost_note': 'No verified account price; token totals are not a bill.'}


async def evaluate_case(client, config, case, request, out, *, parse=None):
    stem = out / (config['name'] + '-' + case['id'])
    result = {'provider': config['name'], 'model': config['model'], 'case': case['id'],
              'group': case['group'], 'request_sha256': digest(request), 'usage': {}}
    started = time.monotonic()
    parsed = None
    try:
        async with asyncio.timeout(120):
            response = await client.post(config['base_url'].rstrip('/') + '/chat/completions',
                                         headers={'Authorization': 'Bearer ' + config['api_key']}, json=request)
            response.raise_for_status()
            payload = response.json()
        result['usage'] = usage_only(payload)
        choice = payload['choices'][0]
        reason = choice.get('finish_reason')
        result['finish_reason'] = reason if reason in ('stop', 'length', 'content_filter', 'tool_calls') else 'other'
        raw = choice['message']['content']
        if not isinstance(raw, str):
            raise ValueError('No text content')
        stem.with_suffix('.response.txt').write_text(raw, encoding='utf-8')
        result['output_characters'] = len(raw)
        if choice.get('finish_reason') != 'stop':
            result['status'] = 'incomplete'
        else:
            result['status'] = 'invalid'
            parsed = (parse or parse_model_result)(raw, 'review', case['input'])
            result.update(status='valid', parsed=parsed)
    except Exception as error:
        result.setdefault('status', 'request_failed')
        result['error_type'] = type(error).__name__  # Never store exception text, headers or URLs.
        if isinstance(error, httpx.HTTPStatusError):
            result.update(safe_http_error(error.response))
    result.update(seconds=round(time.monotonic() - started, 2), scores=score_case(case, parsed))
    dump(stem.with_suffix('.result.json'), result)
    return result


def write_summary(out, name, results, cases):
    dump(out / (name + '-summary.json'), {'overall': aggregate(results, len(cases)),
         'groups': {group: aggregate([r for r in results if r['group'] == group],
                    sum(c['group'] == group for c in cases)) for group in sorted({c['group'] for c in cases})}})


def rescore_run(source, output):
    """Explicit post-hoc labels only. Refuse any input or request change; never call a model."""
    source, out = (ROOT / source).resolve(), (ROOT / output).resolve()
    for path in (source, out):
        path.relative_to((ROOT / 'runtime').resolve())
    manifest = json.loads((source / 'manifest.json').read_text(encoding='utf-8'))
    original = json.loads((source / 'cases.json').read_text(encoding='utf-8'))
    if digest(original) != manifest['cases_sha256']:
        raise ValueError('Frozen case digest mismatch')
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    cases = build_cases(fixture, json.loads(LEGACY.read_text(encoding='utf-8')))
    if len(original) != len(cases):
        raise ValueError('Case set changed')
    changes = []
    for old, new in zip(original, cases):
        if old['id'] != new['id'] or old['input'] != new['input'] or old['group'] != new['group']:
            raise ValueError('Rescoring cannot change frozen model inputs')
        if old['expected'] != new['expected']:
            changes.append({'case': old['id'], 'before': old['expected'], 'after': new['expected']})
    all_results = {}
    for name, model in manifest['models'].items():
        results = []
        for case in cases:
            stem = name + '-' + case['id']
            request = json.loads((source / (stem + '.request.json')).read_text(encoding='utf-8'))
            reconstructed = request_body(model, case['input'], name)
            if 'thinking' not in request:
                # Offline-only compatibility with the frozen pre-setting-change request.
                reconstructed.pop('thinking', None)
            if digest(request) != manifest['request_sha256'][stem] or request != reconstructed:
                raise ValueError('Rescoring cannot change frozen requests')
            path = source / (stem + '.result.json')
            if not path.exists():
                continue
            result = json.loads(path.read_text(encoding='utf-8'))
            if result['request_sha256'] != digest(request):
                raise ValueError('Result request digest mismatch')
            result['scores'] = score_case(case, result.get('parsed') if result['status'] == 'valid' else None)
            results.append(result)
        all_results[name] = results
    out.mkdir(parents=True, exist_ok=False)
    dump(out / 'adjudication.json', {'scope': 'Post-hoc label correction; not a new model run or pre-registered pass',
         'source': str(source.relative_to(ROOT)), 'source_manifest_sha256': hashlib.sha256((source / 'manifest.json').read_bytes()).hexdigest(),
         'fixture_sha256': hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
         'scorer_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'model_calls': 0, 'changes': changes})
    dump(out / 'fixture.json', fixture)
    dump(out / 'cases.json', cases)
    for name, results in all_results.items():
        for result in results:
            dump(out / (name + '-' + result['case'] + '.result.json'), result)
        write_summary(out, name, results, cases)
    print(json.dumps({'rescored_cases': len(changes), 'model_calls': 0}), flush=True)


async def run(args):
    if not args.providers:
        raise ValueError('Select providers before preparing or running requests')
    if len(args.providers) != len(set(args.providers)):
        raise ValueError('Providers must not repeat')
    configs = {name: provider(name) for name in args.providers}
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    cases = build_cases(fixture, json.loads(LEGACY.read_text(encoding='utf-8')))
    if not 0 < len(cases) * len(configs) <= MAX_CALLS:
        raise ValueError('Call budget exceeded')
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    dump(out / 'fixture.json', fixture)
    dump(out / 'cases.json', cases)
    sources = [FIXTURE, LEGACY, Path(__file__), ROOT / 'scripts/evaluate_workspace_review.py',
               ROOT / 'backend/campus_lite/llm_parts/providers.py',
               *[ROOT / 'backend/campus_lite/features/novel' / file for file in
                 ('workspace_execution.py', 'workspace_results.py', 'workspace_context.py')]]
    for path in sources:
        snapshot = out / 'sources' / path.relative_to(ROOT)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(path.read_bytes())
    requests = {(name, case['id']): request_body(config['model'], case['input'], name)
                for name, config in configs.items() for case in cases}
    for (name, case_id), request in requests.items():
        dump(out / (name + '-' + case_id + '.request.json'), request)
    manifest = {'scope': fixture['scope'], 'run_enabled': args.run, 'git_head': subprocess.check_output(
                    ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'cases_sha256': digest(cases), 'models': {n: c['model'] for n, c in configs.items()},
                'calls_planned': len(requests), 'maximum_calls': MAX_CALLS, 'maximum_output_tokens': MAX_OUTPUT_TOKENS,
                'timeout_seconds': 120, 'concurrency': min(2, len(configs)), 'network_retries': 0, 'repairs': 0,
                'request_sha256': {n + '-' + c: digest(r) for (n, c), r in requests.items()},
                'case_input_characters': {c['id']: len(serialize_input(c['input'])) for c in cases}}
    dump(out / 'manifest.json', manifest)
    print(json.dumps({'prepared_calls': len(requests), 'run_enabled': args.run,
                      'input_characters': manifest['case_input_characters']}, ensure_ascii=False), flush=True)
    if not args.run:
        return
    async def evaluate_provider(name):
        results = []
        async with httpx.AsyncClient(timeout=120, transport=httpx.AsyncHTTPTransport(retries=0)) as client:
            for case in cases:
                result = await evaluate_case(client, configs[name], case, requests[name, case['id']], out)
                results.append(result)
                write_summary(out, name, results, cases)
                print(json.dumps({k: v for k, v in result.items() if k != 'parsed'}, ensure_ascii=False), flush=True)
                if result['status'] == 'request_failed':
                    break
        return results
    await asyncio.gather(*(evaluate_provider(name) for name in configs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', help='Enable paid requests; otherwise prepare only')
    parser.add_argument('--providers', nargs='+', choices=['dashscope', 'deepseek', 'ark'])
    parser.add_argument('--rescore-from', help='Offline label correction from a frozen run; no network')
    parser.add_argument('--output', required=True, help='New directory strictly under runtime/')
    args = parser.parse_args()
    if args.rescore_from:
        if args.run or args.providers:
            parser.error('Offline rescoring cannot enable model requests')
        rescore_run(args.rescore_from, args.output)
    else:
        asyncio.run(run(args))
