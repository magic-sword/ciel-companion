"""Self-play and fixed workspaces for the judgement loop (redesign stage 4).

- `place_workspace`: before a trial, the body's workspace (data/observations/workspace) becomes a copy of a saved
  snapshot (data/workspaces/<name>), or empty. With scope 'game' the world folders are left out, as if the body
  had moved to another world. Every trial starts from the same copy, so trials do not learn from each other.
- `run_play`: the loop plays by itself until the play time is over. By default each round starts on a freshly built arena of the
  play task (modes ["play"]), layout seed + round, like a new day; the arena is small and its trees run out within a
  round. After each round it reflects. The workspace it wrote is saved as a new snapshot.
"""
import asyncio
from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import time

from .play_variants import diagnostics, play_cue

DATA = Path(__file__).parent / 'data'
LIVE = DATA / 'observations' / 'workspace'
SNAPSHOTS = DATA / 'workspaces'
PLAY_STEPS = 12   # decisions in one round of play before it reflects and starts again from the workspace
# Action sets the loop may use (--actions). basic leaves out the body's planners and builders, which already solve
# most tasks on their own; without them, written skills have room to matter.
ACTION_SETS = {'all': [], 'basic': ['obtainItem', 'chooseOption', 'getCraftingPlan', 'buildFarm', 'sowFarmland',
                                    'buildHouse', 'buildStructure', 'checkBlueprintLevel', 'checkBlueprint',
                                    'getBlueprint', 'getBlueprintLevel']}

# Keep the recipe plan, including quantities and missing ingredients, but never execute it.
ACTION_SETS['assisted'] = [a for a in ACTION_SETS['basic'] if a != 'getCraftingPlan']
ITEM_ACTION_SETS = {name + '-items': ACTION_SETS[name] for name in ('basic', 'assisted')}
ACTION_SETS.update(ITEM_ACTION_SETS)


def digest(root: Path, *, game_only=False) -> str | None:
    if not root.exists():
        return None
    h = hashlib.sha256()
    for p in sorted(x for x in root.rglob('*') if x.is_file()):
        relative = p.relative_to(root)
        if game_only and 'worlds' in relative.parts:
            continue
        h.update(relative.as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def place_workspace(name: str, scope: str = 'all', *, live: Path = LIVE, snapshots: Path = SNAPSHOTS,
                    study_knowledge: str | None = None, study_edit=None) -> dict:
    if study_knowledge and (name != 'empty' or scope != 'game'):
        raise ValueError('Study knowledge needs an empty game workspace')
    if scope not in ('all', 'game', 'game-no-skills'):
        raise ValueError('Workspace scope is all or game')
    if live.exists():
        shutil.rmtree(live)
    live.mkdir(parents=True)
    if name != 'empty':
        source = snapshots / name
        if not source.is_dir():
            raise ValueError(f'No saved workspace {name}')
        ignore = None
        if scope == 'game':
            ignore = shutil.ignore_patterns('worlds')
        elif scope == 'game-no-skills':
            ignore = shutil.ignore_patterns('worlds', 'skills', '.skill-history')
        shutil.copytree(source, live, dirs_exist_ok=True, ignore=ignore)
    if study_knowledge:
        game = live / 'minecraft'
        game.mkdir()
        (game / 'KNOWLEDGE.md').write_bytes(study_knowledge.encode('utf8'))
    revision = study_edit(live) if study_edit else None
    # The runner is root; the body that writes the workspace is not.
    for p in [live, *live.rglob('*')]:
        p.chmod(0o777 if p.is_dir() else 0o666)
    return {'name': name, 'scope': scope, 'sha256': digest(live),
            **({'study_edit': revision} if revision else {}),
            **({'study_knowledge': True} if study_knowledge else {})}


def save_workspace(name: str, *, live: Path = LIVE, snapshots: Path = SNAPSHOTS) -> dict:
    target = snapshots / name
    if target.exists():
        raise ValueError(f'Saved workspace {name} already exists')
    shutil.copytree(live, target)
    return {'name': name, 'sha256': digest(target), 'game_sha256': digest(target, game_only=True)}


def summary(root: Path) -> dict:
    """Counts of what the workspace holds, for the report (not its text)."""
    import world_workspace as ws
    game = root / 'minecraft'
    knowledge = game / 'KNOWLEDGE.md'
    items = ws.parse_knowledge(knowledge.read_text(encoding='utf-8')) if knowledge.exists() else []
    tags = {}
    for i in items:
        tags[i.tag] = tags.get(i.tag, 0) + 1
    places = 0
    for f in (game / 'worlds').glob('*/places.json') if (game / 'worlds').exists() else []:
        places += len(json.loads(f.read_text(encoding='utf-8')))
    return {'knowledge': len(items), 'tags': tags, 'skills': len(list((game / 'skills').glob('*.js'))) if (game / 'skills').exists() else 0,
            'places': places}


class ActionSummaries:
    """Keep recent direct results locally. Export only IDs visible at inference start."""

    def __init__(self, render=None):
        self.recent = deque(maxlen=40)
        self.render = render

    def remember(self, event):
        if (event.get('kind') != 'action_done' or event.get('in_skill')
                or type(event.get('action_id')) is not int):
            return
        text = self.render(event) if self.render else event.get('summary')
        if isinstance(text, str) and text.strip():
            self.recent.append((event['action_id'], text))

    def visible(self, loop):
        if not isinstance(getattr(loop, 'history', None), list):
            return None
        observations = [m['content'] for m in loop.history if m['role'] == 'user']
        return [key for key, text in self.recent if any(text in message for message in observations)]


class PlayDriver:
    """The loop with learning on, playing by itself. Counts decisions and reflections."""

    def __init__(self, world_url, trace, exclude=(), *, omit_examples=False, style='baseline', single_wait=False, diagnostics=None, craft_items=False):
        self.diagnostics = diagnostics
        self.single_wait = single_wait
        self.craft_items = craft_items
        self.style = style
        self.omit_examples = omit_examples
        self.url, self.trace = world_url, trace
        self.exclude = list(exclude)
        self.loop = None
        self.decisions = self.reflections = 0
        self.memories = []
        self.action_summaries = ActionSummaries()

    def record(self, kind, **data):
        if kind == 'world_event':
            self.action_summaries.remember(data.get('event') or {})
        if kind == 'model_request' and data.get('purpose') != 'reflect':
            self.decisions += 1
            visible = self.action_summaries.visible(self.loop)
            if visible is not None:
                data['history_messages'] = len(self.loop.history)
                data['action_summaries'] = visible
            # Inspect only the operation types submitted for this decision.
            fmt = getattr(self.loop, 'format', None) or {}
            schema = fmt.get('json_schema', {}).get('schema', {})
            choices = schema.get('properties', {}).get('do', {}).get('anyOf')
            variants = [c.get('properties', {}).get('kind', {}).get('enum') for c in choices or []]
            if variants and all(variants):
                kinds = {k for variant in variants for k in variant}
                data.update(can_write_skill='write_skill' in kinds, can_run_skill='skill' in kinds)
        if kind == 'reflect':
            self.reflections += 1
        self.trace(kind, **data)

    async def open(self):
        import models
        import world_loop
        from persona import load_persona
        if not models.is_local(world_loop.ROLE):
            raise RuntimeError('Play requires the shared local model')
        persona = load_persona()
        instructions = '\n\n'.join([persona.instructions, persona.world_loop_instructions, persona.reply_frame])
        client = world_loop.WorldClient(self.url, craft_items=self.craft_items, exclude_direct=['wait'] if self.single_wait else [],
                                        diagnostics=self.diagnostics)
        self.loop = world_loop.WorldLoop(client, instructions, trace=self.record, learn=True,
                                         play_style=self.style, play_instructions=persona.world_autonomy,
                                         reflect_note=persona.world_reflect_note,
                                         play_note=play_cue(persona.world_play_note, self.omit_examples),
                                         on_memory=self.memories.append, exclude=self.exclude)
        for _ in range(20):
            try:
                await self.loop.open()
                if self.single_wait and any(a['name'] == 'wait' for a in self.loop.actions):
                    raise RuntimeError('World still exposes body wait')
                await self.loop.prepare()
                return
            except RuntimeError as exc:
                if str(exc) != 'world_busy':
                    raise
                await asyncio.sleep(0.5)
        raise RuntimeError('World API stayed busy')

    async def close(self):
        if self.loop:
            await self.loop.close()


async def run_play(args, task, world, trace, directory, manifest, *, clock=time.monotonic):
    """One play session. Returns the report rows (one per round)."""
    from openai import APITimeoutError
    items = task.get('milestones', [])
    fixture = await asyncio.to_thread(world.reset, task, args.seed[0])
    initial = await asyncio.to_thread(world.snapshot, items)
    trace('fixture', fixture=fixture, initial=initial)
    keep = getattr(args, 'keep_arena', False)
    omit = getattr(args, 'no_play_examples', False)
    style = getattr(args, 'play_style', 'baseline')
    single_wait = getattr(args, 'single_wait', False)
    diagnostic, = diagnostics(args) or [None]
    driver = PlayDriver(args.world_url, trace, ACTION_SETS[getattr(args, 'actions', 'all')],
                        omit_examples=omit, style=style, single_wait=single_wait, diagnostics=diagnostic,
                        craft_items=getattr(args, 'actions', 'all') in ITEM_ACTION_SETS)
    repeat_layout = getattr(args, 'repeat_layout', False)
    carry_history = getattr(args, 'carry_history', False)
    carry_actions = keep and style != 'baseline'
    manifest['play_conditions'] = {'keep_arena': keep, 'repeat_layout': repeat_layout, 'seconds': args.play_seconds,
                                   'carry_actions': carry_actions, 'carry_history': carry_history, 'omit_examples': omit, 'steps': PLAY_STEPS, 'style': style,
                                   'single_wait': single_wait, 'trace_pickups': diagnostic == 'pickup'}
    if diagnostic in ('materials', 'materials-recent'):
        manifest['play_conditions']['show_materials'] = True
    if diagnostic == 'materials-recent':
        manifest['play_conditions']['recent_materials'] = True
    marker = LIVE.parent / "view-until"
    recording = getattr(args, "record_view", False)
    finals = []
    rounds = []
    previous_timeout = False
    carry_next = False
    try:
        await driver.open()
        cue = driver.loop.play_note
        if style != 'baseline':
            cue += '\n' + driver.loop.policy.note
        manifest['play_conditions']['cue_sha256'] = hashlib.sha256(cue.encode()).hexdigest()
        trace.phase = 'execution'
        trace.started_at = time.time()
        started = clock()
        end = started + args.play_seconds
        if recording:
            until = int((trace.started_at + args.play_seconds) * 1000)
            manifest['view'] = {'folder': f'view-{until}', 'start': trace.started_at, 'interval_ms': 1000}
            marker.write_text(str(until), encoding='ascii')
            trace('view_start', **manifest['view'])
        while clock() < end - 5:
            if rounds:
                finals.append(await asyncio.to_thread(world.snapshot, items))
                # A step limit bounds the conversation history, not a long-running operation.
                if carry_next:
                    trace('round_carry', action_id=driver.loop.running,
                          run_id=driver.loop.running_skill[0] if driver.loop.running_skill else None)
                else:
                    action = driver.loop.running
                    skill = driver.loop.running_skill
                    status, result = await driver.loop.world.stop()
                    if status != 200 or not isinstance(result, dict) or not result.get('stopped') or result.get('blocked'):
                        raise RuntimeError('Could not confirm stop at play round boundary')
                    trace('round_stop', action_id=action, run_id=skill[0] if skill else None)
                if keep:
                    trace('arena_retained', round=len(rounds) + 1, state=finals[-1])
                else:
                    reset_start = clock()
                    seed = args.seed[0] if repeat_layout else args.seed[0] + len(rounds)
                    fixture = await asyncio.to_thread(world.reset, task, seed)
                    trace('fixture', fixture=fixture, round=len(rounds) + 1,
                          reset_seconds=round(clock() - reset_start, 3))
                    if clock() >= end:
                        break
            before = driver.decisions
            outcome = 'time'
            missed = []
            try:
                async with asyncio.timeout(end - clock()):
                    outcome = await driver.loop.play(max_steps=PLAY_STEPS)
            except APITimeoutError:
                if not task.get('id', '').startswith('lab_') or previous_timeout:
                    raise
                outcome = 'model_timeout'
                missed.append('play')
                trace('play_model_timeout')
            except TimeoutError:
                pass
            applied = None
            carry_next = False
            try:
                retain = carry_history and outcome == 'step_budget'
                applied = await asyncio.wait_for(driver.loop.reflect(
                    reserve_decisions=PLAY_STEPS if retain else 0, carry_notes=keep and retain), 240)
                carry_next = (carry_actions and outcome == 'step_budget'
                              and (driver.loop.running is not None or driver.loop.running_skill is not None))
            except APITimeoutError:
                if not task.get('id', '').startswith('lab_') or previous_timeout or missed:
                    raise
                missed.append('reflect')
                trace('reflect_model_timeout')
            except TimeoutError:
                trace('reflect_timeout')
            previous_timeout = bool(missed)
            rounds.append({'round': len(rounds) + 1, 'outcome': outcome, 'decisions': driver.decisions - before,
                           'seconds': round(clock() - started, 1), 'model_timeouts': missed,
                           'reflection': None if applied is None else {
                               k: getattr(applied, k) for k in ('added', 'changed', 'downgraded', 'places', 'conflicts')}})
            print('play round', len(rounds), outcome, rounds[-1]['decisions'], flush=True)
        elapsed = clock() - started
    finally:
        if recording:
            marker.unlink(missing_ok=True)
        trace.phase = 'cleanup'
        await asyncio.wait_for(driver.close(), 10)
    final = await asyncio.to_thread(world.snapshot, items)
    if task.get('workshop'):
        final['placement_checks'] = await asyncio.to_thread(world.check_placements, trace.execution())
    if len(finals) < len(rounds):
        finals.append(final)
    manifest.update(play={
        'seconds': round(elapsed, 1), 'rounds': len(rounds), 'decisions': driver.decisions,
        'decisions_per_hour': round(driver.decisions * 3600 / max(elapsed, 1), 1),
        'reflections': driver.reflections,
        'downgraded_verified': sum((r['reflection'] or {}).get('downgraded', 0) for r in rounds),
        'memories': len(driver.memories), 'initial': initial, 'final': final, 'rounds_detail': rounds,
        'round_inventories': [f['inventory'] for f in finals],
        **({'round_positions': [f['position'] for f in finals]} if task.get('id') == 'lab_deep_valley' else {}),
        **({'round_workshops': [f['workshop'] for f in finals]} if task.get('workshop') else {}),
        'workspace': summary(LIVE)})
    (directory / 'memories.json').write_text(json.dumps(driver.memories, ensure_ascii=False, indent=1), encoding='utf-8')
    return rounds
