"""Run the installed Vibe CLI through a local, ephemeral HTTPS capture proxy.

Key input: VIBE_CAPTURE_KEY environment variable, or hidden interactive prompt.
Only the child CLI receives MISTRAL_API_KEY. No secret is written to a config.
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser()
parser.add_argument('case', choices=['baseline', 'tool', 'off'])
parser.add_argument('--label', help='Separate capture folder for a corrected run')
args = parser.parse_args()
key = os.environ.get('VIBE_CAPTURE_KEY') or getpass.getpass('Vibe test API key: ')
vibe_env = Path(os.environ.get('VIBE_PYTHON_ENV', str(Path.home() / 'miniconda3/envs/vibe')))
mitm = ROOT / 'archives/vibe-capture-tools/Scripts/mitmdump.exe'
out = ROOT / 'docs/vibe-analysis/captures' / (args.label or args.case)
out.mkdir(parents=True, exist_ok=True)
if list(out.glob('*.request.json')):
    raise SystemExit('Capture case already exists; choose a clean output location before rerunning.')
temp = Path(tempfile.mkdtemp(prefix='vibe-wire-'))
work = temp / 'workspace'
home = temp / 'vibe-home'
work.mkdir()
home.mkdir()
(work / 'sample.txt').write_text('VIBE_TOOL_CAPTURE_7391\n', encoding='utf-8')
telemetry = args.case == 'baseline'
(home / 'config.toml').write_text(
    f'enable_telemetry = {str(telemetry).lower()}\nenable_update_checks = false\n'
    'agent_max_output_tokens = 768\napi_timeout = 40\napi_retry_max_elapsed_time = 5\n', encoding='utf-8')
with socket.socket() as probe:
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
proxy_env = dict(os.environ)
proxy_env.pop('VIBE_CAPTURE_KEY', None)
proxy_env['VIBE_CAPTURE_OUT'] = str(out)
proxy_log = (out / 'proxy.log').open('w', encoding='utf-8')
proxy = subprocess.Popen([str(mitm), '--quiet', '--listen-host', '127.0.0.1', '--listen-port', str(port),
    '--set', f'confdir={temp / "ca"}', '-s', str(Path(__file__).with_name('addon.py'))],
    env=proxy_env, stdout=proxy_log, stderr=subprocess.STDOUT)
try:
    ca = temp / 'ca/mitmproxy-ca-cert.pem'
    for _ in range(100):
        if proxy.poll() is not None:
            raise RuntimeError('Capture proxy exited; inspect proxy.log')
        if ca.exists():
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    break
            except OSError:
                pass
        time.sleep(.1)
    else:
        raise TimeoutError('Capture proxy startup timed out')
    env = dict(os.environ)
    env.pop('VIBE_CAPTURE_KEY', None)
    env.update(MISTRAL_API_KEY=key, VIBE_CLI_OIDC_ENABLED='false', VIBE_HOME=str(home),
        SSL_CERT_FILE=str(ca), HTTPS_PROXY=f'http://127.0.0.1:{port}',
        HTTP_PROXY=f'http://127.0.0.1:{port}', ALL_PROXY=f'http://127.0.0.1:{port}',
        NO_PROXY='localhost,127.0.0.1', PYTHONIOENCODING='utf-8')
    for name in ['http_proxy','https_proxy','all_proxy','no_proxy']:
        env.pop(name, None)
    env['PATH'] = str(vibe_env / 'Scripts') + os.pathsep + str(vibe_env) + os.pathsep + env['PATH']
    prompt = 'Reply with exactly VIBE_CAPTURE_OK. Do not call tools.'
    options = ['--max-turns', '1']
    if args.case == 'tool':
        prompt = 'Use read_file to read sample.txt, then reply with its exact contents. You must call read_file before replying.'
        options = ['--max-turns', '2', '--enabled-tools', 'read_file', '--thinking', 'high']
    elif args.case == 'off':
        options += ['--enabled-tools', 'read_file', '--thinking', 'off']
    cmd = [str(vibe_env / 'Scripts/vibe.exe'), '-p', prompt, '--output', 'json',
        '--time-limit', '90', '--trust', *options]
    started = time.time()
    cli = subprocess.Popen(cmd, cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = cli.communicate(timeout=115)
    except subprocess.TimeoutExpired:
        # Stop only this run's recorded process tree, including its Rust/app-server children.
        subprocess.run(['taskkill', '/PID', str(cli.pid), '/T', '/F'], capture_output=True)
        stdout, stderr = cli.communicate(timeout=10)
    result = subprocess.CompletedProcess(cmd, cli.returncode, stdout, stderr)
    from addon_clean import clean_text
    (out / 'cli.stdout.json').write_text(clean_text(result.stdout.decode('utf-8', errors='replace')), encoding='utf-8')
    (out / 'cli.stderr.txt').write_text(clean_text(result.stderr.decode('utf-8', errors='replace')), encoding='utf-8')
    (out / 'run.json').write_text(json.dumps({'case':args.case, 'command':cmd, 'started':started,
        'elapsed_s':time.time()-started, 'exit_code':result.returncode, 'telemetry_enabled':telemetry,
        'config':(home/'config.toml').read_text(), 'fixture':'sample.txt: VIBE_TOOL_CAPTURE_7391',
        'method':'HTTPS MITM proxy, upstream certificate verification enabled, SSE tee; no raw flow saved'},
        ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'case':args.case, 'exit_code':result.returncode,
        'requests':len(list(out.glob('*.request.json'))), 'output':str(out)}))
finally:
    proxy.terminate()
    try:
        proxy.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proxy.kill()
        proxy.wait()
    proxy_log.close()
    # This task-created temp tree holds ephemeral CA private keys and CLI state.
    if temp.resolve().parent == Path(tempfile.gettempdir()).resolve() and temp.name.startswith('vibe-wire-'):
        def remove_readonly(func, path, exc):
            os.chmod(path, stat.S_IWRITE)
            func(path)
        shutil.rmtree(temp, onexc=remove_readonly)
