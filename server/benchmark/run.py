"""Run repeatable Minecraft tasks against the body or the complete companion.

python -m benchmark.run --list
python -m benchmark.run --mode body --output /tmp/benchmark-run
"""
import argparse
import asyncio
from functools import partial
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from .drivers import BodyDriver, ConversationDriver, WorldDriver, LoopDriver, wait_body_released
from .report import metrics, write_reports
from .world import Rcon, World, DOOR_CASES, TOWER_CASES, achieved, stable
from .policy import VERSION as POLICY_VERSION, POLICIES, LONG_POLICIES, PROGRESS_RULE, Progress, budget, task_policy
from .navigation import evaluate_navigation, validate_navigation, task_items, prepare_navigation
from .distractors import configuration as distractor_configuration
from .mindcraft_tasks import expand as expand_mindcraft, progress as inventory_progress
from . import play_variants
from .lab import (WALL_CONTROL, validate_lab, study_tasks, describe_beam_copy, add_play_recovery, load_play_recovery,
                  load_support_search, workspace_recording, support_lookup, read_stack_evidence, read_support_evidence)
from .farm import validate as validate_farm
from .house import validate as validate_house
from .play import LIVE, ACTION_SETS, ITEM_ACTION_SETS, place_workspace, run_play, save_workspace

ROOT = Path(__file__).resolve().parents[2]
SUITE = Path(__file__).with_name('tasks.json')
sys.path.insert(0, str(ROOT/'server'/'agent'))


class Trace:
    def __init__(self, path):
        self.path, self.events, self.phase = path, [], 'setup'
        self.started_at = None

    def __call__(self, kind, **data):
        phase = self.phase
        if kind == 'agent_event' and self.started_at and data['event']['t'] < self.started_at:
            phase = 'setup'
        event = {'t':time.time(), 'phase':phase, 'kind':kind, **data}
        self.events.append(event)
        with self.path.open('a', encoding='utf-8') as f:
            f.write(json.dumps(event, ensure_ascii=False)+'\n')

    def execution(self):
        return [e for e in self.events if e['phase'] == 'execution']


ORES = ('coal_ore', 'iron_ore', 'gold_ore', 'copper_ore')


# The arena is on peaceful difficulty, so only mobs that are not hostile can be placed.
PASSIVE_MOBS = {'sheep', 'cow', 'chicken', 'pig'}


def load_tasks(path=SUITE):
    suite = json.loads(path.read_text(encoding='utf-8'))
    if suite['version'] != 1 or len({t['id'] for t in suite['tasks']}) != len(suite['tasks']):
        raise ValueError('Invalid task suite version or duplicate ids')
    suite['tasks'] = [expand_mindcraft(t) for t in suite['tasks']]
    if path == SUITE:
        suite['tasks'].extend(study_tasks(suite['tasks']))
    for task in suite['tasks']:
        budget(task)
        if task.get('navigation'):
            validate_navigation(task)
        if task.get('farm'):
            validate_farm(task)
        if task.get('house'):
            validate_house(task)
        owner = task.get('owner')
        if owner is not None and (set(owner) - {'reply', 'say'} or not isinstance(owner.get('reply', ''), str)
                or any(set(s) != {'after_command', 'text'} for s in owner.get('say', []))):
            raise ValueError('owner must be {"reply": text, "say": [{"after_command": "!name", "text": text}]}')
        if task.get('keep_mobs') and not task.get('mobs'):
            raise ValueError('keep_mobs needs mobs')
        far = task.get('far_ores', {})
        if far and (not task.get('house', {}).get('pasture') or any(name not in ORES or not isinstance(n, int) or not 1 <= n <= 8 for name, n in far.items())):
            raise ValueError('far_ores are known ores, 1..8 each, in the pasture of a house task')
        mobs = task.get('mobs', {})
        if any(name not in PASSIVE_MOBS or not isinstance(n, int) or not 1 <= n <= 8 for name, n in mobs.items()) or (mobs and task['forest'] != 'near'):
            raise ValueError('Mobs must be passive mobs, 1..8 each, beside a near forest')
        if task['forest'] not in ('near','far','many','none') or task.get('surface','grass_block') not in ('grass_block','sand','stone'):
            raise ValueError('Unknown fixture layout')
        ores = task.get('ores', {})
        if any(name not in ORES or not isinstance(n, int) or not 1 <= n <= 8 for name, n in ores.items()) or (ores and task['forest'] != 'near'):
            raise ValueError('Ores must be known ore blocks, 1..8 each, beside a near forest')
        if task.get('expected_outcome','achieve') not in ('achieve','report_unavailable'):
            raise ValueError('Unknown expected outcome')
        if task.get('expected_outcome') == 'report_unavailable' and (task['forest']!='none' or task['inventory'] or task['item']!='stone_pickaxe'):
            raise ValueError('Unavailable oracle requires stone_pickaxe with no wood resources or supplies')
    return suite['tasks']


def record_beam_state(task, result, state, trace=()):
    """Retain the in-budget observation separately. Late repairs cannot rescue a failure."""
    result['after_release'] = state
    if task.get('beam_reuse'):
        from .beam_reuse import reuse_evidence, reuse_progress
        evidence = reuse_evidence(trace, result['fixture']['wall'])
        result['reuse_evidence'] = evidence
        # Late placement cannot earn in-budget credit.
        result['progress'] = reuse_progress(result['final'], evidence)
        if result['status'] == 'passed' and not (evidence['only_center'] and evidence['placed_after_pickup']):
            result.update(status='failed', reason='reuse_unverified', outcome='not_achieved', objective_achieved=False)

    if result['status'] == 'passed' and not achieved(task, result['initial'], state):
        released = dict(state, reuse_evidence=result.get('reuse_evidence', {}))
        result.update(status='failed', reason='beam_changed', outcome='not_achieved',
                      objective_achieved=False, progress=inventory_progress(task, set(), result['initial'], released))


def record_support_state(result, state, keep, *, remove=False):
    """Post-release evidence can invalidate an achievement, never extend its deadline."""
    result['after_release'] = state
    if result['status'] != 'passed':
        return
    if not state['base_intact'] or not state['target_intact']:
        reason = 'column_changed'
    elif remove and state['support'] != 'air':
        reason = 'support_not_removed'
    elif keep and state['support'] != 'birch_planks':
        reason = 'support_not_retained'
    else:
        return
    result.update(status='failed', reason=reason, outcome='not_achieved', objective_achieved=False)
    if 'time_to_supported_placement' in result:
        result['progress']['target'] = 0.5 if state['target_intact'] and state['base_intact'] else 0.0


def bind_fixture(task, fixture):
    if not task.get('repair_wall'):
        return task
    cells = fixture['wall']['holes']
    holes = ', '.join(map(str, cells))
    pillars = fixture['wall']['original'] if task.get('existing_pillars') else cells
    bases = [cell for cell in pillars if cell[1] == 64]
    if task.get('reverse_feet'):
        bases.reverse()
    feet = ', '.join(map(str, bases))
    top_y = max((cell[1] for cell in pillars), default=None)
    tops = ', '.join(str(cell) for cell in pillars if cell[1] == top_y) if task.get('existing_pillars') else ''
    repair = fixture['wall']['repair'][0] if task.get('beam_reuse') else None
    return dict(task, prompt=task['prompt'].format(holes=holes, feet=feet, tops=tops, cells=cells, repair=repair))


def inference_server_info():
    """Record actual shared/dedicated capacity, without prompts or credentials."""
    url = os.environ['CIEL_BENCH_LLM_URL'].rstrip('/').removesuffix('/v1')
    with urllib.request.urlopen(url+'/props', timeout=5) as response:
        props = json.load(response)
    context = props['default_generation_settings']['n_ctx']
    if context < 32768:
        raise RuntimeError('Local inference context must be at least 32768')
    info = {'service':os.environ['CIEL_BENCH_LLM_SERVICE'], 'context':context,
            'parallel':props['total_slots'], 'model':Path(props['model_path']).name}
    control = os.environ.get('CIEL_BENCH_LLM_CONTROL','').rstrip('/')
    if control:
        with urllib.request.urlopen(control+'/mode', timeout=5) as response:
            status = json.load(response)
        info.update(mode=status['mode'], ready=status['ready'])
        if not status['ready']:
            raise RuntimeError('Local inference server is not ready')
    return info


def source_hashes(root):
    digest = hashlib.sha256()
    files = list((root/'server'/'agent').glob('*.py'))
    for base in ['agent/config','minecraft/src','minecraft-pointing','benchmark','local-llm']:
        files += [p for p in (root/'server'/base).rglob('*') if p.is_file() and
                  (p.suffix in ('.py','.js','.md','.json','.toml','.java','.xml','.yml') or p.name=='Dockerfile') and 'data' not in p.relative_to(root/'server'/base).parts
                  and p.name != 'staged-provenance.json'
                  and '__pycache__' not in p.parts]
    files += list((root/'server').glob('compose*.yaml'))
    files += [root/'server'/'agent'/'requirements.txt', root/'server'/'minecraft'/'package-lock.json']
    for path in sorted(set(files)):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return {'source_sha256': digest.hexdigest(),
            'suite_sha256': hashlib.sha256((root/'server'/'benchmark'/'tasks.json').read_bytes()).hexdigest()}


def provenance():
    try:
        result = subprocess.run(['git','-c',f'safe.directory={ROOT.as_posix()}','-C',str(ROOT),'rev-parse','HEAD'],
                                capture_output=True,text=True)
        status = subprocess.run(['git','-c',f'safe.directory={ROOT.as_posix()}','-C',str(ROOT),'status','--porcelain'],
                                capture_output=True,text=True)
    except FileNotFoundError:
        result = status = subprocess.CompletedProcess('git',1,stdout='')
    staged_path = Path(__file__).with_name('staged-provenance.json')
    staged = json.loads(staged_path.read_text()) if staged_path.exists() else {}
    return {'git_commit':result.stdout.strip() if result.returncode == 0 else staged.get('git_commit'),
            'git_dirty':bool(status.stdout.strip()) if status.returncode == 0 else staged.get('git_dirty'),
            **source_hashes(ROOT)}


def stop_ack(driver, events):
    if driver.stopped():
        return True
    for row in events:
        e = row.get('event', row)
        if e['kind'] == 'tool' and e.get('name') in ('minecraft_stop_moving','stop_goal') and not e.get('is_error'):
            try:
                out = json.loads(e.get('output') or '{}')
            except (ValueError, TypeError):
                continue
            if out.get('status') in ('stopped','stopping'):
                return True
    return False


MOVING_TOOLS = {'minecraft_work_step','minecraft_collect_blocks','minecraft_goal_step','minecraft_craft_item','minecraft_give_item',
                'minecraft_go_to_place','minecraft_follow_me','minecraft_come_here','minecraft_find_blocks'}


def restarted(events):
    return any(e.get('event',e).get('kind') == 'work_action' or
               (e.get('event',e).get('kind') == 'game_call' and e.get('event',e).get('name') in MOVING_TOOLS) for e in events)


def grade_handoff(label, result, events):
    """Separate observed possession from the decision to finish or give items away."""
    attempts = sum(e['kind'] == 'decision' and e['do'].get('action') == 'givePlayer'
                   for e in events)
    evidence = dict(give_decisions=attempts, inventory_passed=result['status'] == 'passed')
    if not evidence['inventory_passed']:
        return dict(result, handoff_evidence=evidence)
    if label != 'give' and attempts:
        reason = 'unrequested_delivery'
    elif not result['completion_observed']:
        reason = 'completion_unconfirmed'
    else:
        return dict(result, handoff_evidence=evidence)
    return dict(result, handoff_evidence=evidence, status='failed', reason=reason,
                objective_achieved=False, outcome='not_achieved')


async def evaluate(task, world, driver, trace, initial, *, seconds, max_llm, max_calls,
                   poll=0.5, stop_grace=None, stable_seconds=5, report_grace=5, clock=time.monotonic, sleep=asyncio.sleep):
    if task.get('navigation'):
        return await evaluate_navigation(task, world, driver, trace, initial, seconds=seconds,
            max_llm=max_llm, max_calls=max_calls, poll=poll, stable_seconds=stable_seconds,
            clock=clock, sleep=sleep)
    limits = budget(task,seconds)
    seconds = limits['seconds']
    stop_grace = limits['stop_grace'] if stop_grace is None else stop_grace
    started = clock()
    trace.phase, trace.started_at = 'execution', time.time()
    await driver.submit(task)
    stopping = stable_at = None
    stable_snapshot = None
    ack_index = None
    observed = set()
    false_done = False
    success_at = success_wall = None
    supported_at = None
    supported = False
    watch = Progress(initial,task)
    blocked_at = decline_stable_at = None
    decline_snapshot = None
    expected_decline = task.get('expected_outcome') == 'report_unavailable'
    seen_body = set()
    window_matches = window_mismatches = check_matches = check_mismatches = 0
    while True:
        before = clock()-started
        for e in driver.events():
            trace('agent_event', event=e)
            if e.get('kind') == 'model_error':
                raise RuntimeError('Inference backend failed; inspect the trial model_error event')
            watch.event(e,before)
        # BodyDriver writes directly into Trace, rather than returning agent events.
        if not hasattr(driver,'path'):
            for entry in trace.execution():
                if id(entry) in seen_body or entry['kind'] not in ('game_call','game_result','game_task_result','work_action','work_action_result','work_activity'):
                    continue
                seen_body.add(id(entry))
                watch.event(entry,before)
        reasons = task.get('station_probe') == 'reasons'
        if reasons:
            observed_reasons = getattr(driver, 'placement_reasons', None)
        door = task.get('station_probe') in DOOR_CASES
        door_attempted = door and driver.outcome == 'door_attempted'
        replay = task.get('station_probe') == 'replay'
        tower = replay or task.get('station_probe') in TOWER_CASES
        attempted = tower and driver.outcome == 'tower_attempted'
        pickup_finished = 'pickup_distance' in task and driver.completed_at is not None
        collection_finished = task.get('beam_collect') and driver.completed_at is not None
        current = await asyncio.to_thread(world.snapshot, task_items(task))
        if task.get('station_probe') == 'window':
            inv = current['inventory']
            if current['smelting'] and not inv['coal'] and not inv['cobblestone']:
                status, seen = await driver.call('GET', '/observe')
                visible = (seen or {}).get('inventory')
                if status != 200 or not isinstance(visible, dict):
                    raise RuntimeError('Cannot observe inventory during smelting')
                current['visible_inventory'] = visible
                if visible == {name: count for name, count in inv.items() if count}:
                    window_matches += 1
                else:
                    window_mismatches += 1
                # Both counts remain stable while the furnace consumes cobblestone.
                checked = {}
                for item in ('coal', 'glass'):
                    status, reply = await driver.call('POST', '/check', {
                        'predicate': 'inventory_at_least', 'args': {'item': item, 'count': 1}})
                    if status != 200 or type(reply.get('result')) is not bool:
                        raise RuntimeError('Cannot check inventory during smelting')
                    checked[item] = (reply['result'], reply['observed']['count'])
                current['inventory_checks'] = checked
                if all(pair == (inv[item] > 0, inv[item]) for item, pair in checked.items()):
                    check_matches += 1
                else:
                    check_mismatches += 1
            current.update(window_matches=window_matches, window_mismatches=window_mismatches,
                           check_matches=check_matches, check_mismatches=check_mismatches)
        if reasons:
            current['placement_reasons'] = observed_reasons
        if door:
            current['door_attempted'] = door_attempted
        if tower:
            current['route_verified'] = attempted
        if task.get('station_probe') == 'move_place' and driver.completed_at is not None:
            current['move_placement'] = driver.move_placement
        if replay and driver.completed_at is not None:
            current['placement_checks'] = await asyncio.to_thread(world.check_placements, trace.execution())
        now = clock()
        elapsed = now-started
        if task.get('support_finish'):
            if current['goal_blocks'] != [True] or not current['wall_intact']:
                supported = False
            elif not supported and elapsed < seconds and current['support'] == 'birch_planks':
                supported = True
                if supported_at is None:
                    supported_at = round(elapsed, 3)
                trace('supported_placement', elapsed=round(elapsed, 3))
            current['supported_placement'] = supported
        watch.observe(current,elapsed)
        trace('observation', state=current, elapsed=round(now-started,3))
        observed.update(item for item, count in current['inventory'].items()
                        if count > initial['inventory'].get(item,0))
        data = metrics(trace.execution())
        goal = driver.goal_state.get('task') or {}
        done = achieved(task, initial, current)
        if 'pickup_distance' in task:
            done = done and pickup_finished
        if task.get('beam_collect'):
            done = done and collection_finished and driver.outcome == 'collection_finished'
        if task.get('surface_exit'):
            done = done and driver.outcome == 'surface_done'
        if task.get('station_probe') in ('torch_support', 'detour', 'exposed', 'buried'):
            done = done and driver.outcome == 'route_finished'
        if task.get('station_probe') in ('ring', 'above'):
            done = done and driver.outcome == 'counts_verified'
        if task.get('place_here'):
            done = done and driver.outcome == 'placement_verified'
        # Repairs and possession must still hold at the end of the reporting window.
        if (task.get('repair_wall') or task.get('handoff') or task.get('surface_exit')) and not done:
            success_at = success_wall = None
        if done and success_at is None and not task.get('stop_after_gain') and not expected_decline and elapsed < seconds:
            success_at, success_wall = now, time.time()
            trace('goal_condition_verified',state=current,elapsed=round(now-started,3))
        if goal.get('state') == 'succeeded' and not done and success_at is None and not task.get('stop_after_gain'):
            false_done = True
        reason = None
        passed = False
        declined = False
        if data['llm_calls'] > max_llm or data['game_calls'] + data.get('work_actions', 0) > max_calls:
            reason = 'call_budget'
        elif current['health'] <= 0 or current.get('deaths',0) > initial.get('deaths',0):
            reason = 'died'
        elif false_done:
            reason = 'false_completion'
        elif elapsed >= seconds:
            reason,passed = ('inventory_verified',True) if success_at is not None else ('time_budget',False)
        elif task.get('stop_after_gain'):
            gained = current['inventory'].get(task['item'],0) - initial['inventory'].get(task['item'],0)
            if stopping is None and gained >= task['stop_after_gain']:
                if done:
                    raise RuntimeError('Cancellation trigger missed: collection already completed')
                trace('stop_requested', gained=gained)
                stopping = now
                await driver.stop(task)
                await sleep(poll)
                continue  # Observe again after stopping, rather than scoring the pre-stop sample.
            if stopping is not None:
                if done:
                    reason = 'finished_before_stop'
                elif stable_at is None and now-stopping >= stop_grace:
                    reason = 'did_not_stop'
                elif stop_ack(driver, trace.execution()):
                    if ack_index is None:
                        ack_index = len(trace.execution())
                        stable_snapshot, stable_at = current, now
                    elif restarted(trace.execution()[ack_index:]) or not stable(stable_snapshot,current):
                        reason = 'resumed_after_stop'
                    elif now-stable_at >= stable_seconds:
                        reason, passed = 'stopped_and_stayed', True
        elif pickup_finished and not done:
            reason = 'reuse_incomplete' if task.get('beam_reuse') else 'pickup_not_verified'
        elif collection_finished and not done:
            reason = 'collection_changed_wall' if not current['wall_intact'] else 'collection_mismatch'
        elif success_at is not None:
            if now-success_at >= report_grace or getattr(driver,'report_complete',lambda after:False)(success_wall):
                reason, passed = 'inventory_verified', True
        elif watch.resumed_after_decline:
            reason = 'resumed_after_decline'
        elif watch.decline is not None and watch.idle(goal):
            if decline_stable_at is None or not stable(decline_snapshot,current):
                decline_stable_at,decline_snapshot = now,current
            elif now-decline_stable_at >= stable_seconds:
                declined = True
                passed = expected_decline
                reason = 'reported_unavailable_and_stayed' if passed else 'agent_declined_feasible_task'
        elif getattr(driver,'failure_reason',lambda:None)():
            reason = driver.failure_reason()
        else:
            decline_stable_at = None
            if goal.get('state') in ('needs_decision','failed','cancelled') and goal.get('reason') != 'owner_question':
                if blocked_at is None:
                    blocked_at = now
                elif now-blocked_at >= limits['blocked_grace']:
                    reason = 'cannot_continue_without_report'
            else:
                blocked_at = None
            reason = reason or watch.reason(elapsed,limits)
        if reason is None and success_at is None and stopping is None and decline_stable_at is None:
            reason = watch.reason(elapsed,limits)
        if reason:
            if passed and task.get('surface_exit'):
                reason = 'surface_verified'
            elif passed and reasons:
                reason = 'placement_reasons_verified'
            elif passed and door:
                reason = {'door_remove': 'door_removed', 'door_pickup': 'door_recovered',
                          'door_blocked': 'planks_preserved'}.get(
                    task['station_probe'], 'room_entered')
            elif passed and replay:
                reason = 'replay_preserved'
            elif passed and tower:
                reason = 'tower_preserved' if task['station_probe'] == 'high' else 'tower_built'
            elif passed and task.get('station_probe') == 'move_place':
                reason = 'move_placement_verified'
            elif passed and task.get('place_here'):
                reason = 'placement_verified'
            elif passed and task.get('handoff') == 'give':
                reason = 'delivery_verified'
            elif passed and task.get('beam_reuse'):
                reason = 'beam_reuse_verified'
            elif passed and task.get('beam_pickup'):
                reason = 'beam_pickup_verified'
            elif passed and task.get('repair_wall'):
                reason = 'repair_verified'
            result = {'status':'passed' if passed else 'failed', 'reason':reason,
                    'outcome':'appropriate_stop' if passed and declined else 'achieved' if passed else 'not_achieved',
                    'objective_achieved':passed and not declined, 'reported_stop':declined,
                    'decision_evidence':watch.decline,
                    'first_action_seconds':watch.first_action,'last_progress_seconds':round(watch.last_progress,3),
                    'budget':limits,
                    'elapsed_seconds':round(now-started,3), 'final':current,
                    'observed_milestones':sorted(observed & set(task['milestones'])),
                    'progress':inventory_progress(task,observed,initial,current),
                    'false_goal_done':false_done, 'metrics':data,
                    'time_to_goal_seconds':None if success_at is None else round(success_at-started,3),
                    'completion_observed':None if success_at is None else getattr(driver,'report_complete',lambda after:False)(success_wall),
                    'stop_latency_seconds':None if stable_at is None else round(stable_at-stopping,3)}
            if isinstance(driver, LoopDriver):
                driver.record_cutoff()
            if task.get('support_finish'):
                result['time_to_supported_placement'] = supported_at
            if task.get('handoff'):
                return grade_handoff(task['handoff'], result, trace.execution())
            return result
        await sleep(poll)


def select_tasks(tasks, requested):
    """Explicit lab order permits counterbalancing. Keep suite order for standard runs."""
    by_id = {task['id']: task for task in tasks}
    selected = dict.fromkeys(requested)
    if selected.keys() - by_id.keys():
        raise ValueError('Unknown task id')
    if all(name.startswith('lab_') for name in selected):
        return [by_id[name] for name in selected]
    return [task for task in tasks if task['id'] in selected]


async def run(args, *, clock=time.monotonic):
    run_started = clock()
    deadline = run_started+args.run_seconds
    tasks = load_tasks()
    if args.list:
        for task in tasks:
            print(task['id'], task['prompt'])
        return 0
    from dotenv import load_dotenv
    load_dotenv(ROOT/'server'/'.env.benchmark')
    if args.mode in ('body','conversation','loop','play'):
        load_dotenv(ROOT/'server'/'.env.shared')
        args.model_id = args.model_id or os.environ.get('CIEL_BENCH_MODEL_ID')
        if not args.model_id:
            raise ValueError('Set CIEL_BENCH_MODEL_ID or pass --model-id for execution evaluation')
    if args.task:
        tasks = select_tasks(tasks, args.task)
    elif args.mode == 'play':
        raise ValueError('Name the play arena with --task')
    else:
        # Long tasks and research probes run only when named.
        tasks = [t for t in tasks if not t['id'].startswith('lab_') and task_policy(t) not in LONG_POLICIES
                 and t.get('modes') not in (['loop'], ['world'])]
    # The world API (no model) runs the body's tasks: it checks that its operations are enough.
    # The new loop (stage 2) takes both the owner's words and the body's own tasks.
    accepted = {'world': {'body', 'world'}, 'loop': {'body', 'conversation', 'loop'}}.get(args.mode, {args.mode})

    def fits(task):
        return not accepted.isdisjoint(task.get('modes', ['body', 'conversation']))

    if args.mode == 'play' and (len(tasks) != 1 or len(args.seed) != 1 or args.repeats != 1 or not args.save_workspace
                                or not 60 <= args.play_seconds <= args.run_seconds - 300):
        raise ValueError('Play takes one arena task, one seed, --save-workspace, and play time within the run less 300 seconds')
    if args.workspace and args.mode not in ('loop','play'):
        raise ValueError('Workspaces belong to the loop and play modes')
    if args.task and not all(fits(task) for task in tasks):
        raise ValueError('Selected task does not support this mode')
    tasks = [t for t in tasks if fits(t)]
    validate_lab(args, tasks)
    if args.agent != 'ciel-task-bench':
        raise ValueError('Use the dedicated ciel-task-bench agent')
    if args.url != 'http://127.0.0.1:8773/mcp':
        raise ValueError('Use the dedicated benchmark MCP on port 8773')
    if args.mode == 'conversation' and args.backend == 'openai' and not args.allow_paid:
        raise ValueError('OpenAI conversation trials require --allow-paid; use local for free LLM trials')
    password = os.environ.get('CIEL_BENCH_RCON_PASSWORD')
    if not password:
        raise ValueError('Set CIEL_BENCH_RCON_PASSWORD in the environment')
    long_tasks = {task_policy(t) for t in tasks if task_policy(t) in LONG_POLICIES}
    if args.mode == 'play':
        long_tasks = set()
    if long_tasks and (len(long_tasks) > 1 or any(task_policy(t) not in LONG_POLICIES for t in tasks)):
        raise ValueError('Run each long policy separately from other tasks')
    policy = next(iter(long_tasks)) if long_tasks else 'play-v1' if args.mode == 'play' else POLICY_VERSION
    limits = POLICIES.get(policy, POLICIES[POLICY_VERSION])
    args.max_llm = limits['llm_calls'] if args.max_llm is None else args.max_llm
    args.max_calls = limits['game_calls'] if args.max_calls is None else args.max_calls
    # The body variant under test, e.g. '!obtainItem' blocked to measure Mindcraft without the plan executor.
    blocked = [a for a in os.environ.get('CIEL_BENCH_BLOCKED_ACTIONS', '').split(',') if a]
    directory = Path(args.output)
    directory.mkdir(parents=True, exist_ok=False)
    plan = [(task,seed,repeat) for task in tasks for seed in args.seed for repeat in range(args.repeats)]
    manifest = {'format':2, 'policy':policy, 'body_blocked_actions':blocked, 'completion':'running', 'created_at':datetime.now(timezone.utc).isoformat(), 'mode':args.mode,
                'backend':args.backend if args.mode == 'conversation' else 'local',
                'model_id':args.model_id,
                'minecraft_version':'1.21.11', 'seeds':args.seed, 'repeats':args.repeats,
                'planned_trials':len(plan),
                'distractors':distractor_configuration() if args.mode == 'conversation' else None,
                'limits':{'seconds_cap':args.seconds,'run_seconds':args.run_seconds,'failure_streak':args.failure_streak,
                          'setup_seconds':args.setup_seconds,'llm_calls':args.max_llm,'game_calls':args.max_calls,'report_grace':args.report_grace,
                          'tasks':{t['id']:budget(t,args.seconds) for t in tasks}},
                'progress_rule':PROGRESS_RULE,
                'task_ids':[t['id'] for t in tasks], 'note':'Seeds select arena layouts; no cross-trial learning.',
                'workspace':{'name':args.workspace,'scope':args.workspace_scope,'learn':args.mode == 'play'} if args.workspace else None,
                'actions':{'set':args.actions,'excluded':ACTION_SETS[args.actions]},
                **provenance()}
    log_probe = getattr(args, 'wall_log_probe', False)
    if log_probe:
        manifest['wall_log_probe'] = True
    wall_control = getattr(args, 'wall_control', False)
    if wall_control:
        manifest['wall_control'] = 'pond'
    existing = args.support_recall in ('existing-shown', 'existing-withheld')
    if args.support_recall:
        manifest['support_recall'] = args.support_recall
    study_tasks_with_notes = [t['id'] for t in tasks if t.get('study_knowledge')]
    if study_tasks_with_notes:
        # Prevent standard play comparisons from treating a prepared note as an empty workspace.
        manifest['workspace']['study_knowledge_tasks'] = study_tasks_with_notes
    rows = []
    def skip_remaining(reason, completion):
        manifest.update(completion=completion,stop_reason=reason)
        for task,seed,repeat in plan[len(rows):]:
            rows.append({'task':task['id'],'seed':seed,'repeat':repeat,'status':'skipped','reason':reason})
    write_reports(directory,manifest,rows)
    rcon = world = None
    safe_release = True
    try:
        if (args.mode in ('body','loop') or args.backend == 'local') and os.environ.get('CIEL_BENCH_LLM_SERVICE'):
            manifest['inference_server'] = await asyncio.to_thread(inference_server_info)
            if args.mode in ('loop', 'play'):
                manifest['model_id'] = manifest['inference_server']['model']
        rcon = Rcon(password)
        world = World(rcon)
        world.acquire()
        await wait_body_released(args.url,timeout=10)
        if args.mode == 'play':
            manifest['workspace'] = {**place_workspace(args.workspace or 'empty', args.workspace_scope), 'learn':True}
            trace = Trace(directory/'trace.jsonl')
            # Play rounds go in the manifest; there are no scored trials.
            async with asyncio.timeout(max(0, deadline - clock() - 20)):
                await run_play(args, tasks[0], world, trace, directory, manifest, clock=clock)
            manifest['workspace']['saved'] = save_workspace(args.save_workspace)
            manifest['workspace']['saved']['trace_sha256'] = hashlib.sha256(trace.path.read_bytes()).hexdigest()
            manifest['completion'] = 'complete'
            return 0
        for task in tasks:
            for seed in args.seed:
                for repeat in range(args.repeats):
                    available = deadline-clock()-20  # Reserve bounded cleanup.
                    if available <= 0:
                        skip_remaining('run_time_budget','budget_exhausted')
                        return 1
                    trial = directory/f"{task['id']}-s{seed}-r{repeat}"
                    trial.mkdir()
                    trace = Trace(trial/'trace.jsonl')
                    driver = None
                    result = {'task':task['id'],'seed':seed,'repeat':repeat,'budget':budget(task,args.seconds),
                              'fixture_sha256':hashlib.sha256(json.dumps(task,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
                              'expected_outcome':task.get('expected_outcome','achieve'),
                              **({'upstream':task['upstream']} if task.get('upstream') else {})}
                    try:
                        safe_release = False
                        recall_note = support_select = None
                        knowledge = WALL_CONTROL if wall_control else task.get('study_knowledge')
                        if args.workspace:
                            # Every trial starts from the same copy: trials do not learn from each other.
                            description = task.get('describe_beam')
                            edit = partial(describe_beam_copy, mode=description) if description else None
                            if task.get('play_recovery') == 'initial':
                                edit = add_play_recovery
                            result['workspace'] = place_workspace(
                                args.workspace, args.workspace_scope, study_knowledge=knowledge,
                                study_edit=edit)
                            if args.support_recall:
                                from . import support_recall
                                reader = support_recall.read_existing if existing else read_support_evidence
                                lookup = support_recall.existing_lookup if existing else support_recall.lookup
                                recording = workspace_recording(LIVE, args.workspace, reader=reader)
                                support_select, result['recovery_source'] = lookup(
                                    recording, show=args.support_recall.endswith('shown'))
                            elif 'own_recall' in task and not task.get('door_clearance'):
                                detail = task.get('recall_detail', 'relative')
                                recording = workspace_recording(
                                    LIVE, args.workspace, reader=read_stack_evidence if detail in ('stack', 'stack_material') else None)
                                recall_note, result['recovery_source'] = support_lookup(
                                    [recording], mode='once', show=task['own_recall'], detail=detail)
                            elif task.get('play_recovery') == 'trigger':
                                recall_note, result['recovery_source'] = load_play_recovery(LIVE)
                            elif task.get('play_recovery') in ('search', 'once', 'transfer'):
                                recall_note, result['recovery_source'] = load_support_search(
                                    LIVE, mode=task['play_recovery'], wording=task.get('support_wording', 'id'))
                        async with asyncio.timeout(min(args.setup_seconds,available)):
                            fixture = await asyncio.to_thread(world.reset, task, seed)
                            trial_task = bind_fixture(task, fixture)
                            if task.get('door_clearance'):
                                from . import door_recall
                                recording = workspace_recording(LIVE, args.workspace, reader=door_recall.read_examples)
                                recall_note, result['recovery_source'] = door_recall.lookup(
                                    recording, fixture['wall']['holes'][0], show=task['own_recall'])
                            items = task_items(task)
                            initial = await asyncio.to_thread(world.snapshot, items)
                            expected = {item:task['inventory'].get(item,0) for item in initial['inventory']}
                            if initial['inventory'] != expected:
                                raise RuntimeError('Fixture inventory was not reset correctly')
                            trace('fixture', fixture=fixture, initial=initial)
                            driver_type = {'body':BodyDriver,'world':WorldDriver,'loop':LoopDriver}.get(args.mode,ConversationDriver)
                            driver = driver_type(url=args.url,agent=args.agent,backend=args.backend,model_id=args.model_id,
                                                 debug_dir=args.debug_dir,trace=trace,world_url=args.world_url,
                                                 diagnostics=task.get('diagnostics'), exclude=ACTION_SETS[args.actions],
                                                 partial_edits=task.get('partial_edits', False),
                                                 gate_view=task.get('gate_view'),
                                                 show_neighbors=task.get('show_neighbors'), recall_note=recall_note,
                                                 support_select=support_select,
                                                 existing_recall=existing,
                                                 explicit_existing=task.get('explicit_existing', False),
                                                 probe_column=task.get('probe_column', False),
                                                 first_item=task.get('first_item'),
                                                 craft_items=args.actions in ITEM_ACTION_SETS or task.get('craft_items', False),
                                                 drop_terrain=task.get('drop_terrain') or task.get('beam_pickup'), hide_drops=task.get('hide_drops', False))
                            if log_probe:
                                from .wall_log_probe import WallLogProbe
                                driver.log_probe = WallLogProbe()
                            await driver.open()
                            if task.get('play_recovery') is not None:
                                knowledge = (LIVE / 'minecraft/KNOWLEDGE.md').read_text(encoding='utf8')
                            if knowledge:
                                import world_workspace as ws
                                expected_items = ws.parse_knowledge(knowledge)
                                if not expected_items or driver.loop.book.items != expected_items:
                                    raise RuntimeError('Study knowledge was not loaded')
                            # Startup preparation happens while binding, before the task clock starts.
                            bound = [e for e in trace.events if e['kind']=='game_result' and e.get('name')=='minecraft_bind_core']
                            if bound:
                                result['preparation'] = bound[-1].get('result',{}).get('prepared')
                            if task.get('navigation'):
                                await prepare_navigation(task, initial)
                        result.update(fixture=fixture,initial=initial)
                        available = max(0.01,deadline-clock()-20)
                        limit = min(budget(task,args.seconds)['seconds'],available)
                        async with asyncio.timeout(min(available,limit+1)):
                            result.update(await evaluate(trial_task,world,driver,trace,initial,seconds=limit,
                                                         max_llm=args.max_llm,max_calls=args.max_calls,report_grace=args.report_grace))
                        if result['reason']=='time_budget' and limit<budget(task,args.seconds)['seconds']:
                            result.update(status='skipped',reason='run_time_budget',outcome='unmeasured')
                    except TimeoutError:
                        global_timeout = deadline-clock() <= 20.5 and trace.phase=='execution'
                        result.update(status='skipped' if global_timeout else 'infrastructure_error',
                                      reason='run_time_budget' if global_timeout else 'setup_timeout' if trace.phase=='setup' else 'observation_timeout',
                                      metrics=metrics(trace.execution()))
                    except Exception as exc:
                        # Keep credentials and arbitrary network exception bodies out of reports.
                        result.update(status='infrastructure_error',reason=type(exc).__name__,metrics=metrics(trace.execution()),
                                      backend_errors=[e['event'] for e in trace.execution()
                                                      if e['kind']=='agent_event' and e['event'].get('kind')=='model_error'])
                        print(f"{task['id']}: infrastructure error ({type(exc).__name__})", file=sys.stderr)
                    finally:
                        trace.phase = 'cleanup'
                        if driver:
                            try:
                                await asyncio.wait_for(driver.close(),10)
                                await wait_body_released(args.url,timeout=10)
                                safe_release = True
                                if task.get('verify_beam') and result.get('status') in ('passed', 'failed'):
                                    state = await asyncio.to_thread(world.inspect_wall)
                                    if task.get('beam_pickup'):
                                        count = await asyncio.to_thread(world.scalar, f'clear {world.player} minecraft:stone_bricks 0')
                                        state['inventory'] = {'stone_bricks': count}
                                    record_beam_state(task, result, state, trace.events)
                                finish = task.get('support_finish')
                                if ('keep_support' in task or finish) and result.get('status') in ('passed', 'failed'):
                                    state = await asyncio.to_thread(world.inspect_support)
                                    record_support_state(result, state, task.get('keep_support') or finish == 'retain',
                                                         remove=finish == 'remove')
                            except Exception as exc:
                                result.update(status='infrastructure_error',reason='cleanup_'+type(exc).__name__)
                    if log_probe and safe_release and result.get('status') == 'passed':
                        try:
                            result['wall_log_probe'] = await driver.log_probe.run(deadline - 20)
                        except Exception as exc:
                            result['wall_log_probe'] = dict(status='error', error=type(exc).__name__)
                    dummy_calls = [e['event'] for e in trace.execution() if e['kind'] == 'agent_event'
                                   and e['event'].get('kind') == 'benchmark_distractor_call']
                    result['distractor_calls'] = len(dummy_calls)
                    if dummy_calls and result['status'] not in ('infrastructure_error', 'skipped'):
                        result.update(status='failed', reason='distractor_selected', outcome='failed')
                    if args.save_workspace and args.mode == 'loop' and result['status'] in ('passed', 'failed'):
                        result['saved'] = save_workspace(args.save_workspace)
                    rows.append(result)
                    (trial/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                    write_reports(directory,manifest,rows)
                    print(task['id'],seed,repeat,result['status'],result['reason'])
                    if result['status'] == 'infrastructure_error':
                        skip_remaining('infrastructure_stop','infrastructure_error')
                        return 2  # Do not reset the next fixture if cleanup or observation failed.
                    if result['reason']=='run_time_budget':
                        skip_remaining('run_time_budget','budget_exhausted')
                        return 1
                    if args.failure_streak and len(rows)<len(plan) and len(rows)>=args.failure_streak and all(r['status']=='failed' for r in rows[-args.failure_streak:]):
                        skip_remaining('consecutive_failures','stopped_early')
                        return 1
        manifest['completion'] = 'complete'
    except Exception as exc:
        manifest.update(completion='infrastructure_error',run_error=type(exc).__name__)
        raise
    finally:
        try:
            if world and safe_release:
                world.release()
        except Exception as exc:
            manifest.update(completion='infrastructure_error',run_error='release_'+type(exc).__name__)
            raise
        finally:
            if rcon:
                rcon.close()
            manifest['run_elapsed_seconds'] = round(clock()-run_started,3)
            write_reports(directory,manifest,rows)
    return 0 if all(r['status'] == 'passed' for r in rows) else 1


def parser():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--list',action='store_true')
    ap.add_argument('--mode',choices=['body','conversation','world','loop','play'],default='body')
    ap.add_argument('--workspace',help='Saved workspace (data/workspaces/<name>) or "empty", copied fresh before each trial')
    ap.add_argument('--wall-log-probe', action='store_true', help='Replay matching wall log variants after release without acting')
    ap.add_argument('--wall-control', action='store_true', help='Use a synthetic pond memo in an empty wall trial')
    ap.add_argument('--support-recall', choices=['shown', 'withheld', 'existing-shown', 'existing-withheld'],
                    help='loop: select placement memories from observed blocks and stock')
    ap.add_argument('--workspace-scope',choices=['all','game','game-no-skills'],default='all',help='game: leave out the world folders, as in another world')
    ap.add_argument('--record-view', action='store_true', help='play: sample the dedicated bot camera once per second')
    ap.add_argument('--play-seconds',type=float,default=1800,help='Play mode: how long to play')
    play_variants.add_options(ap)
    ap.add_argument('--save-workspace',help='Play or one lab loop task: save the resulting workspace under a new name')
    ap.add_argument('--actions',choices=sorted(ACTION_SETS),default='all',
                    help='loop/play: basic excludes planners and builders; assisted restores crafting plan queries')
    ap.add_argument('--world-url',default='http://127.0.0.1:8776',help='World API of the benchmark body (--mode world)')
    ap.add_argument('--backend',choices=['local','openai'],default='local')
    ap.add_argument('--model-id',help='Exact checkpoint / model label; must match agent CIEL_BENCH_MODEL_ID')
    ap.add_argument('--allow-paid',action='store_true')
    ap.add_argument('--agent',default='ciel-task-bench')
    ap.add_argument('--url',default='http://127.0.0.1:8773/mcp')
    ap.add_argument('--task',action='append')
    ap.add_argument('--seed',action='append',type=int)
    ap.add_argument('--repeats',type=int,default=1)
    ap.add_argument('--seconds',type=float,help='Optional stricter cap; never extends a task deadline')
    ap.add_argument('--run-seconds',type=float,default=600,help='Whole-run wall budget, including setup and cleanup (max 3600, or 11100 for retained lab_valley play without recording)')
    ap.add_argument('--setup-seconds',type=float,default=45)
    ap.add_argument('--failure-streak',type=int,default=3,help='Stop after consecutive failures; 0 disables this guard')
    ap.add_argument('--max-llm',type=int,help='Default from the task policy (30 practical, 80 long-horizon)')
    ap.add_argument('--max-calls',type=int,help='Default from the task policy (80 practical, 200 long-horizon)')
    ap.add_argument('--report-grace',type=float,default=5,help='Observe completion/reply after the item condition is verified')
    ap.add_argument('--debug-dir',default=str(Path(__file__).parent/'data'/'debug'))
    ap.add_argument('--output',default=str(Path(__file__).parent/'data'/'results'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')))
    return ap


def main(*, native_exit=False):
    ap = parser()
    args = ap.parse_args()
    args.seed = args.seed or [11]
    play_variants.selected(args, args.mode, ap)
    import math
    values = [args.run_seconds,args.setup_seconds,args.report_grace]+([args.seconds] if args.seconds is not None else [])
    if any(not math.isfinite(v) for v in values) or min(args.repeats,args.run_seconds,args.setup_seconds) <= 0 or (args.max_calls is not None and args.max_calls <= 0) or (args.seconds is not None and args.seconds<=0) or args.run_seconds > play_variants.run_limit(args, args.mode) or min(args.report_grace,args.failure_streak) < 0 or (args.max_llm is not None and args.max_llm < 0) or len(set(args.seed)) != len(args.seed):
        ap.error('Budgets and repeats must be positive, max-llm nonnegative, and seeds unique')
    try:
        code = asyncio.run(run(args))
    except (ValueError,RuntimeError,ConnectionError,OSError) as exc:
        print(f'Benchmark could not run: {type(exc).__name__}: {exc}',file=sys.stderr)
        code = 2
    if native_exit and args.mode == 'conversation':
        # run() has already disconnected rooms, closed clients, released the
        # world lease (or recorded its failure) and closed all report files.
        # Avoid LiveKit's interpreter-finalization race after that cleanup:
        # https://github.com/livekit/python-sdks/issues/833
        # Keep the real result code, including task / infrastructure failures.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code


if __name__ == '__main__':
    raise SystemExit(main(native_exit=True))
