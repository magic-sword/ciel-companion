#!/usr/bin/env python3
"""Serve another local model for benchmarks on port 8098 while the shared API moves to CPU.

start: only when the shared API is gpu, ready and idle. It switches the shared API to CPU,
runs a labelled llama-server container on 8098 and keeps the previous mode in a state file.
stop: removes that container and restores the previous mode. Run benchmarks with
`benchmark-home.py loop --llm-service trial` in between, and always stop afterwards.
"""
import argparse
import importlib.util
import json
import re
from pathlib import Path

spec = importlib.util.spec_from_file_location('benchmark_home', Path(__file__).with_name('benchmark-home.py'))
home = importlib.util.module_from_spec(spec)
spec.loader.exec_module(home)

COMMON = r"""
from pathlib import Path
import json,socket,subprocess,time,urllib.request
state_file=Path.home()/'work/ciel-trial-llm.json'
name='ciel-trial-llm'
def get(port,path):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}'+path,timeout=5) as response:return json.load(response)
def mode(value):
    request=urllib.request.Request('http://127.0.0.1:8095/mode',data=json.dumps({'mode':value}).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=240) as response:return json.load(response)
def exists():
    return subprocess.run(['docker','inspect',name],capture_output=True).returncode==0
def remove():
    if exists():
        label=subprocess.check_output(['docker','inspect',name,'--format','{{index .Config.Labels "ciel.test"}}'],text=True).strip()
        assert label=='trial-llm','Refusing to remove a container that is not the trial'
        logs=subprocess.run(['docker','logs',name],capture_output=True,text=True)
        out=Path.home()/'work/ciel-trial-llm-logs';out.mkdir(exist_ok=True)
        (out/(time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'.log')).write_text(logs.stdout+'\n'+logs.stderr)
        subprocess.run(['docker','rm','-f',name],check=True,stdout=subprocess.DEVNULL)
def restore():
    if state_file.exists():
        before=json.loads(state_file.read_text())['before']
        if get(8095,'/mode')['mode']!=before['mode']:mode(before['mode'])
        state_file.unlink()
"""

START = COMMON + r"""
model=Path.home()/'models/llm'/MODEL_VALUE
image=IMAGE_VALUE
assert model.is_file(),'Model file missing'
assert not state_file.exists() and not exists(),'A trial is already running; stop it first'
with socket.socket() as sock:
    assert sock.connect_ex(('127.0.0.1',8098))!=0,'Trial port 8098 is already occupied'
before=get(8095,'/mode')
assert before['ready'] and before['mode']=='gpu','Shared API must be ready in gpu mode (do not override a CPU lease such as singing)'
assert not any(slot['is_processing'] for slot in get(8094,'/slots')),'Shared API is busy; retry later'
state_file.write_text(json.dumps({'before':before,'model':str(model),'image':image,'started':time.time()}))
try:
    mode('cpu');assert get(8095,'/mode')['mode']=='cpu'
    print('Shared API is temporarily serving CPU.',flush=True)
    args=['-m','/models/'+MODEL_VALUE,'--host','127.0.0.1','--port','8098','-c',str(CONTEXT_VALUE*2),'--parallel','2',
          '-t','8','-tb','16','--jinja','--alias','local','-ngl','99','--n-cpu-moe','99']
    subprocess.run(['docker','run','-d','--name',name,'--label','ciel.test=trial-llm','--network','host','--gpus','all',
                    '--memory','64g','--cpus','16','--no-healthcheck','-v',str(Path.home()/'models/llm')+':/models:ro',
                    '--entrypoint','/app/llama-server',image]+args,check=True,stdout=subprocess.DEVNULL)
    deadline=time.monotonic()+600
    while time.monotonic()<deadline:
        state=json.loads(subprocess.check_output(['docker','inspect',name,'--format','{{json .State}}'],text=True))
        if not state['Running']:raise RuntimeError('Trial exited while loading')
        try:
            props=get(8098,'/props')
            if props['default_generation_settings']['n_ctx']>=CONTEXT_VALUE:break
        except Exception:pass
        time.sleep(2)
    else:raise TimeoutError('Trial did not become ready')
    print('Trial ready on 8098:',json.dumps({'model':Path(props['model_path']).name,'n_ctx':props['default_generation_settings']['n_ctx'],
          'slots':props['total_slots'],'build':props.get('build_info')}),flush=True)
except BaseException:
    try:remove()
    finally:restore()
    raise
"""

STOP = COMMON + r"""
try:remove()
finally:restore()
print('Trial stopped. Shared API:',json.dumps(get(8095,'/mode')),flush=True)
"""

STATUS = COMMON + r"""
print(json.dumps({'trial_running':exists(),'state':json.loads(state_file.read_text()) if state_file.exists() else None,'shared':get(8095,'/mode')}))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['start', 'stop', 'status'])
    parser.add_argument('--model', help='start: GGUF path under ~/models/llm (first part of a split model)')
    parser.add_argument('--image', help='start: llama.cpp server image pinned by digest')
    parser.add_argument('--context', type=int, default=32768, help='start: context per slot (2 slots)')
    args = parser.parse_args()
    if args.action == 'start':
        if not args.model or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./-]{0,200}\.gguf', args.model) or '..' in args.model:
            parser.error('--model is a .gguf path under ~/models/llm')
        if not args.image or not re.fullmatch(r'[a-z0-9./_-]+@sha256:[0-9a-f]{64}', args.image):
            parser.error('--image must be pinned by digest')
        code = START.replace('MODEL_VALUE', repr(args.model)).replace('IMAGE_VALUE', repr(args.image)).replace('CONTEXT_VALUE', str(args.context))
    else:
        code = STOP if args.action == 'stop' else STATUS
    home.remote(code)


if __name__ == '__main__':
    main()
