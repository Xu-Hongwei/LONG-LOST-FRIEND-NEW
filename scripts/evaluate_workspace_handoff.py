"""Opt-in reviewed handoff regression. Frozen cases, no application DB access."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import time
from evaluate_workspace_review import ROOT, provider
from campus_lite.llm import LlmClient
from campus_lite.features.novel.workspace_execution import messages_for, parse_model_result, repair_messages, parse_repaired_result


def dump(path, value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')


async def run(args):
    config=provider(args.provider)
    fixture_path=(ROOT/args.fixture).resolve()
    fixture_path.relative_to((ROOT/'backend/tests/fixtures').resolve())
    fixture=json.loads(fixture_path.read_text(encoding='utf-8'))
    out=(ROOT/args.output).resolve(); out.relative_to((ROOT/'runtime').resolve())
    out.mkdir(parents=True,exist_ok=False)
    dump(out/'fixture.json',fixture)
    dump(out/'manifest.json',{'scope':fixture['scope'],'model':config['model'],'provider':args.provider,
         'maximum_calls':10,'repair_limit_per_task':1,'network_retries':0,'structured_response_format':{'type':'json_object'},
         'fingerprints':{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in
             (fixture_path,Path(__file__),ROOT/'backend/campus_lite/features/novel/workspace_execution.py',
              ROOT/'backend/campus_lite/features/novel/workspace_results.py')}})
    jobs=list(fixture['cases'])
    for job in jobs:
        dump(out/(job['id']+'.request.json'),messages_for(job['kind'],job['data']))
    client=LlmClient(); client.provider=config
    calls=0; results=[]
    async def call(name, messages, kind):
        nonlocal calls
        if calls >= 10:
            raise RuntimeError('Diagnostic call budget exhausted')
        calls+=1
        dump(out/(name+'.request.json'),messages)
        async with asyncio.timeout(120):
            raw=await client.chat_complete(messages,response_format={'type':'json_object'} if kind in ('review','extract_facts') else None,
                 temperature=0.25 if kind in ('review','extract_facts') else 0.75,timeout_ms=120000,require_complete=True)
        (out/(name+'.response.txt')).write_text(raw,encoding='utf-8')
        return raw
    for job in jobs:
        name,kind,data=job['id'],job['kind'],job['data']
        start=time.monotonic(); result={'case':name,'kind':kind}
        try:
            messages=messages_for(kind,data)
            raw=await call(name,messages,kind)
            if kind=='revise':
                if not raw.strip() or len(raw)>20000:
                    raise ValueError('Invalid body size')
                parsed={'body':raw}
                check={**data,'body':raw,'revision_request':fixture['revision_request']}
                jobs.append({'id':'check-new-revision','kind':'review','data':check,'expected':{'revision:author':['passed']}})
                dump(out/'check-new-revision.input.json',check)
            else:
                try:
                    parsed=parse_model_result(raw,kind,data)
                except (ValueError,TypeError,KeyError) as error:
                    result['first_error_type']=type(error).__name__
                    original=raw
                    raw=await call(name+'-repair',repair_messages(messages,original,kind,data,error),kind)
                    parsed=parse_repaired_result(raw,original,kind,data)
            result.update(status='valid',parsed=parsed)
            if kind=='review':
                verdicts={c['id']:c['verdict'] for c in parsed['checks']}
                result['expectations']={k:{'expected':v,'actual':verdicts.get(k),'matched':verdicts.get(k) in v} for k,v in job['expected'].items()}
        except Exception as error:
            result.update(status='failed',error_type=type(error).__name__)
        result['seconds']=round(time.monotonic()-start,2)
        results.append(result); dump(out/'summary.json',results)
        print(json.dumps({k:v for k,v in result.items() if k!='parsed'},ensure_ascii=False),flush=True)
        if result.get('error_type') not in (None,'ValueError','ValidationError','JSONDecodeError','FactRepairRegressionError'):
            break


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true')
    parser.add_argument('--provider',choices=['dashscope','deepseek','ark'],required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--fixture',default='backend/tests/fixtures/workspace_handoff_regression.json')
    args=parser.parse_args()
    if not args.run: parser.error('Real API calls require --run')
    asyncio.run(run(args))
