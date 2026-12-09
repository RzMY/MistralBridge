"""Small direct API compatibility probes; credentials never enter evidence files."""
import asyncio
import argparse
import copy
import getpass
import json
import os
from pathlib import Path
import time
import uuid

import httpx2

from addon_clean import clean_text

OUT = Path(__file__).resolve().parents[2] / 'docs/vibe-analysis/adapter-probes'


async def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--suite',choices=['basic','fields'],default='basic')
    args=parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    key = os.environ.get('VIBE_CAPTURE_KEY') or getpass.getpass('Vibe test API key: ')
    base = {'model': 'mistral-large-4-0', 'messages': [{'role':'user','content':'Reply exactly ADAPTER_OK.'}],
            'max_tokens':128, 'temperature':1.0, 'reasoning_effort':'low', 'stream':False}
    session = str(uuid.uuid4())
    variants=[]
    variants.append(('01-minimal-no-vibe-markers',copy.deepcopy(base),{}))
    marked=copy.deepcopy(base)
    marked['metadata']={'call_source':'vibe_code','call_type':'main_call','host_kind':'local',
                        'session_id':session,'client_name':'protocol-study-harness','client_version':'0.1'}
    variants.append(('02-vibe-markers-own-client',marked,{'x-affinity':session}))
    function={'type':'function','function':{'name':'get_sample','description':'Return a synthetic test value.',
        'parameters':{'type':'object','properties':{},'additionalProperties':False},'strict':True}}
    for label,identifier in [('03-tool-long-id','call_openai_style_0123456789'),('04-tool-nine-id','Ab3De6Gh9')]:
        payload=copy.deepcopy(base)
        payload['tools']=[function]
        payload['messages']=[{'role':'user','content':'Read the get_sample tool result and reply exactly ADAPTER_OK.'},
            {'role':'assistant','content':None,'tool_calls':[{'id':identifier,'type':'function',
                'function':{'name':'get_sample','arguments':'{}'}}]},
            {'role':'tool','tool_call_id':identifier,'name':'get_sample','content':'ADAPTER_OK'}]
        variants.append((label,payload,{}))
    if args.suite=='fields':
        tool=copy.deepcopy(variants[-2][1])
        tool['messages'][1]['content']='I will call get_sample now.'
        role=copy.deepcopy(base)
        role['messages'].insert(0,{'role':'developer','content':'Be concise.'})
        extras=copy.deepcopy(base)
        extras.pop('max_tokens')
        extras.update(max_completion_tokens=128,seed=42,stream_options={'include_usage':True},store=False)
        native=copy.deepcopy(base)
        native['random_seed']=42
        native['messages']=[{'role':'system','content':'Output valid JSON.'},
                            {'role':'user','content':'Return a JSON object with ok equal to true.'}]
        native['response_format']={'type':'json_schema','json_schema':{'name':'result','strict':True,
            'schema':{'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok'],'additionalProperties':False}}}
        variants=[('05-tool-text-and-long-id',tool,{}),('06-developer-role',role,{}),
                  ('07-openai-only-fields',extras,{}),('08-native-json-schema',native,{})]
    if any((OUT/(label+'.json')).exists() for label,_,_ in variants):
        raise SystemExit('Probe output already exists; refusing to overwrite evidence.')
    # Sequential, bounded, no transport retry: avoid generating duplicate paid completions.
    async with httpx2.AsyncClient(timeout=45) as client:
        for label,payload,extra in variants:
            headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'application/json',
                     'User-Agent':'ProtocolStudyHarness/0.1',**extra}
            started=time.time()
            record={'case':label,'timestamp':started,'method':'POST','url':'https://api.mistral.ai/v1/chat/completions',
                'request':{'headers':{**headers,'Authorization':'Bearer <REDACTED>'},'json':payload},
                'provenance':'direct httpx2 request; no Vibe launcher, no MITM; client-observed response'}
            try:
                response=await client.post(record['url'],headers=headers,json=payload)
                record['status']=response.status_code
                record['response_headers']={k:('<REDACTED>' if k.lower() in {'set-cookie','cookie','x-envoy-external-address'} else v) for k,v in response.headers.items()}
                try: record['response']=response.json()
                except ValueError: record['response_text']=response.text
            except Exception as exc:
                record['transport_error']=type(exc).__name__
            record['elapsed_s']=round(time.time()-started,3)
            text=clean_text(json.dumps(record,ensure_ascii=False,indent=2)).replace(key,'<REDACTED>')
            (OUT/(label+'.json')).write_text(text+'\n',encoding='utf-8')
            print(json.dumps({'case':label,'status':record.get('status'),'error':record.get('transport_error'),
                              'elapsed_s':record['elapsed_s']},ensure_ascii=False),flush=True)


if __name__=='__main__':
    asyncio.run(main())
