"""mitmproxy addon: redact before persistence; never save raw flow files."""
import hashlib
import json
import os
import re
from pathlib import Path

from mitmproxy import http

OUT = Path(os.environ['VIBE_CAPTURE_OUT'])
OUT.mkdir(parents=True, exist_ok=True)
SECRET_HEADERS = {'authorization', 'proxy-authorization', 'cookie', 'set-cookie', 'x-api-key', 'x-envoy-external-address', 'x-client-ip'}
PRIVATE_FIELDS = {'email', 'user_id', 'userId', 'customer_id', 'customerId', 'organization_id', 'organizationId', 'workspaceId', 'workspace_id', 'api_key', 'token', 'access_token', 'id_token', 'refresh_token', 'key_id', 'keyId'}


def clean(value):
    if isinstance(value, dict):
        return {k: '<REDACTED>' if k in PRIVATE_FIELDS else clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'mstrl_[A-Za-z0-9_-]+', '<REDACTED_API_KEY>', value)
        value = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '<REDACTED_EMAIL>', value)
        return value.replace('C:\\Users\\RateMY', '<USER_HOME>').replace('C:/Users/RateMY', '<USER_HOME>').replace('RateMY', '<USER>')
    return value


def headers(values):
    return [[k, '<REDACTED>' if k.lower() in SECRET_HEADERS else clean(v)] for k, v in values.items(multi=True)]


def body(raw):
    text = raw.decode('utf-8', errors='replace')
    try:
        return {'json': clean(json.loads(text))}
    except ValueError:
        return {'text': clean(text)}


def save(flow, stage, data):
    (OUT / f'{flow.id}.{stage}.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def request(flow: http.HTTPFlow):
    r = flow.request
    save(flow, 'request', {
        'id': flow.id, 'timestamp': r.timestamp_start, 'method': r.method,
        'url': clean(r.pretty_url), 'http_version': r.http_version,
        'headers': headers(r.headers), 'body_bytes': len(r.raw_content or b''),
        'body_sha256_before_redaction': hashlib.sha256(r.raw_content or b'').hexdigest(),
        'body': body(r.content or b''),
    })


def responseheaders(flow: http.HTTPFlow):
    # Tee SSE chunks without delaying delivery or changing any request fields.
    if 'text/event-stream' in flow.response.headers.get('content-type', ''):
        chunks = bytearray()
        def tee(chunk):
            chunks.extend(chunk)
            flow.metadata['captured_sse'] = bytes(chunks)
            # Some SDKs close once the finish chunk arrives, before HTTP EOF.
            save_response(flow, bytes(chunks), complete=not chunk)
            return chunk
        flow.response.stream = tee


def response(flow: http.HTTPFlow):
    raw = flow.metadata.get('captured_sse', flow.response.content or b'')
    save_response(flow, raw, complete=True)


def save_response(flow, raw, complete):
    r = flow.response
    payload = body(raw)
    if '/users/me' in flow.request.path:
        def identity_shape(v):
            if isinstance(v, dict):
                return {k: identity_shape(x) for k, x in v.items()}
            if isinstance(v, list):
                return [identity_shape(x) for x in v]
            return '<REDACTED_IDENTITY>' if isinstance(v, str) else v
        payload = identity_shape(payload)
    save(flow, 'response', {
        'id': flow.id, 'status': r.status_code, 'http_version': r.http_version,
        'timestamp_start': r.timestamp_start, 'timestamp_end': r.timestamp_end,
        'headers': headers(r.headers), 'body_bytes_decoded': len(raw), 'stream_eof_observed': complete, 'body': payload,
    })


def error(flow: http.HTTPFlow):
    save(flow, 'error', {'id': flow.id, 'error': clean(str(flow.error))})
