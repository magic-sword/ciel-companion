#!/usr/bin/env python3
"""Stage and smoke-test the benchmark on the configured home server.

Uses scripts/server/.env.local; never deploys or restarts production services.
"""
import argparse
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'server'))
from benchmark import play_variants
from benchmark.lab import scripted_lab_task
from benchmark.run import provenance, source_hashes, load_tasks
from benchmark.play import ACTION_SETS


def ssh_args():
    config = {}
    for line in (ROOT/'scripts/server/.env.local').read_text(encoding='utf-8-sig').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key,value = line.split('=',1)
            config[key.strip()] = value.strip().strip('"').strip("'")
    target = os.environ.get('CIEL_SERVER_HOST') or config.get('CIEL_SERVER_HOST','')
    if not target or target.startswith('-') or not re.fullmatch(r'[A-Za-z0-9_.@:\[\]-]+',target):
        raise ValueError('Invalid or missing configured SSH target')
    args = ['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=accept-new','-o','ConnectTimeout=15']
    key = os.environ.get('CIEL_SSH_KEY',config.get('CIEL_SSH_KEY',''))
    if key:
        args += ['-i',os.path.expanduser(key),'-o','IdentitiesOnly=yes']
    return args+[target]


def exclusive(command):
    # Hold the same server-side lock across builds, restarts and scoring, or
    # through source extraction. Older runners may predate the lock.
    guard = """set -eu
running=$(docker ps --filter label=com.docker.compose.project=ciel-minecraft-benchmark --filter label=com.docker.compose.service=benchmark-runner --format '{{.ID}}')
if [ -n "$running" ]; then echo 'Benchmark runner active' >&2; exit 1; fi
"""
    return ('mkdir -p ~/work/ciel-companion-benchmark && '
            'flock -n -E 75 ~/work/ciel-companion-benchmark/.run.lock sh -c '
            + shlex.quote(guard + command))


def remote(code, *, locked=False):
    command = exclusive('python3 -') if locked else 'python3 -'
    result = subprocess.run(ssh_args()+[command],input=code,text=True)
    if locked and result.returncode == 75:
        raise SystemExit('Dedicated benchmark is busy')
    if result.returncode:
        raise SystemExit(result.returncode)


INSPECT = '''
from pathlib import Path
import json, socket, subprocess, sys
base=Path.home()/'work/ciel-companion/server'
accepted=False
p=base/'.env.minecraft'
if p.exists():
    accepted=any(s.strip().upper()=='MINECRAFT_EULA=TRUE' for s in p.read_text().splitlines())
ports={}
for port in (25566,25576,8772,8773,8776,3008,8092,8096,8097):
    with socket.socket() as s:
        s.settimeout(1)
        ports[port]=s.connect_ex(('127.0.0.1',port))!=0
names=subprocess.check_output(['docker','ps','--format','{{.Names}}'],text=True).splitlines()
print(json.dumps({'python':sys.version.split()[0],'existing_eula_consent':accepted,
    'agent_credentials_present':(base/'.env.shared').is_file(),'benchmark_ports_free':ports,'containers':names},indent=2))
'''

SETUP = '''
from pathlib import Path
import os, secrets, subprocess, json
base=Path.home()/'work/ciel-companion/server'
dest=Path.home()/'work/ciel-companion-benchmark/server'
consent=base/'.env.minecraft'
if not consent.is_file() or not any(s.strip().upper()=='MINECRAFT_EULA=TRUE' for s in consent.read_text().splitlines()):
    raise SystemExit('Existing home-server EULA consent was not found; benchmark server was not started')
credentials=dest/'.env.shared'
if not (base/'.env.shared').is_file():
    raise SystemExit('Shared credentials missing; run environment.py migration on the home server first')
if not credentials.exists():
    credentials.symlink_to(base/'.env.shared')
settings=dest/'.env.benchmark'
if not settings.exists():
    model='unspecified'
    try:
        env=json.loads(subprocess.check_output(['docker','inspect','ciel-local-llm-1','--format','{{json .Config.Env}}'],text=True))
        values=dict(s.split('=',1) for s in env if '=' in s)
        model=Path(values.get('LOCAL_LLM_MODEL','unspecified')).name
    except (subprocess.CalledProcessError,ValueError):
        pass
    fd=os.open(settings,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:
        f.write('MINECRAFT_EULA=TRUE\\nCIEL_BENCH_RCON_PASSWORD='+secrets.token_hex(24)+
                '\\nCIEL_BENCH_BACKEND=local\\nCIEL_BENCH_LOCAL_MODEL=local\\nCIEL_BENCH_LOCAL_TIMEOUT=600\\nCIEL_BENCH_MODEL_ID='+model+
                '\\nCIEL_BENCH_LLM_FILE='+model+'\\nCIEL_BENCH_LLM_CTX=32768\\nCIEL_BENCH_LLM_SERVICE=shared\\nCIEL_BENCH_LLM_URL=http://127.0.0.1:8094/v1\\nCIEL_BENCH_LLM_CONTROL=http://127.0.0.1:8095\\n')
print('Benchmark staged separately; home-server consent reused, credentials linked, dedicated configuration ready')
'''


def committed_stage():
    # Materialize just the selected Git tree. The SSH settings stay local.
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)
        with subprocess.Popen(['git', 'archive', '--format=tar', commit, 'server'],
                              cwd=ROOT, stdout=subprocess.PIPE) as proc:
            with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
                archive.extractall(source, filter='data')
            proc.stdout.read()
            if proc.wait():
                raise RuntimeError('Failed to export benchmark sources')
        metadata = dict(source_hashes(source), git_commit=commit, git_dirty=False)
        stage(source, metadata)


def stage(source=ROOT, metadata=None):
    command = 'mkdir -p ~/work/ciel-companion-benchmark/server && tar -xf - -C ~/work/ciel-companion-benchmark/server'
    process = subprocess.Popen(ssh_args()+[exclusive(command)],stdin=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=process.stdin,mode='w|') as archive:
            for path in sorted((source/'server').rglob('*')):
                relative = path.relative_to(source/'server')
                if any(part in ('data','node_modules','__pycache__','.venv') for part in relative.parts):
                    continue
                if path.is_file() and not path.is_symlink() and not (path.name.startswith('.env') and not path.name.endswith('.example')):
                    archive.add(path,arcname=relative.as_posix(),recursive=False)
            payload=json.dumps(metadata or provenance()).encode()
            info=tarfile.TarInfo('benchmark/staged-provenance.json')
            info.size=len(payload)
            info.mtime=time.time()  # Avoid stale BuildKit metadata cache for equal-size updates.
            archive.addfile(info,io.BytesIO(payload))
    finally:
        process.stdin.close()
        if process.wait():
            raise RuntimeError('Benchmark staging failed')
    remote(SETUP)


def smoke(mode, task_id='gather_logs', seconds=None, llm_service='shared', all_tasks=False, failure_streak=3,
          distractors=0, distractor_surface='both', run_seconds=600, seeds=(11,), blocked=(), extra=(), immediate_dig=False):
    # Use a new result directory, and only the dedicated compose project/services.
    code = '''
from pathlib import Path
import subprocess, time, urllib.request, os, json
root=Path.home()/'work/ciel-companion-benchmark/server'
compose=['docker','compose','--env-file','.env.benchmark','-f','compose.benchmark.yaml','--profile','runner','--profile','conversation','--profile','local']
os.environ.update(CIEL_BENCH_LLM_SERVICE='SERVICE_VALUE',
    CIEL_BENCH_DISTRACTORS='DISTRACTOR_COUNT_VALUE', CIEL_BENCH_DISTRACTOR_SURFACE='DISTRACTOR_SURFACE_VALUE',
    CIEL_BENCH_BLOCKED_ACTIONS='BLOCKED_VALUE',
    CIEL_BENCH_LLM_URL='http://127.0.0.1:PORT_VALUE/v1',
    CIEL_BENCH_LLM_CONTROL='http://127.0.0.1:CONTROL_VALUE')
def run(*args):
    result=subprocess.run(compose+list(args),cwd=root)
    if result.returncode:
        raise SystemExit(result.returncode)
run('build','minecraft-bench','body-bench','owner-bench','benchmark-runner' MODE_BUILD)
run('run','--rm','--no-deps','-T','--user','0','--entrypoint','node','body-bench','-e',
    "require('fs').chmodSync('/app/benchmark-data',0o777)")
LLM_START
run('up','-d','minecraft-bench')
run('up','-d','--force-recreate','body-bench','owner-bench')
MODE_UP
# Wait for the bot to join before asking the scorer to reset the arena.
for attempt in range(90):
    output=subprocess.check_output(compose+['exec','-T','minecraft-bench','rcon-cli','list'],cwd=root,text=True)
    if 'Ciel_Debug' in output and 'Bench_Owner' in output:
        break
    time.sleep(1)
else:
    raise SystemExit('Benchmark bot did not join')
run('run','--rm','--no-deps','-T','benchmark-runner','--mode','MODE_VALUE',TASK_ARGS'--failure-streak','FAILURE_STREAK','--run-seconds','RUN_SECONDS',
    SEED_ARGS'--repeats','1',TIME_ARGS EXTRA_ARGS'--output','/workspace/server/benchmark/data/results/smoke-MODE_VALUE-'+str(time.time_ns()))
'''
    code=code.replace('MODE_BUILD',(", 'agent-bench'" if mode=='conversation' else '')
        + (", 'llm-bench'" if llm_service=='dedicated' else ''))
    code=code.replace('MODE_UP',"run('up','-d','--force-recreate','agent-bench')" if mode=='conversation' else '')
    code=code.replace('LLM_START', '''run('up','-d','llm-bench')
for attempt in range(180):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8096/health',timeout=2) as response:
            if response.status==200:
                break
    except Exception:
        time.sleep(1)
else:
    raise SystemExit('Dedicated CPU LLM did not become ready')
''' if llm_service=='dedicated' else ('''with urllib.request.urlopen('http://127.0.0.1:8095/mode',timeout=5) as response:
    status=json.load(response)
with urllib.request.urlopen('http://127.0.0.1:8094/props',timeout=5) as response:
    props=json.load(response)
if not status.get('ready') or status.get('mode')!='gpu' or props['default_generation_settings']['n_ctx']<32768:
    raise SystemExit('Shared GPU API must be ready with at least 32768 context; no dedicated CPU fallback')
print('Shared inference API:',json.dumps(status))
''' if mode in ('conversation','body','loop','play') and llm_service=='shared' else ''))
    if llm_service=='trial':
        if mode not in ('loop','play'):
            raise SystemExit('--llm-service trial is for loop or play')
        code=code.replace("import subprocess, time, urllib.request, os, json\n", '''import subprocess, time, urllib.request, os, json
with urllib.request.urlopen('http://127.0.0.1:8098/props',timeout=5) as response:
    props=json.load(response)
if props['default_generation_settings']['n_ctx']<32768:
    raise SystemExit('Trial API must serve at least 32768 context; start it with trial-llm.py')
trial_model=Path(props['model_path']).name
print('Trial inference API:',json.dumps({'model':trial_model,'n_ctx':props['default_generation_settings']['n_ctx'],'slots':props['total_slots']}))
''',1)
        code=code.replace("EXTRA_ARGS'--output'","EXTRA_ARGS'--model-id',trial_model,'--output'")
    code=code.replace('SERVICE_VALUE',llm_service).replace('PORT_VALUE',{'shared':'8094','dedicated':'8096','trial':'8098'}[llm_service]).replace('CONTROL_VALUE','8097' if llm_service=='dedicated' else '8095')
    code=code.replace('DISTRACTOR_COUNT_VALUE',str(distractors)).replace('DISTRACTOR_SURFACE_VALUE',distractor_surface)
    time_args = "'--seconds',"+repr(str(seconds))+"," if seconds is not None else ''
    selected_tasks = [task_id] if isinstance(task_id, str) else task_id
    task_args = '' if all_tasks else ''.join("'--task',"+repr(name)+',' for name in selected_tasks)
    lab = [name.startswith('lab_') for name in selected_tasks]
    drops = [name.startswith('lab_drop_') for name in selected_tasks]
    if any(drops):
        if not all(drops) or mode not in ('loop', 'world'):
            raise ValueError('Run manual drop tasks separately')
        code = code.replace("os.environ.update(", "os.environ.update(CIEL_BENCH_MANUAL_DROPS='1', ")
    scripted = False
    if mode == 'world' and any(lab):
        tasks = load_tasks()
        probes = {t['id'] for t in tasks if t.get('collect_block')}
        scripted = set(selected_tasks) <= {t['id'] for t in tasks if scripted_lab_task(t)} and list(seeds) == [7101]
    if immediate_dig:
        if not scripted or not set(selected_tasks) <= probes:
            raise ValueError('Immediate dig is only for scripted pickup trials')
        code = code.replace("os.environ.update(", "os.environ.update(CIEL_BENCH_IMMEDIATE_DIG='1', ")
    if any(lab):
        if not all(lab) or all_tasks or (mode not in ('play', 'loop') and not scripted):
            raise ValueError('Use only named lab tasks in one run')
        deep_tasks = {t['id'] for t in load_tasks() if t.get('deep')}
        deep = bool(deep_tasks.intersection(selected_tasks))
        if deep and not set(selected_tasks) <= deep_tasks:
            raise ValueError('Run deep and shallow tasks separately')
        if 'lab_deep_valley' in selected_tasks and (mode != 'play' or list(selected_tasks) != ['lab_deep_valley']):
            raise ValueError('Run deep valley play separately')
        level = 'ciel-deep-v1' if deep else 'ciel-research-v1'
        code = code.replace("os.environ.update(", f"os.environ.update(CIEL_BENCH_LEVEL='{level}', CIEL_BENCH_STRUCTURES='false', ")
    code=code.replace('EXTRA_ARGS',''.join(repr(str(a))+',' for a in extra))
    code=code.replace('SEED_ARGS',''.join(f"'--seed','{int(seed)}'," for seed in seeds))
    code=code.replace('BLOCKED_VALUE',','.join(blocked))
    if blocked: code=code.replace('/smoke-MODE_VALUE-', '/smoke-MODE_VALUE-blocked-')
    code=code.replace('TASK_ARGS',task_args).replace('FAILURE_STREAK',str(failure_streak)).replace('RUN_SECONDS',str(run_seconds))
    if all_tasks: code=code.replace('smoke-MODE_VALUE-', 'suite-MODE_VALUE-')
    remote(code.replace('MODE_VALUE',mode).replace('TIME_ARGS',time_args), locked=True)


if __name__ == '__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action',choices=['inspect','stage','body','conversation','world','loop','play','logs','status','pull','recover','stop'])
    ap.add_argument('--immediate-dig',action='store_true',help='scripted world pickup trials only: omit direct drop synchronization')
    ap.add_argument('--workspace',help='loop/play: saved workspace name under benchmark/data/workspaces, or empty')
    ap.add_argument('--wall-log-probe', action='store_true', help='Replay matching wall log variants after release without acting')
    ap.add_argument('--wall-control', action='store_true', help='Use a synthetic pond memo in an empty wall trial')
    ap.add_argument('--support-recall', choices=['shown', 'withheld', 'existing-shown', 'existing-withheld'],
                    help='loop: select placement memories from observed blocks and stock')
    ap.add_argument('--workspace-scope',choices=['all','game','game-no-skills'],default='all')
    ap.add_argument('--committed',action='store_true',help='stage: send only the server files from HEAD')
    ap.add_argument('--view',help='pull: include the recorded view folder from the play manifest')
    ap.add_argument('--record-view', action='store_true', help='play: sample the dedicated bot camera once per second')
    ap.add_argument('--play-seconds',type=int,default=1800)
    play_variants.add_options(ap)
    ap.add_argument('--actions',choices=sorted(ACTION_SETS),default='all',help='loop/play: assisted adds crafting plans to basic, -items requests output counts')
    ap.add_argument('--save-workspace',help='play or single lab loop: save a new workspace snapshot')
    ap.add_argument('--task',choices=[t['id'] for t in load_tasks()],action='append',help='May repeat; default gather_logs')
    ap.add_argument('--run',action='append',default=[],help='Pull only this result directory name; may repeat')
    ap.add_argument('--all',action='store_true',help='Measure every supported task once, seed 11, whole-run budget 600s')
    ap.add_argument('--run-seconds',type=int,default=600,help='Whole-run budget (max 3600, or 11100 for retained lab_valley play without recording)')
    ap.add_argument('--failure-streak',type=int,default=3,help='Consecutive task failure guard; 0 explicitly measures all failures')
    ap.add_argument('--seconds',type=int,help='Optional stricter cap on the practical task budget')
    ap.add_argument('--seed',type=int,action='append',help='Arena layout seed; may repeat (default 11)')
    ap.add_argument('--blocked-action',action='append',default=[],
                    help='Mindcraft command to block in the benchmark body, e.g. !obtainItem; may repeat')
    ap.add_argument('--distractors',type=int,default=0,choices=range(101),metavar='0..100')
    ap.add_argument('--distractor-surface',choices=['work','catalog','both'],default='both')
    ap.add_argument('--llm-service',choices=['shared','dedicated','trial'],default='shared',
                    help='Reuse the Ciel GPU API, explicitly start the isolated CPU model, or use the model trial-llm.py serves on 8098')
    ap.add_argument('--service',choices=['minecraft-bench','body-bench','owner-bench','agent-bench','llm-bench'],default='minecraft-bench')
    args=ap.parse_args()
    if args.immediate_dig and args.action != 'world':
        ap.error('--immediate-dig requires world')
    if args.committed and args.action != 'stage':
        ap.error('--committed is for stage')
    if args.record_view and args.action != 'play':
        ap.error('--record-view is for play')
    variant_flags = play_variants.selected(args, args.action, ap)
    if args.view is not None and (args.action != 'pull' or not args.run or not re.fullmatch(r'view-[0-9]{13}', args.view)):
        ap.error('--view requires pull --run and a view-<milliseconds> folder')
    if args.distractors and args.action != 'conversation':
        ap.error('--distractors requires conversation')
    if any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,150}',name) for name in args.run):
        ap.error('--run must be a single result directory name')
    if any(not re.fullmatch(r'![A-Za-z]+',name) for name in args.blocked_action):
        ap.error('--blocked-action must be a Mindcraft command such as !obtainItem')
    if args.seed and (len(set(args.seed)) != len(args.seed) or min(args.seed) < 0):
        ap.error('--seed values must be unique and nonnegative')
    if args.failure_streak < 0:
        ap.error('--failure-streak must be nonnegative')
    limit = play_variants.run_limit(args, args.action)
    if not 1 <= args.run_seconds <= limit:
        ap.error(f'--run-seconds must be between 1 and {limit}')
    if args.seconds is not None and not 1 <= args.seconds <= 3600:
        ap.error('--seconds must be between 1 and 3600')
    if args.action=='inspect':
        remote(INSPECT)
    elif args.action=='stage':
        if args.committed:
            committed_stage()
        else:
            stage()
    elif args.action=='logs':
        subprocess.run(ssh_args()+[f'docker logs --tail 60 ciel-minecraft-benchmark-{args.service}-1'],check=True)
    elif args.action=='status':
        remote('''
from pathlib import Path
import json
root=Path.home()/'work/ciel-companion-benchmark/server/benchmark/data/results'
reports=list(root.rglob('report.json'))
if reports:
    path=max(reports,key=lambda p:p.stat().st_mtime)
    report=json.loads(path.read_text())
    if 'manifest'not in report:
        print(json.dumps({'path':str(path),'scope':report.get('scope'),'suite':report.get('suite'),
            'variant':report.get('variant'),'gate_complete':report.get('gate_complete',False),
            'human_review':report.get('human_review'),'cases':[
                {k:c.get(k)for k in ('id','case','passed','seconds','error')if k in c}for c in report.get('cases',[])]},ensure_ascii=False,indent=2))
        raise SystemExit(0)
    print(json.dumps({'path':str(path),'completion':report['manifest'].get('completion'),
        'run_error':report['manifest'].get('run_error'),'summary':report['summary'],'trials':report['trials']},ensure_ascii=False,indent=2))
    for trace in path.parent.glob('*/trace.jsonl'):
        rows=[json.loads(s) for s in trace.read_text().splitlines()]
        print(json.dumps(rows[-3:],ensure_ascii=False,indent=2))
        requests=[e['event'] for e in rows if e['kind']=='agent_event' and e['event'].get('kind')=='model_request']
        print(json.dumps({'model_requests':requests},ensure_ascii=False,indent=2))
''')
    elif args.action=='pull':
        import time
        destination=ROOT/'server/benchmark/data'/('home-import-'+str(time.time_ns()))
        destination.mkdir(parents=True)
        selected=['results/'+name for name in args.run] if args.run else ['results']
        if args.view:
            selected.append('observations/'+args.view)
        command='tar -cf - -C ~/work/ciel-companion-benchmark/server/benchmark/data '+ ' '.join(shlex.quote(name) for name in selected)
        process=subprocess.Popen(ssh_args()+[command],stdout=subprocess.PIPE)
        with tarfile.open(fileobj=process.stdout,mode='r|') as archive:
            archive.extractall(destination,filter='data')
        # tarfile stops at the end marker; drain the remaining block padding so
        # tar/ssh cannot block on a full pipe while we wait for their exit.
        while process.stdout.read(65536):
            pass
        process.stdout.close()
        if process.wait():
            raise RuntimeError('Result download failed')
        print(destination)
    elif args.action=='recover':
        remote('''
from pathlib import Path
import subprocess
running=subprocess.check_output(['docker','ps','--filter','label=com.docker.compose.project=ciel-minecraft-benchmark',
    '--filter','label=com.docker.compose.service=benchmark-runner','--format','{{.ID}}'],text=True).strip()
if running:
    raise SystemExit('A benchmark runner is still active; recovery refused')
root=Path.home()/'work/ciel-companion-benchmark/server'
compose=['docker','compose','--env-file','.env.benchmark','-f','compose.benchmark.yaml','--profile','conversation']
subprocess.run(compose+['stop','agent-bench','body-bench'],cwd=root,check=True)
subprocess.run(compose+['exec','-T','minecraft-bench','rcon-cli','data remove storage ciel_benchmark:meta active'],cwd=root,check=True)
''')
    elif args.action=='stop':
        remote('''
from pathlib import Path
import subprocess
running=subprocess.check_output(['docker','ps','--filter','label=com.docker.compose.project=ciel-minecraft-benchmark',
    '--filter','label=com.docker.compose.service=benchmark-runner','--format','{{.ID}}'],text=True).strip()
if running:
    raise SystemExit('A benchmark runner is still active; stop refused')
root=Path.home()/'work/ciel-companion-benchmark/server'
subprocess.run(['docker','compose','--env-file','.env.benchmark','-f','compose.benchmark.yaml',
    '--profile','runner','--profile','conversation','--profile','local','down'],cwd=root,check=True)
''')
    else:
        extra = []
        if args.workspace:
            if args.action not in ('loop','play') or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',args.workspace):
                ap.error('--workspace is a saved workspace name, for loop or play')
            extra += ['--workspace',args.workspace,'--workspace-scope',args.workspace_scope]
        if args.action == 'loop' and args.save_workspace:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', args.save_workspace):
                ap.error('Invalid trial snapshot name')
            extra += ['--save-workspace', args.save_workspace]
        if args.wall_log_probe:
            if args.action != 'loop':
                ap.error('--wall-log-probe is for loop')
            extra.append('--wall-log-probe')
        if args.wall_control:
            if args.action != 'loop':
                ap.error('--wall-control is for loop')
            extra.append('--wall-control')
        if args.support_recall:
            if args.action != 'loop':
                ap.error('--support-recall is for loop')
            extra += ['--support-recall', args.support_recall]
        if args.actions != 'all':
            if args.action not in ('loop','play'):
                ap.error('--actions is for loop or play')
            extra += ['--actions',args.actions]
        if args.action == 'play':
            if not args.save_workspace or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',args.save_workspace) or not args.task:
                ap.error('play needs --task (the arena) and --save-workspace')
            if args.record_view:
                extra.append('--record-view')
            extra.extend(variant_flags)
            extra += ['--play-seconds',args.play_seconds,'--save-workspace',args.save_workspace]
        smoke(args.action,args.task or ['gather_logs'],args.seconds,args.llm_service,args.all,args.failure_streak,
              args.distractors,args.distractor_surface,args.run_seconds,args.seed or [11],args.blocked_action,extra,args.immediate_dig)
