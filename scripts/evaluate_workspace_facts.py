"""Opt-in paid diagnostics; immutable runtime artifacts, no app DB or settings writes."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import time

from evaluate_workspace_review import ROOT, provider, score
from campus_lite.llm import LlmClient
from campus_lite.features.novel.workspace_execution import messages_for, parse_model_result
from workspace_fact_evaluation import atomic_messages, parse_atomic, support_messages, parse_support


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def jobs(fixture):
    for index, case in enumerate(fixture['extraction']):
        # Alternate order; both prompts see the exact same body, neither sees labels.
        for protocol in (('current-v2', 'atomic-candidate') if index % 2 == 0 else ('atomic-candidate', 'current-v2')):
            data = {'body': case['body']}
            current = protocol == 'current-v2'
            yield (case['id'] + '-' + protocol,
                   messages_for('extract_facts', data) if current else atomic_messages(case['body']),
                   lambda raw, data=data, current=current: parse_model_result(raw, 'extract_facts', data) if current else parse_atomic(raw, data['body']),
                   None)
    cases = fixture.get('support', [])
    if cases:
        yield ('citation-support', support_messages(cases), lambda raw: parse_support(raw, cases),
               {case['id']: case['expected'] for case in cases})
    handoff = fixture.get('handoff', {})
    for case in handoff.get('cases', []):
        data = {key: handoff[key] for key in ('settings', 'previous', 'plan')}
        data['body'] = case['body']
        yield (case['id'], messages_for('review', data),
               lambda raw, data=data: parse_model_result(raw, 'review', data), case['expected'])


async def run(args):
    config = provider(args.provider)
    filename = 'workspace_fact_holdout.json' if args.split == 'holdout' else 'workspace_fact_cases.json'
    fixture_path = ROOT / 'backend/tests/fixtures' / filename
    fixture = json.loads(fixture_path.read_text(encoding='utf-8'))
    out = (ROOT / args.output).resolve()
    out.relative_to((ROOT / 'runtime').resolve())
    out.mkdir(parents=True, exist_ok=False)
    work = list(jobs(fixture))
    dump(out / 'fixture.json', fixture)
    fingerprints = {}
    for path in [fixture_path, Path(__file__), ROOT / 'scripts/workspace_fact_evaluation.py',
                 ROOT / 'backend/campus_lite/features/novel/workspace_execution.py',
                 ROOT / 'backend/campus_lite/features/novel/workspace_results.py']:
        fingerprints[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    dump(out / 'manifest.json', {'provider': args.provider, 'model': config['model'],
         'temperature': 0.25, 'automatic_repairs': 0, 'calls_planned': len(work),
         'scope': fixture['scope'], 'split': args.split, 'fingerprints': fingerprints})
    # Freeze all requests before the first call. No adaptive edits or retries.
    for name, messages, _, _ in work:
        dump(out / (name + '.request.json'), messages)
    client = LlmClient(); client.provider = config
    results = []
    for name, messages, parse, expected in work:
        result = {'case': name, 'status': 'pending'}
        start = time.monotonic()
        try:
            async with asyncio.timeout(120):
                raw = await client.chat_complete(messages, temperature=0.25, timeout_ms=120000, require_complete=True)
            (out / (name + '.response.txt')).write_text(raw, encoding='utf-8')
            parsed = parse(raw)
            result.update(status='valid', parsed=parsed)
            if expected is not None:
                result['scores'] = score(parsed, expected)
            else:
                result['semantic_status'] = 'requires_human_review'
        except Exception as error:
            result.update(status='invalid' if (out / (name + '.response.txt')).exists() else 'request_failed',
                          error_type=type(error).__name__)
        result['seconds'] = round(time.monotonic() - start, 2)
        dump(out / (name + '.result.json'), result)
        results.append(result)
        dump(out / 'summary.json', results)
        print(json.dumps({key: value for key, value in result.items() if key != 'parsed'}, ensure_ascii=False), flush=True)
        if result['status'] == 'request_failed':
            break


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--provider', choices=['dashscope', 'deepseek', 'ark'], required=True)
    parser.add_argument('--split', choices=['development', 'holdout'], default='development')
    parser.add_argument('--output', required=True, help='New directory strictly under runtime/')
    args = parser.parse_args()
    if not args.run:
        parser.error('Real API calls require --run')
    asyncio.run(run(args))
