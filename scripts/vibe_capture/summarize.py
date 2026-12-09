"""Build a reproducible, sanitized inventory and source manifest from captures."""
import hashlib
import importlib.metadata as metadata
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'docs/vibe-analysis'
private = {'user_id','userId','customer_id','customerId','organization_id','organizationId','workspace_id','workspaceId','key_id','keyId','email'}


def scrub(v):
    if isinstance(v, dict):
        return {k: '<REDACTED>' if k in private else scrub(x) for k,x in v.items()}
    if isinstance(v, list):
        return [scrub(x) for x in v]
    if isinstance(v, str):
        v = re.sub(r'mstrl_[A-Za-z0-9_-]+', '<REDACTED_API_KEY>', v)
        v = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '<REDACTED_EMAIL>', v)
        return v.replace('RateMY','<USER>')
    return v


def identity_shape(v):
    if isinstance(v, dict):
        return {k: identity_shape(x) for k,x in v.items()}
    if isinstance(v, list):
        return [identity_shape(x) for x in v]
    return '<REDACTED_IDENTITY>' if isinstance(v,str) else v


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


inventory=[]
for case in sorted((OUT/'captures').iterdir()):
    for p in case.glob('*.json'):
        raw=p.read_text(encoding='utf-8')
        if not raw.strip():
            continue
        data=scrub(json.loads(raw))
        if isinstance(data,dict):
            for header in data.get('headers',[]):
                if header[0].lower() in {'authorization','proxy-authorization','cookie','set-cookie','x-api-key','x-envoy-external-address'}:
                    header[1]='<REDACTED>'
        write(p,data)
    for p in sorted(case.glob('*.request.json')):
        req=json.loads(p.read_text(encoding='utf-8'))
        rp=case/(req['id']+'.response.json')
        res=json.loads(rp.read_text(encoding='utf-8')) if rp.exists() else {}
        if '/users/me' in req['url'] and res:
            res['body']=identity_shape(res['body'])
            write(rp,res)
        row={'case':case.name,'id':req['id'],'timestamp':req['timestamp'],'method':req['method'],
             'url':req['url'],'status':res.get('status'),'request_bytes':req['body_bytes'],
             'request_file':p.relative_to(OUT).as_posix()}
        if '/chat/completions' in req['url']:
            body=req['body']['json']
            row.update(model=body['model'],keys=list(body),metadata=body.get('metadata'),
                reasoning_effort=body.get('reasoning_effort'),roles=[m['role'] for m in body['messages']],
                tools=[t['function']['name'] for t in body.get('tools',[])])
            text=res.get('body',{}).get('text','')
            events=[]
            for line in text.splitlines():
                if line.startswith('data: ') and line!='data: [DONE]':
                    try: events.append(json.loads(line[6:]))
                    except ValueError: pass
            row.update(sse_events=len(events),done_marker='data: [DONE]' in text,
                usage=next((e['usage'] for e in reversed(events) if e.get('usage')),None),
                finish_reasons=[c['finish_reason'] for e in events for c in e.get('choices',[]) if c.get('finish_reason')])
        inventory.append(row)
inventory.sort(key=lambda x:x['timestamp'])
write(OUT/'inventory.json',inventory)
samples=OUT/'samples'
samples.mkdir(exist_ok=True)
rows=['# 实测请求索引','', '所有请求来自实际启动的 vibe.exe，经本地 HTTPS 代理抓取；身份及认证已脱敏。','',
      '| 场景 | 方法 | URL | 状态 | 请求字节 | 证据 |','|---|---|---|---:|---:|---|']
for row in inventory:
    rows.append(f"| {row['case']} | {row['method']} | `{row['url']}` | {row['status'] or '响应未保存'} | {row['request_bytes']} | [请求]({row['request_file']}) |")
    if row['case'] not in {'baseline-verified','tool-verified','off'} or '/chat/completions' not in row['url']:
        continue
    req=json.loads((OUT/row['request_file']).read_text(encoding='utf-8'))
    respath=(OUT/row['request_file']).with_name(row['id']+'.response.json')
    res=json.loads(respath.read_text(encoding='utf-8'))
    name=row['case']+('-2' if row['metadata']['call_type']=='secondary_call' else '-1')
    write(samples/(name+'.request.json'),req['body']['json'])
    # Readable HTTP transcript, not a byte-identical replay after redaction/pretty print.
    transcript='POST /v1/chat/completions HTTP/1.1\n'+'\n'.join(k+': '+v for k,v in req['headers'])+'\n\n'+json.dumps(req['body']['json'],ensure_ascii=False,indent=2)+'\n'
    (samples/(name+'.http.txt')).write_text(transcript,encoding='utf-8')
    (samples/(name+'.response.sse')).write_text(res['body']['text'],encoding='utf-8')
(OUT/'request-index.md').write_text('\n'.join(rows)+'\n',encoding='utf-8')
source=ROOT/'archives/mistral-vibe-v3.1.5'
installed=Path(sys.prefix)/'Lib/site-packages'
files=['vibe/cli/launcher.py','vibe/app_server/_runtime.py','vibe/app_server/_completion_attribution.py',
       'vibe/core/config/vibe_schema.py','vibe/core/telemetry/types.py','vibe/core/telemetry/build_metadata.py',
       'vibe/core/telemetry/send.py','vibe/utils/http.py','vibe/setup/auth/whoami.py']
prefix='harness/runtimes/python/python/'
files += [prefix+'mistralai_vibe_local_harness/vibe/'+f for f in ['adapters/mistral.py','_runtime_config.py',
    '_http_transport.py','completion_profile/reasoning.py','adapters/_retry.py']]
manifest=[]
for f in files:
    a=(source/f).read_bytes().replace(b'\r\n',b'\n')
    b=(installed/f.removeprefix(prefix)).read_bytes().replace(b'\r\n',b'\n')
    manifest.append({'file':f,'sha256_lf':hashlib.sha256(a).hexdigest(),'matches_installed':a==b})
write(OUT/'source-manifest.json',{'tag':'v3.1.5','commit':'fb7511a791f80516a57b06525707215b6a00ebd1',
    'versions':{n:metadata.version(n) for n in ['mistral-vibe','mistralai-vibe-harness','mistralai','httpx2','httpx','pydantic']},
    'files':manifest})
print(json.dumps({'requests':len(inventory),'chat_requests':sum('/chat/completions' in r['url'] for r in inventory),
    'source_matches':sum(m['matches_installed'] for m in manifest),'source_files':len(manifest)}))
