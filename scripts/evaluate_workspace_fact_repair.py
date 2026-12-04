"""Opt-in real-model replay of the reviewed M4h case; no application DB writes."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import time

from evaluate_workspace_review import ROOT, provider
from campus_lite.llm import LlmClient
from campus_lite.features.novel.workspace_execution import (
    messages_for, parse_model_result, parse_repaired_result, repair_messages,
)


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


async def run(args):
    config = provider(args.provider)
    fixture = ROOT / 'backend/tests/fixtures/workspace_fact_repair_case.json'
    case = json.loads(fixture.read_text(encoding='utf-8'))
    output = (ROOT / args.output).resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    messages = messages_for('extract_facts', case)
    try:
        parse_model_result(case['original'], 'extract_facts', case)
    except ValueError as error:
        repair = repair_messages(messages, case['original'], 'extract_facts', case, error)
    else:
        raise ValueError('Regression input must need structural repair')
    dump(output / 'fixture.json', case)
    dump(output / 'manifest.json', {
        'provider': args.provider, 'model': config['model'], 'calls_maximum': 3,
        'temperature': 0.25, 'scope': 'Reviewed development regression, not unseen holdout or full UI acceptance',
        'response_format': {'type': 'json_object'},
        'network_retries': 0, 'fresh_extraction_repair_limit': 1, 'replay_repair_limit': 0,
        'fingerprints': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in (fixture, Path(__file__), ROOT/'backend/campus_lite/features/novel/workspace_execution.py',
                                   ROOT/'backend/campus_lite/features/novel/workspace_results.py')},
    })
    jobs = [('fresh-extraction', messages), ('repair-replay', repair)]
    for name, request in jobs:
        dump(output / (name + '.request.json'), request)
    client = LlmClient()
    client.provider = config
    results = []
    for name, request in jobs:
        started = time.monotonic()
        result = {'case': name}
        response_path = output / (name + '.response.txt')
        try:
            async with asyncio.timeout(120):
                raw = await client.chat_complete(request, response_format={'type': 'json_object'}, temperature=0.25, timeout_ms=120000, require_complete=True)
            response_path.write_text(raw, encoding='utf-8')
            if name == 'fresh-extraction':
                try:
                    parsed = parse_model_result(raw, 'extract_facts', case)
                except (ValueError, TypeError, KeyError) as error:
                    result['first_error_type'] = type(error).__name__
                    original = raw
                    correction = repair_messages(request, original, 'extract_facts', case, error)
                    dump(output / (name + '-repair.request.json'), correction)
                    response_path = output / (name + '-repair.response.txt')
                    # Match the production one-repair budget, never retry the network.
                    async with asyncio.timeout(120):
                        raw = await client.chat_complete(correction, response_format={'type': 'json_object'}, temperature=0.25, timeout_ms=120000, require_complete=True)
                    response_path.write_text(raw, encoding='utf-8')
                    parsed = parse_repaired_result(raw, original, 'extract_facts', case)
            else:
                parsed = parse_repaired_result(raw, case['original'], 'extract_facts', case)
            result.update(status='valid', parsed=parsed, semantic_status='requires_human_review')
        except Exception as error:
            result.update(status='invalid' if response_path.exists() else 'request_failed', error_type=type(error).__name__)
        result['seconds'] = round(time.monotonic() - started, 2)
        dump(output / (name + '.result.json'), result)
        results.append(result)
        dump(output / 'summary.json', results)
        print(json.dumps({key: value for key, value in result.items() if key != 'parsed'}, ensure_ascii=False), flush=True)
        if result['status'] == 'request_failed':
            break


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--provider', required=True, choices=['dashscope', 'deepseek', 'ark'])
    parser.add_argument('--output', required=True, help='New directory strictly under runtime/')
    args = parser.parse_args()
    if not args.run:
        parser.error('Real API calls require --run')
    asyncio.run(run(args))
