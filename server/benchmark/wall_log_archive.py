"""Compare only the log view using a fixed, abbreviated history from a saved wall trial.
Run via the dedicated benchmark-runner. Never execute saved code or model decisions.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import time

from benchmark.run import ACTION_SETS, bind_fixture, inference_server_info, load_tasks
from benchmark.play_pairs import events, read
from benchmark.wall_log_probe import WallLogProbe


def history(path, task, skill):
    from world_facts import skill_fact

    rows = list(events(path))
    decisions = [e['do'].copy() for e in rows if e['kind'] == 'decision']
    if [d['kind'] for d in decisions[:2]] != ['write_skill', 'skill']:
        raise ValueError('Expected creation and immediate invocation')
    written, = [e for e in rows if e['kind'] == 'skill_written']
    called, = [e for e in rows if e['kind'] == 'skill']
    if not (written['version'] == called['version'] == skill['version']
            and written['ok'] and skill['ok'] and called['run_id'] == skill['run_id']):
        raise ValueError('Unverified skill version')
    turns, = [e['turns'] for e in rows if e['kind'] == 'loop_cutoff']
    spoken = {e['event']['t']: e['event']['text'] for e in rows if e['kind'] == 'agent_event'
              and e['event'].get('role') == 'assistant' and e['event']['kind'] == 'item'}
    replies = [spoken[t['say']] if 'say' in t else '' for t in turns[:2]]
    decisions[1]['args'] = json.dumps(decisions[1]['args'], ensure_ascii=False)

    def answer(i):
        return dict(role='assistant', content=json.dumps(
            dict(do=decisions[i], say=replies[i]), ensure_ascii=False))

    return [dict(role='user', content=task['prompt']), answer(0),
            dict(role='user', content=json.dumps(dict(skill_written=written['name'], ok=True))),
            answer(1), dict(role='user', content='SYSTEM: ' + skill_fact(skill))]


async def main(roots, short_first):
    import models
    import world_loop
    import world_workspace
    from persona import load_persona

    if os.getenv('CIEL_LOCAL_LLM_URL') != 'http://127.0.0.1:8094/v1' or not models.is_local(world_loop.ROLE):
        raise RuntimeError('Shared local inference only')
    info = inference_server_info()
    if info.get('mode') != 'gpu' or not info['ready']:
        raise RuntimeError('GPU not ready')
    world = world_loop.WorldClient('http://127.0.0.1:8776', craft_items=True)
    try:
        if not await world.join(ACTION_SETS['assisted-items']):
            raise RuntimeError('Dedicated world busy')
        docs = await world.docs()
        actions = await world.actions()
        predicates, check_args = world.predicates, world.check_args
    finally:
        try:
            await world.leave()
        finally:
            await world.close()
    persona = load_persona()
    instructions = '\n\n'.join([persona.instructions, persona.world_loop_instructions, persona.reply_frame])
    features = dict(skills=True, workspace=True, checks=True, full=True, edits=False, write_only=True)
    system = world_loop.world_instructions(instructions, features).replace('{docs}', docs)
    system = system.replace('{workspace}', world_workspace.render(world_workspace.Workbook(available=True)))
    client = models.client_for(world_loop.ROLE, models.create_client(world_loop.ROLE))
    task, = [t for t in load_tasks() if t['id'] == 'lab_transfer_wall_six']
    deadline = time.monotonic() + 600
    for root in roots:
        report = read(root / 'report.json')
        if report['manifest']['completion'] != 'complete' or report['manifest']['inference_server'] != info:
            raise ValueError('Incomplete report or different inference configuration')
        for trial in report['trials']:
            if trial['task'] != task['id'] or not trial['objective_achieved']:
                continue
            path = root / f"{task['id']}-s{trial['seed']}-r{trial['repeat']}" / 'trace.jsonl'
            saved = [e['event'] for e in events(path) if e['kind'] == 'world_event'
                     and e['event']['kind'] == 'skill_done' and 'log_view' in e['event']]
            if not saved:
                continue
            skill, = saved
            messages = [dict(role='system', content=system), *history(path, bind_fixture(task, trial['fixture']), skill)]
            schema = world_loop.make_schema(actions, [skill['skill']], True, predicates, check_args=check_args)
            request = models.options(world_loop.ROLE, model=models.model(world_loop.ROLE), messages=messages,
                                     response_format=world_loop.response_format(schema), max_tokens=4000,
                                     temperature=0.2, stream=True, stream_options={'include_usage': True})
            probe = WallLogProbe()
            probe.capture(client, request, skill, schema)
            result = await probe.run(deadline, short_first=short_first)
            print(json.dumps(dict(run=root.name, seed=trial['seed'], version=skill['version'], **result)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--short-first', action='store_true')
    parser.add_argument('roots', type=Path, nargs='+')
    args = parser.parse_args()
    asyncio.run(main(args.roots, args.short_first))
