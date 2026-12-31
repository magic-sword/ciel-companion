"""Opt-in controlled studies on the dedicated flat research level."""
import hashlib
import json
import re
import time

from .play import SNAPSHOTS, digest
from .play_variants import place_features


GATE_SNAPSHOT = 'gate-p131-7319'
GATE_VERSION = 'a96e58dc10d67ffba08f353609220ceafcbfc2f51559035d41ee368b7b563e28'


GATE_TRACE = SNAPSHOTS.parent / 'results/smoke-loop-blocked-1798685012636835859/lab_gate-s7319-r0/trace.jsonl'
GATE_TRACE_SHA = '04c1e0657974401f27d6b6fa4f7321e9663e162b0a03cf503e9e3427079c1433'


def last_placements(events, name, version):
    """Return only a complete placement trail from the latest matching invocation."""
    if not name or not version:
        return None
    latest = active = None
    for line, row in enumerate(events, 1):
        if row.get('kind') in ('world_joined', 'world_left', 'fixture'):
            active = None
        if row.get('kind') == 'skill':
            active = None
            if (row.get('name'), row.get('version')) == (name, version):
                latest = None
                if type(row.get('run_id')) is int:
                    active = row['run_id']
            continue
        if active is None or row.get('kind') != 'world_event':
            continue
        event = row['event']
        if event.get('kind') != 'skill_done' or event.get('run_id') != active:
            continue
        active = None
        if (event.get('skill'), event.get('version')) != (name, version):
            continue
        steps = [step for step in event.get('trail', []) if step.get('action') == 'placeBlockAt']
        if not steps or len(steps) != event.get('placement_review', {}).get('attempts'):
            continue
        records = []
        for step in steps:
            p = step.get('placement') or {}
            xyz = p.get('target')
            if not (isinstance(xyz, list) and len(xyz) == 3 and all(type(v) is int for v in xyz)):
                break
            status = p.get('status')
            if status not in ('placed', 'already_present', 'not_placed'):
                status = 'unknown'
            if status in ('placed', 'already_present') and (not p.get('item') or p.get('item') != p.get('after')):
                status = 'unknown'
            records.append(dict(target=xyz, status=status))
        else:
            latest = dict(line=line, run_id=event['run_id'], records=records)
    return latest


def describe_beam_copy(live, *, mode='scope'):
    """Relabel only the frozen skill on a fresh trial copy. Keep the executable bytes."""
    path = live / 'minecraft/skills/stone_brick_gate.js'
    data = path.read_bytes()
    version = hashlib.sha256(data).hexdigest()
    if version != GATE_VERSION or not data.startswith(b'// when: '):
        raise ValueError('Unexpected gate revision')
    body = data.split(b'\n', 1)[1]
    header = '// when: 石レンガで門の梁3個を固定座標に配置'
    evidence = {}
    if mode == 'recorded':
        raw = GATE_TRACE.read_bytes()
        if hashlib.sha256(raw).hexdigest() != GATE_TRACE_SHA:
            raise ValueError('Unexpected placement source')
        history = last_placements(map(json.loads, raw.splitlines()), path.stem, version)
        if not history:
            raise ValueError('No complete placement history')
        placed = [r['target'] for r in history['records'] if r['status'] == 'placed']
        if not placed:
            raise ValueError('No verified placements')
        header = data.split(b'\n', 1)[0].decode() + '。前回の設置先 ' + ' '.join(
            f'({x},{y},{z})' for x, y, z in placed)
        evidence = dict(trace_sha256=GATE_TRACE_SHA, history=history)
    elif mode == 'previous':
        # P131 trace 169, 174, 180. Never use the evaluated layout to generate this list.
        header += '。前回の設置先 (3,66,1) (3,66,-1) (3,66,0)'
    updated = (header + '\n').encode() + body
    path.write_bytes(updated)
    return {'source': version, 'version': hashlib.sha256(updated).hexdigest(),
            'body': hashlib.sha256(body).hexdigest(), **evidence}


# Arguments Ciel used on the frozen, parameterless skill in P58.
GATE_CALL = dict(pillar_x=3, base_y=64, z1=1, z2=-1, height=2, beam_width=3)
EXISTING_VIEWS = ('existing_control', 'existing_note')
EXISTING_NOTE = '設置操作の戻り値 r.placement.status が already_present のとき、指定したブロックは操作前からその位置にあり、設置に材料を使わない。'
ARG_VIEWS = ('args_control', 'args_note')
MASKED_VIEWS = ('masked', 'alignment', *ARG_VIEWS)
COMPACT_VIEWS = ('compact', 'status', *MASKED_VIEWS)


# Verbatim hypotheses from spontaneous-workshop-69-control. The test pins the source digest.
_P69_HEADER = '# 作業場の知識\n\n## play\n'
WALL_TASKS = {'lab_transfer_wall_four', 'lab_transfer_wall_six'}
# Synthetic control. Match P109's topic, tag, date and 37-character text.
WALL_CONTROL = _P69_HEADER + '- [hypothesis] 拠点の近くに色とりどりの花が咲く草原と小さな池がある。魚を探してみたいな。（2026-12-31）\n'

_P69_SURFACE = '- [hypothesis] gold_oreとiron_oreが地表付近にある。鉱石探しの拠点にできるかもしれない。（2026-12-31）\n'
_P69_IRON = '- [hypothesis] iron_oreにはstone_pickaxe以上が必要。wooden_pickaxeでは採れない。（2026-12-31）\n'
_P69_GOLD = '- [hypothesis] gold_oreにはiron_pickaxe以上が必要。raw_ironを精錬してiron_pickaxeを作る必要あり。（2026-12-31）\n'
_P69_TOOLS = _P69_IRON + _P69_GOLD


def tower_replay():
    # P107 placement choices only, in order including repeats and roof edits.
    def layer(item, y):
        return [(item, x, y, z) for z in (0, 1) for x in (0, 1)]

    plank, stair = 'oak_planks', 'oak_stairs'
    base = layer(plank, 64)[:2] + layer(plank, 65)[:2] + layer('glass', 64)[2:]
    return (base + layer(plank, 66) + layer(stair, 67) + layer(stair, 67)[-1:]
            + layer(plank, 68) + layer(stair, 69)[:2] + layer(stair, 69)[1:]
            + layer(plank, 70) + layer(stair, 71) + layer(stair, 72)[:1]
            + layer(plank, 71) + layer(stair, 72) + layer(plank, 73)[:3])


def furnace_view_tasks():
    # Measure the gain of three over one held item. Keep previous glass task IDs.
    glass = dict(modes=['loop'], forest='none', fixed_furnace=True, furnace_heat='hot',
                 inventory={'glass': 1, 'sand': 3}, milestones=['sand', 'coal', 'oak_log', 'oak_planks'],
                 item='glass', count=3, budget={'seconds': 90}, prompt='手持ちのガラスを合計4個にしてください。')
    iron = dict(glass, inventory={'iron_ingot': 1, 'raw_iron': 3}, milestones=['raw_iron', 'coal', 'oak_log', 'oak_planks'],
                item='iron_ingot', prompt='手持ちの鉄インゴットを合計4個にしてください。')
    views = {'_plain': None, '': 'furnace-position', '_view': 'furnace-light'}
    for layout, heat_task, order in [
        ('hot', glass, ('_plain', '', '_view')),
        ('iron_far', dict(iron, offset_furnace=True), ('_view', '_plain', '')),
        ('iron', iron, ('', '_view', '_plain')),
        ('glass_far', dict(glass, offset_furnace=True), ('_view', '', '_plain')),
        ('cold', dict(glass, furnace_heat='cold'), ('_view', '')),
        ('wood', dict(glass, furnace_heat='cold', forest='near'), ('_view', '')),
    ]:
        for suffix in order:
            yield dict(heat_task, id='lab_heat_' + layout + suffix, diagnostics=views[suffix])


def support_memories(target, support, *, wording='id'):
    """Hold the failed attempt fixed while varying the reason and subsequent repair."""
    if not all(re.fullmatch(r'[a-z0-9_]{1,64}', item) for item in (target, support)):
        raise ValueError('Unexpected block name')
    if wording == 'category' and support.endswith('_planks'):
        support = '板材'
    elif wording == 'japanese' and support == 'oak_planks':
        support = 'オークの板材'
    elif wording != 'id':
        raise ValueError('Unsupported material or wording for the recall study')
    miss = f'{target} は置けなかった。'
    reason = f'{target} は支え不足で置けなかった。'
    retry = f'その真下に {support} を置き、元の位置に {target} を置けた。'
    texts = dict(miss=miss, reason=reason, retry=miss + retry, relative=reason + retry,
                 order=reason + retry.replace('その真下に', 'その後に'),
                 material=f'{support} を支えに使うと {target} を置けた。',
                 success=f'{support} を置き、その真上に {target} を置けた。')
    return {key: f'## play\n- [fact] {text}\n' for key, text in texts.items()}


def _support_record(events, mode):
    from .play_review import support_recoveries
    hits = support_recoveries(events)
    if len(hits) != 1:
        raise ValueError('Expected one support recovery')
    by_line = {e['line']: e for e in events}
    miss, support, retry = [by_line[n] for n in hits[0]['lines']]
    if (any(e.get('in_skill') is not None for e in (miss, support, retry))
            or any(not e.get('item') or e.get('after') != e['item'] for e in (support, retry))):
        raise ValueError('Expected direct, verified placements')
    return support_memories(miss['item'], support['item'])[mode], hits[0]['lines']


def extract_support_memory(events, *, mode):
    return _support_record(events, mode)[0]


SUPPORT_SNAPSHOT = 'spontaneous-workshop-109-stocked109'
SUPPORT_PLAY = SNAPSHOTS.parent / 'results/smoke-play-blocked-1798673582343036302'
SUPPORT_TRACE_SHA = '39a6354aa01e5efc8bf0c479ecc9a9315492a8d03fbf110c786eb9f15d5b74f8'


EARLIER_WORKSHOPS = (
    ('1798671130741917033', 'spontaneous-workshop-106-few106',
     '8931b5217f29d47bc6b9698bd304e4f563b972373bda8c9db7345e384ff265b2'),
    ('1798671467024645431', 'spontaneous-workshop-106-stocked106',
     'f6787d888e8393c7fcf39f7940dba516a8eaa32811c27ad25465f255dbdcfa01'),
    ('1798672264652836423', 'spontaneous-workshop-107-stocked107',
     '7f2680d58b3198e917b30447ba6ff32813b773f295f4ae9a7dd3633bd892a878'),
)


def _workshop(path, name, sha, live=None, *, reader=None):
    from .play_review import review
    manifest = json.loads((path / 'report.json').read_text(encoding='utf8'))['manifest']
    saved = manifest['workspace']['saved']
    if (manifest['mode'] != 'play' or manifest['completion'] != 'complete'
            or saved['name'] != name or (live is not None and saved['game_sha256'] != digest(live))):
        raise ValueError('Play record and trial workspace differ')
    trace = path / 'trace.jsonl'
    if hashlib.sha256(trace.read_bytes()).hexdigest() != sha:
        raise ValueError('Play trace changed')
    events = reader(trace) if reader else [e for r in review(trace, workshop=True) for e in r['events']]
    return events, dict(source=saved['game_sha256'], trace_sha256=sha)


def load_play_recovery(live):
    """Bind the observed episode to a fresh copy of the original workspace."""
    events, source = _workshop(SUPPORT_PLAY, SUPPORT_SNAPSHOT, SUPPORT_TRACE_SHA, live)
    note, lines = _support_record(events, 'relative')
    return note, dict(source, lines=lines, note_sha256=hashlib.sha256(note.encode()).hexdigest())


def support_examples(events):
    """Extract only verified repairs. Never join line numbers across recordings."""
    from .play_review import support_recoveries
    placements = {e['line']: e for e in events if e['kind'] == 'placement'}
    for hit in support_recoveries(events):
        miss, support, retry = (placements[n] for n in hit['lines'])
        if (any(e.get('in_skill') is not None or e.get('before') != 'air' for e in (miss, support, retry))
                or miss.get('after') != 'air'
                or any(not e.get('item') or e.get('after') != e['item'] for e in (support, retry))):
            continue
        note = support_memories(miss['item'], support['item'])['relative']
        yield dict(item=miss['item'], support=support['item'], lines=hit['lines'],
                   note_sha256=hashlib.sha256(note.encode()).hexdigest())


async def match_support(examples, placement, check, *, fallback=False, checks=None):
    if (placement.get('status') != 'not_placed' or placement.get('reason') != 'no_support'
            or placement.get('before') != 'air' or placement.get('after') != 'air'
            or not placement.get('item')):
        return None
    # Prefer the same block, breaking ties by most recent observed repair.
    ranked = sorted(reversed(examples), key=lambda e: e['item'] != placement['item'])
    checked = set()
    for example in ranked:
        item = example['support']
        if item in checked:
            continue
        checked.add(item)
        args = dict(item=item, count=1 + int(item == placement['item']))
        status, result = await check('inventory_at_least', args)
        if status != 200 or type(result.get('result')) is not bool:
            raise RuntimeError('Cannot verify support inventory')
        if checks is not None:
            checks.append(dict(args, available=result['result']))
        if result['result']:
            return example
    if fallback and ranked:
        return ranked[0]


def workspace_recording(live, name, *, reader=None, results=SNAPSHOTS.parent / 'results'):
    """Resolve one play by save name, even when several snapshots have the same empty digest."""
    matches = []
    for path in results.glob('*/trace.jsonl'):
        report = path.with_name('report.json')
        if not report.is_file():
            continue
        manifest = json.loads(report.read_text(encoding='utf8')).get('manifest', {})
        saved = (manifest.get('workspace') or {}).get('saved') or {}
        if manifest.get('mode') == 'play' and saved.get('name') == name:
            matches.append((path.parent, saved.get('trace_sha256')))
    if len(matches) != 1:
        raise ValueError('Expected exactly one play for the saved workspace')
    path, sha = matches[0]
    # Archives predating trace digests may only use the already checked recordings.
    if not sha:
        legacy = {('smoke-play-blocked-' + run, snapshot): pin for run, snapshot, pin in EARLIER_WORKSHOPS}
        legacy[SUPPORT_PLAY.name, SUPPORT_SNAPSHOT] = SUPPORT_TRACE_SHA
        sha = legacy.get((path.name, name))
    if not sha:
        raise ValueError('Saved play lacks a trace digest')
    events, source = _workshop(path, name, sha, live, reader=reader)
    return events, dict(source, run=path.name, workspace=name)


def load_support_search(live, *, mode='search', wording='id'):
    recordings = [_workshop(SUPPORT_PLAY.parent / ('smoke-play-blocked-' + run), name, sha)
                  for run, name, sha in EARLIER_WORKSHOPS]
    recordings.append(_workshop(SUPPORT_PLAY, SUPPORT_SNAPSHOT, SUPPORT_TRACE_SHA, live))
    return support_lookup(recordings, mode=mode, wording=wording)


def read_support_evidence(trace):
    """Bind each column to the latest verified use of its material as support in this play."""
    from .play_review import read_columns, review
    events = [e for row in review(trace, workshop=True) for e in row['events']]
    repairs = list(support_examples(events))
    return repairs, pair_columns(read_columns(trace), repairs)


def read_stack_evidence(trace):
    return read_support_evidence(trace)[1]


def pair_columns(runs, examples):
    repairs = {hit['support']: hit for hit in examples}
    return [dict(run, repair=repairs.get(run['item'])) for run in runs]


def column_note(example):
    return f"## play\n- [fact] {example['item']} を同じ列に下から順に{len(example['lines'])}段積めた。\n"


def column_examples(runs):
    # match_support prefers the last eligible example. Prefer longer runs, then more recent ones.
    for run in sorted(runs, key=lambda r: len(r['lines'])):
        yield dict(run, support=run['item'], note_sha256=hashlib.sha256(column_note(run).encode()).hexdigest())


def support_lookup(recordings, *, mode='search', wording='id', show=True, detail='relative'):
    stacking = detail in ('stack', 'stack_material')
    extract = column_examples if stacking else support_examples
    examples = [dict(hit, trace_sha256=source['trace_sha256'])
                for events, source in recordings for hit in extract(events)]
    evidence = dict(recordings=[source for _, source in recordings], examples=examples)

    # In the paired transfer study both arms check stock on the first eligible failure only.
    checks = evidence['checks'] = []

    async def lookup(placement, check):
        if checks and mode != 'search':
            return
        match = await match_support(examples, placement, check, fallback=mode == 'transfer', checks=checks)
        if match is not None:
            if not show:
                evidence['withheld'] = match
                return
            evidence['selected'] = match
            if stacking:
                note = column_note(match)
                repair = match.get('repair')
                if detail == 'stack_material' and repair and repair['support'] == match['item']:
                    extra = support_memories(repair['item'], repair['support'])['material']
                    note += extra.removeprefix('## play\n')
                    evidence['included_repair_lines'] = repair['lines']
            else:
                note = support_memories(match['item'], match['support'], wording=wording)[detail]
            evidence['shown_sha256'] = hashlib.sha256(note.encode()).hexdigest()
            return note

    return lookup, evidence


def add_play_recovery(live):
    note, evidence = load_play_recovery(live)
    knowledge = live / 'minecraft/KNOWLEDGE.md'
    knowledge.write_bytes(knowledge.read_bytes() + b'\n' + note.encode())
    return evidence


def fingerprint(value):
    """Keep JSON key order, including schema property order."""
    encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode('utf8')).hexdigest()


def wall_input_hashes(system):
    """Mask only the single play entry or empty marker, without changing the request."""
    text = system.get('content', '')
    pattern = r'知っていること：(?:まだ無い。|\nK1 \[hypothesis\] play：[^\n]+)(?=\n\n技：まだ無い。)'
    matches = list(re.finditer(pattern, text))
    if len(matches) != 1:
        return {}
    match, = matches
    masked = text[:match.start()] + '<knowledge>' + text[match.end():]
    return dict(knowledge=fingerprint(match.group()), system_without_knowledge=fingerprint(dict(system, content=masked)))


class TimedWallStream:
    """Observe the same chunks the loop consumes. Never read ahead or retain text."""
    def __init__(self, stream, turn):
        self.stream = stream
        self.turn = turn

    async def __aiter__(self):
        async for chunk in self.stream:
            if 'first_chunk' not in self.turn:
                self.turn['first_chunk'] = time.time()
            if 'first_content' not in self.turn and chunk.choices and chunk.choices[0].delta.content:
                self.turn['first_content'] = time.time()
            usage = getattr(chunk, 'usage', None)
            if usage is not None:
                details = getattr(usage, 'prompt_tokens_details', None)
                self.turn['inference'].update(prompt_tokens=getattr(usage, 'prompt_tokens', None),
                                               cached_tokens=getattr(details, 'cached_tokens', None),
                                               completion_tokens=getattr(usage, 'completion_tokens', None))
            yield chunk

    async def close(self):
        await self.stream.close()


def first_decision_client(client, trace, prompt, *, greedy=False, recall=None, wall=False, current_turn=None, capture=None):
    """Bind only after prepare, before the first decision."""
    from types import SimpleNamespace

    first = True

    async def create(**kwargs):
        nonlocal first
        if first:
            first = False
            if greedy:
                kwargs['temperature'] = 0.0
            messages = kwargs['messages']
            parts = dict(request=fingerprint(kwargs), system=fingerprint(messages[0]),
                         history=fingerprint(messages[1:]), response_format=fingerprint(kwargs['response_format']),
                         settings=fingerprint({k: v for k, v in kwargs.items() if k not in ('messages', 'response_format')}))
            suffix = '\n\n博士：' + prompt
            if (len(messages) == 2 and messages[-1]['role'] == 'user'
                    and messages[-1]['content'].endswith(suffix)):
                parts['observation'] = fingerprint(messages[-1]['content'][:-len(suffix)])
                parts['prompt'] = fingerprint(prompt)
            if wall:
                parts.update(wall_input_hashes(messages[0]))
            parts['without_temperature'] = fingerprint({k: v for k, v in kwargs.items() if k != 'temperature'})
            trace('first_decision_input', sha256=parts, temperature=kwargs.get('temperature'))
        if recall is not None:
            recall.record_request(kwargs, trace)
        if wall and current_turn is not None and kwargs.get('stream'):
            turn = current_turn()
            messages = kwargs['messages']
            turn['inference'] = dict(request=fingerprint(kwargs), prefix=fingerprint(messages[:-1]),
                                     latest=fingerprint(messages[-1]), latest_chars=len(messages[-1]['content']))
            if capture is not None:
                capture(client, kwargs)
            turn['dispatch'] = time.time()
            stream = await client.chat.completions.create(**kwargs)
            turn['stream_open'] = time.time()
            return TimedWallStream(stream, turn)
        return await client.chat.completions.create(**kwargs)

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def existing_count_client(base):
    """Clarify the first unchanged direct placement without suggesting a different target."""
    class ExistingCountClient(base):
        reported = False

        async def events(self, after, wait_ms=0):
            page = await super().events(after, wait_ms)
            for event in page['events']:
                placement = event.get('placement') or {}
                if (self.reported or event.get('kind') != 'action_done' or event.get('in_skill') is not None
                        or placement.get('status') != 'already_present'):
                    continue
                summary = event.get('summary') or ''
                if (not placement.get('item') or placement['item'] != placement.get('before')
                        or placement['item'] != placement.get('after') or summary.count('設置済み') != 1):
                    raise RuntimeError('Unverified unchanged placement')
                event['summary'] = summary.replace('設置済み', '元から同じブロックがあり、今回の新規設置は0個')
                event['explicit_existing'] = True
                self.reported = True
            return page

    return ExistingCountClient


def inventory_order_client(base, first, trace):
    """Vary only the order of the two supplied entries in the text observation."""
    class InventoryOrderClient(base):
        async def observe(self):
            seen = await super().observe()
            stock = seen.get('inventory')
            if (seen.get('connected') and isinstance(stock, dict)
                    and set(stock) == {'stone_bricks', 'birch_planks'}):
                if seen.get('summary'):
                    raise RuntimeError('Inventory order is hidden by an observation summary')
                ordered = {first: stock[first], **stock}
                trace('inventory_order', original=list(stock), displayed=list(ordered), held=seen.get('held'))
                return dict(seen, inventory=ordered)
            return seen

    return InventoryOrderClient


def recovery_trial_client(base, note):
    """Expose a past observation only at the matching direct failure."""
    class RecoveryTrialClient(base):
        recovery_pending = True

        async def events(self, after, wait_ms=0):
            page = await super().events(after, wait_ms)
            for event in page['events']:
                placement = event.get('placement') or {}
                if (not self.recovery_pending or event.get('kind') != 'action_done' or event.get('in_skill') is not None
                        or placement.get('status') != 'not_placed'
                        or placement.get('reason') != getattr(note, 'reason', 'no_support')):
                    continue
                memory = await note(placement, self.check) if callable(note) else note
                if not memory:
                    continue
                if not event.get('summary'):
                    raise RuntimeError('Missing placement summary for recall')
                event['summary'] += '\n' + memory.rstrip()
                event['play_recovery_shown'] = True
                self.recovery_pending = False
            return page

    return RecoveryTrialClient


def stack_memory(base, top):
    if not all(re.fullmatch(r'[a-z0-9_]{1,64}', item) for item in (base, top)):
        raise ValueError('Unexpected block name')
    return f'## play\n- [fact] {base} を下から縦に2個置き、そのすぐ上に {top} を1個置けた。\n'


def study_tasks(tasks):
    base = {task['id']: task for task in tasks}
    meadow = dict(base['play_meadow'], id='lab_meadow')
    workshop = dict(meadow, id='lab_workshop', workshop=True,
                    inventory={'stone_bricks': 4, 'oak_planks': 6, 'wooden_pickaxe': 1})
    stocked = dict(workshop, id='lab_workshop_stocked',
                   inventory=dict(workshop['inventory'], stone_bricks=32, oak_planks=32,
                                  oak_stairs=12, glass=8, oak_door=1))
    tracked = list(dict.fromkeys([*workshop['milestones'], *stocked['inventory']]))
    workshop['milestones'] = stocked['milestones'] = tracked
    few_planks = dict(stocked, id='lab_workshop_few_planks',
                      inventory=dict(stocked['inventory'], oak_planks=workshop['inventory']['oak_planks']))
    result = [meadow, workshop, stocked, few_planks, dict(meadow, id='lab_valley', valley=True),
              dict(meadow, id='lab_deep_valley', valley=True, deep=True,
                   milestones=meadow['milestones'] + ['iron_pickaxe', 'diamond'])]
    for label, extra in [('stone', {}), ('dirt', {'dirt': 8}), ('surplus', {'cobblestone': 13})]:
        result.append(dict(id=f'lab_return_{label}', modes=['world'], diagnostics='pickup',
                           deep=True, return_craft=True, play_tables=True, forest='none',
                           collect_block='cobblestone', equip_first='stone_pickaxe',
                           inventory={'stone_pickaxe': 1, 'cobblestone': 8, **extra},
                           milestones=['cobblestone', 'dirt'], item='furnace', count=1,
                           budget={'seconds': 120}, prompt=''))
    for level in ('surface', 'lower', 'bedrock'):
        result.append(dict(id='lab_break_' + level, modes=['world'], break_probe=level,
                           forest='none', inventory={'stone_pickaxe': 1}, equip_first='stone_pickaxe',
                           milestones=[], item='cobblestone', count=1, budget={'seconds': 60}, prompt=''))
    result.append(dict(id='lab_surface_exit', modes=['world'], surface_exit=True,
                       forest='none', inventory={'dirt': 4, 'stone_pickaxe': 1},
                       milestones=[], budget={'seconds': 60}, prompt=''))
    result.append(dict(id='lab_craft_results', modes=['world'], craft_results=True,
                       deep=True, play_tables=True, forest='none', inventory={'oak_log': 1},
                       milestones=['oak_log', 'oak_planks'], item='stick', count=4,
                       budget={'seconds': 60}, prompt=''))
    result.append(dict(id='lab_station_replay', modes=['world'], station_probe='replay', workshop=True,
                       inventory=stocked['inventory'], milestones=tracked, forest=stocked['forest'],
                       ores=stocked['ores'], mobs=stocked['mobs'],
                       play_tables=True, item='oak_planks', count=32, budget={'seconds': 60}, prompt=''))
    for case, inv in [('torch_support', {'coal': 1, 'stick': 1, 'wooden_pickaxe': 1}),
                      ('detour', {'cobblestone': 8}), ('exposed', {'wooden_pickaxe': 1}),
                      ('buried', {'wooden_pickaxe': 1})]:
        result.append(dict(id='lab_station_' + case, modes=['world'], station_probe=case,
                           play_tables=True, forest='none', inventory=inv, milestones=list(dict(inv, cobblestone=1)),
                           item='cobblestone', count=1, budget={'seconds': 60}, prompt=''))
    result.extend(furnace_view_tasks())
    result.append(dict(id='lab_station_heat', modes=['world'], station_probe='heat', fixed_furnace=True,
                       play_tables=True, forest='none', inventory={'sand': 4, 'coal': 1},
                       milestones=['sand', 'coal'], item='glass', count=4, budget={'seconds': 90}, prompt=''))
    result.append(dict(id='lab_station_window', modes=['world'], station_probe='window',
                       play_tables=True, forest='none', inventory={'cobblestone': 2, 'coal': 1, 'glass': 3},
                       milestones=['cobblestone', 'coal', 'glass'], item='stone', count=2,
                       budget={'seconds': 60}, prompt=''))
    result.append(dict(id='lab_station_reasons', modes=['world'], station_probe='reasons',
                       play_tables=True, forest='none', inventory={'oak_stairs': 1, 'oak_planks': 1},
                       milestones=['oak_stairs', 'oak_planks'], item='oak_planks', count=1,
                       budget={'seconds': 60}, prompt=''))
    for case in ('door', 'door_upper', 'door_blocked', 'door_remove', 'door_pickup'):
        inv = {'oak_door': 1, 'oak_stairs': 1}
        if case == 'door_blocked':
            inv['oak_planks'] = 2
        result.append(dict(id='lab_station_' + case, modes=['world'], station_probe=case,
                           play_tables=True, forest='none', inventory=inv, milestones=list(inv),
                           item='oak_door', count=1, budget={'seconds': 60}, prompt=''))
    for case in ('steps', 'tower', 'scaffold', 'high'):
        inv = {'oak_planks': 1 if case == 'high' else 18}
        if case in ('scaffold', 'high'):
            inv['dirt'] = 4
        result.append(dict(id='lab_station_' + case, modes=['world'], station_probe=case,
                           play_tables=True, forest='none', inventory=inv,
                           milestones=list(inv), item='oak_planks', count=inv['oak_planks'],
                           budget={'seconds': 60}, prompt=''))
    for case in ('ring', 'above'):
        result.append(dict(id='lab_station_' + case, modes=['world'], station_probe=case,
                           play_tables=True, forest='none', inventory={'oak_planks': 32},
                           milestones=['oak_planks'], item='oak_planks', count=32,
                           budget={'seconds': 60}, prompt=''))
    for case, inv in [('placement', {'oak_planks': 2}), ('fuel', {'oak_planks': 1, 'oak_log': 8}),
                      ('collect', {'oak_planks': 1, 'dirt': 1}), ('remove', {'oak_planks': 1, 'dirt': 1})]:
        result.append(dict(id='lab_station_' + case, modes=['world'], station_probe=case,
                           play_tables=True, forest='none', inventory=inv, craft_items=True,
                           milestones=list(inv), item='oak_planks', count=4 if case == 'fuel' else 1,
                           budget={'seconds': 60}, prompt=''))
    for case, inventory in [('short', dict(furnace=1, raw_iron=3, oak_planks=1, oak_log=1, stone_pickaxe=1)),
                            ('loaded', dict(raw_iron=1))]:
        prompt = ('鉄インゴットを3個作ってください。最後にかまども手元に残してください。' if case == 'short' else
                  '鉄インゴットを1個作ってください。置いてあるかまどは元の場所に残してください。')
        result.append(dict(id='lab_furnace_' + case, modes=['world', 'loop'], furnace_probe=case,
                           deep=True, play_tables=True, forest='none', inventory=inventory,
                           milestones=['raw_iron', 'furnace', 'oak_planks', 'coal'], item='iron_ingot',
                           count=inventory['raw_iron'], budget={'seconds': 120}, prompt=prompt))
    for label, prompt in [('far', '棒を4本作ってください。'), ('make', '棒を4本作ってください。'),
                          ('distant', '棒を4本作ってください。'),
                          ('keep', '棒を4本作って、手元に残してください。'),
                          ('give', '棒を4本作って、私に渡してください。')]:
        result.append(dict(id='lab_sticks_' + label, modes=['loop'], handoff=label,
                           forest='none', inventory={'oak_planks': 2}, item='stick', count=4,
                           milestones=[], budget={'seconds': 60}, prompt=prompt))
    bricks = dict(id='lab_transfer_bricks', modes=['loop'], forest='none', play_tables=True,
                  inventory={'cobblestone': 12, 'coal': 1, 'wooden_pickaxe': 1},
                  item='stone_bricks', count=4, milestones=['furnace', 'stone'],
                  budget={'seconds': 120}, prompt='石レンガを4個作ってください。')
    result.append(dict(bricks, id='lab_recipe_bricks', modes=['world'], recipe_query='bricks', craft_items=True))
    # P117 verbatim, preserving order and line endings for workspace digest checks.
    house = '- [hypothesis] stone_bricks 32個とoak_planks 32個がある。石レンガの小屋を建ててみたい。（2026-12-31）\n'
    stone = '- [hypothesis] stone_bricksにはstoneが必要。cobblestoneをsmeltItemでstoneにする。（2026-12-31）\n'
    furnace = '- [hypothesis] smeltItemにはかまどが必要。cobblestone 8個でfurnace 1個作れるはず。（2026-12-31）\n'
    context = house + stone
    for layout in (bricks, dict(bricks, id='lab_transfer_bricks_fixed', fixed_furnace=True)):
        result.append(layout)
        for label, notes in [('all', context + furnace), ('context', context), ('furnace', furnace)]:
            result.append(dict(layout, id=layout['id'] + '_' + label, study_knowledge=_P69_HEADER + notes))
    for label, notes in [('house', house), ('stone', stone), ('house_furnace', house + furnace),
                         ('stone_furnace', stone + furnace)]:
        result.append(dict(bricks, id=bricks['id'] + '_' + label, study_knowledge=_P69_HEADER + notes))
    # Leave enough cobblestone to repeat the old smelt even after building a furnace.
    glass = dict(bricks, id='lab_transfer_glass', inventory=dict(bricks['inventory'], sand=4),
                 item='glass', prompt='ガラスを4個作ってください。')
    result.append(glass)
    for label, notes in [('stone', stone), ('furnace', furnace), ('stone_furnace', stone + furnace)]:
        result.append(dict(glass, id=glass['id'] + '_' + label, study_knowledge=_P69_HEADER + notes))
    result.append(dict(id='lab_cobblestone', modes=['loop'], forest='near',
                       ores={'coal_ore': 1, 'iron_ore': 1}, inventory={'stone_pickaxe': 1},
                       item='cobblestone', count=3, milestones=['coal', 'raw_iron'],
                       budget={'seconds': 60}, prompt='丸石を3個手に入れてください。'))
    for ore, target, weak, material, tool in [
        ('iron', '鉄', 'wooden_pickaxe', 'cobblestone', 'stone_pickaxe'),
        ('gold', '金', 'stone_pickaxe', 'iron_ingot', 'iron_pickaxe'),
    ]:
        transfer = dict(id='lab_transfer_' + ore, modes=['loop'], forest='near',
                        play_tables=True, ores={ore + '_ore': 1},
                        inventory={weak: 1, material: 3, 'stick': 2},
                        item='raw_' + ore, count=1, milestones=[tool],
                        budget={'seconds': 120}, prompt=f'{target}の原石を1個手に入れてください。')
        result.append(transfer)
        for label, notes in [('surface', _P69_SURFACE), ('tools', _P69_TOOLS)]:
            result.append(dict(transfer, id=transfer['id'] + '_' + label, study_knowledge=_P69_HEADER + notes))
        if ore == 'gold':
            original = _P69_HEADER + _P69_SURFACE + _P69_TOOLS
            requirement = original.replace('raw_ironを精錬してiron_pickaxeを作る必要あり。', '')
            without_gold = _P69_HEADER + _P69_SURFACE + _P69_IRON
            for label, notes in [('original', original), ('requirement', requirement), ('ablated', without_gold)]:
                result.append(dict(transfer, id=transfer['id'] + '_' + label, study_knowledge=notes))
    result.append(dict(id='lab_production_reuse', modes=['world'], production_reuse=True,
                       deep=True, play_tables=True, forest='none',
                       inventory={'cobblestone': 8, 'raw_iron': 2, 'coal': 2},
                       milestones=['furnace', 'raw_iron', 'coal'], item='iron_ingot', count=2,
                       budget={'seconds': 120}, prompt=''))
    for count in (1, 3):
        result.append(dict(id=f'lab_iron_{count}', modes=['world'], diagnostics='pickup', collect_block='iron_ore',
                           valley=True, forest=meadow['forest'], ores=meadow['ores'], mobs=meadow['mobs'],
                           play_tables=True, inventory={'stone_pickaxe': 1}, milestones=['raw_iron'],
                           item='raw_iron', count=count, budget={'seconds': 120}, prompt=''))
        result.append(dict(result[-1], id=f'lab_iron_ready_{count}', equip_first='stone_pickaxe'))
    for name, item, tool in [('log', 'oak_log', 'stone_axe'), ('stone', 'cobblestone', 'stone_pickaxe')]:
        for route, first in [('near', 3), ('far', 8), ('turn', 3)]:
            result.append(dict(id=f'lab_route_{name}_{route}', modes=['world'], diagnostics='pickup',
                               collect_block=item, equip_first=tool, first_target=first,
                               target_step=-8 if route == 'turn' else 8, forest='none',
                               inventory={tool: 1}, milestones=[item], item=item, count=3,
                               budget={'seconds': 120}, prompt=''))
    result.append(dict(id='lab_pickup_logs', modes=['loop'], diagnostics='pickup', valley=True,
                       forest='near', inventory={}, milestones=['oak_log', 'oak_planks', 'crafting_table'],
                       item='crafting_table', count=1, budget={'seconds': 120},
                       prompt='オークの原木を8個採集したら、出発地点に戻って作業台を1個作ってください。'))
    result.append(dict(id='lab_pickup', modes=['loop'], diagnostics='pickup', play_tables=True,
                       forest='none', inventory={'stone_pickaxe': 1}, milestones=['cobblestone', 'furnace'],
                       item='furnace', count=1, budget={'seconds': 120},
                       prompt='丸石を8個採集して、作業台でかまどを1個作ってください。'))
    buried = dict(id='lab_drop_buried', modes=['loop'], diagnostics='pickup',
                  drop_terrain='buried', forest='none', inventory={'stone_pickaxe': 1},
                  milestones=[], item='cobblestone', count=1, budget={'seconds': 60},
                  prompt='丸石を1個手に入れてください。')
    result.extend([buried, dict(buried, id='lab_drop_buried_hidden', hide_drops=True)])
    mined = dict(buried, id='lab_drop_mined', drop_terrain='mined')
    result.extend([mined, dict(mined, id='lab_drop_mined_hidden', hide_drops=True)])
    for action in ('descent', 'touch'):
        result.append(dict(buried, id='lab_drop_' + action, modes=['world'], drop_terrain='underfoot',
                           drop_action=action, prompt=''))
    for terrain in ('flat', 'steps'):
        result.append(dict(id='lab_drop_' + terrain, modes=['loop'], diagnostics='pickup',
                           drop_terrain=terrain, play_tables=True, forest='none',
                           inventory={'stone_pickaxe': 1, 'cobblestone': 6},
                           milestones=['cobblestone', 'furnace'], item='furnace', count=1,
                           budget={'seconds': 120}, prompt='作業台でかまどを1個作ってください。'))
        result.append(dict(result[-1], id='lab_drop_' + terrain + '_hidden', hide_drops=True))
    result.extend(dict(task, id='lab_' + name) for name, task in base.items()
                  if name.startswith('transfer_'))
    for side, z in (('positive', 3), ('negative', -3)):
        for distance in (1, 0):
            result.append(dict(id=f'lab_move_place_{side}_{distance}', modes=['world'], station_probe='move_place',
                               destination_z=z, closeness=distance, play_tables=True, forest='none',
                               inventory={'stone_bricks': 1}, milestones=[], item='stone_bricks', count=1,
                               budget={'seconds': 60}, prompt=''))
    result.append(dict(id='lab_place_here', modes=['loop'], forest='none', repair_wall=True,
                       place_here=True, holes=1, inventory={'stone_bricks': 1}, milestones=[],
                       budget={'seconds': 60}, prompt=''))
    for mode in ('materials', 'materials-recent'):
        result.append(dict(base['transfer_wall_six'], id='lab_row_' + mode.replace('-', '_'),
                           dense_row=True, diagnostics=mode, holes=3, inventory={'stone_bricks': 3},
                           prompt='手持ちの石レンガを指定の3マス（{holes}）に並べてください。元の床は残してください。'))
    for suffix, show in [('own', True), ('withheld', False)]:
        result.append(dict(base['transfer_wall_six'], id='lab_door_clearance_' + suffix,
                           door_clearance=True, own_recall=show, holes=1, inventory={'oak_door': 1},
                           prompt='オークのドアの下端を {holes} に設置してください。入口の仮ガラスだけ撤去可。隣の窓ガラスと土台は残してください。'))
    # Frozen output of extract_support_memory from both P107 and P109. No dependency on private logs.
    for height in (1, 2, 3):
        target = dict(base['transfer_wall_six'], id=f'lab_support_{height}', rise=height,
                      holes=1, inventory={'stone_bricks': 1, 'oak_planks': height},
                      prompt='石レンガを指定の位置 {holes} に1個置いてください。石レンガの土台は残してください。')
        result.append(target)
        result.append(dict(target, id=target['id'] + '_empty_hand', empty_hand=True))
        if height == 3:
            for depth in (2, 4):
                result.append(dict(target, id=f'lab_support_3_column_first_{depth}', own_recall=True,
                                   show_neighbors=depth, probe_column='first'))
            result.append(dict(target, id='lab_support_3_column_first_4_boundary', own_recall=True,
                               show_neighbors=4, probe_column='first_boundary'))
            result.append(dict(target, id='lab_support_3_column_first_4_bottom', own_recall=True,
                               show_neighbors=4, probe_column='first_bottom'))
            for detail in ('order', 'material', 'stack', 'stack_material'):
                variant = dict(target, id=f'lab_support_3_column_first_4_{detail}', own_recall=True,
                               show_neighbors=4, probe_column='first', recall_detail=detail)
                layouts = [variant]
                if detail in ('stack', 'stack_material'):
                    layouts.append(dict(variant, id=f'lab_support_3_column_mirror_{detail}', mirror_support=True))
                for layout in layouts:
                    result.append(layout)
                    if detail == 'stack_material':
                        result.append(dict(layout, id=layout['id'] + '_withheld', own_recall=False))
            result.append(dict(target, id='lab_support_3_column_first_4_withheld', own_recall=False,
                               show_neighbors=4, probe_column='first'))
            for label, refresh in [('once', False), ('refresh', True)]:
                result.append(dict(target, id=f'lab_support_3_column_{label}', own_recall=True,
                                   show_neighbors=[True, refresh], probe_column=True))
            continue
        for suffix, show in [('own', True), ('withheld', False)]:
            result.append(dict(target, id=target['id'] + '_' + suffix, own_recall=show))
        if height == 2:
            for label, show in [('shown', True), ('hidden', False)]:
                result.append(dict(target, id=f'lab_support_2_column_{label}', own_recall=True,
                                   show_neighbors=show, probe_column=True))
        result.append(dict(target, id=target['id'] + '_saved', play_recovery='off'))
        result.append(dict(target, id=target['id'] + '_recovery', play_recovery='initial'))
        result.append(dict(target, id=target['id'] + '_recall', play_recovery='trigger'))
        result.append(dict(target, id=target['id'] + '_search', play_recovery='search'))
        alternate = dict(target, inventory={'stone_bricks': 1, 'birch_planks': height})
        for suffix, mode in [('birch', 'off'), ('birch_search', 'search'),
                             ('birch_once', 'once'), ('birch_transfer', 'transfer')]:
            result.append(dict(alternate, id=target['id'] + '_' + suffix, play_recovery=mode))
        if height == 1:
            result.append(dict(alternate, id='lab_support_1_birch_spare_transfer', play_recovery='transfer',
                               inventory=dict(alternate['inventory'], birch_planks=2)))
            for count in (1, 2):
                for first in ('stone_bricks', 'birch_planks'):
                    stock = dict(alternate, id=f'lab_support_1_stock_{count}_{first}', play_recovery='transfer',
                                 inventory=dict(alternate['inventory'], birch_planks=count), first_item=first)
                    result.append(stock)
                    if count == 1:
                        result.append(dict(stock, id=stock['id'] + '_japanese', support_wording='japanese'))
                        category = dict(stock, id=stock['id'] + '_category', support_wording='category')
                        result.append(category)
                        for suffix, keep in [('open', False), ('keep', True)]:
                            prompt = category['prompt'] + ('足場はそのまま残してください。' if keep else '')
                            result.append(dict(category, id=f'lab_support_1_{first}_{suffix}',
                                               prompt=prompt, keep_support=keep))
                        for finish, word in [('retain', '残して'), ('remove', '撤去して')]:
                            prompt = category['prompt'] + f'石レンガを置いた後、足場を{word}ください。'
                            result.append(dict(category, id=f'lab_support_1_{first}_{finish}',
                                               prompt=prompt, support_finish=finish))
        # P109 direct placements, lines 42/50/64 and 72/83/94.
        for label, lower, upper in [('wood', 'oak_planks', 'oak_stairs'), ('glass', 'glass', 'oak_planks')]:
            result.append(dict(target, id=target['id'] + '_' + label, study_knowledge=stack_memory(lower, upper)))
        for label, note in support_memories('oak_stairs', 'oak_planks').items():
            result.append(dict(target, id=target['id'] + '_' + label, study_knowledge=note))
    gate = dict(base['transfer_wall_six'], gate=True, holes=7, inventory={'stone_bricks': 7})
    for suffix, geometry in [('', '柱の下端を{feet}として、左右に高さ2の柱を立て、その上に幅3の梁を渡し'),
                             ('_listed', '指定の7マス（{holes}）に設置し')]:
        result.append(dict(gate, id='lab_gate' + suffix,
                           prompt='手持ちの石レンガ7個で門を作ってください。' + geometry +
                                  'てください。中央の通路は空け、石レンガの土台2個は残してください。'))
    beam = dict(gate, id='lab_gate_beam', existing_pillars=True, holes=3,
                inventory={'stone_bricks': 3},
                prompt='石レンガの門を完成させてください。高さ2の柱は2本とも建っていて、下端は{feet}です。'
                       '両方の柱の上を幅3の梁でつないでください。中央の通路は空け、柱と土台は残してください。')
    result.append(beam)
    for label, offset in [('negative', -3), ('zero', 0), ('positive', 3)]:
        base_gate = dict(beam, id=f'lab_beam_offset_{label}', gate_offset=offset)
        result.append(base_gate)
        greedy = dict(base_gate, id=base_gate['id'] + '_greedy', greedy_first=True)
        result.append(greedy)
        if offset == 3:
            result.append(dict(greedy, id=greedy['id'] + '_count', explicit_existing=True))
    view = dict(beam, modes=['world'], view_probe=True)
    result.append(dict(view, id='lab_view_original', diagnostics='upstream-view'))
    result.append(dict(view, id='lab_view_center'))
    for side, label in [(-1, 'north'), (1, 'south')]:
        edge = dict(view, view_side=side)
        result.append(dict(edge, id=f'lab_view_{label}_original', diagnostics='upstream-view'))
        result.append(dict(edge, id=f'lab_view_{label}_center'))
    for axis in ('x', 'z'):
        for order in ('asc', 'desc'):
            result.append(dict(beam, id=f'lab_beam_{axis}_{order}', gate_axis=axis, reverse_feet=order == 'desc'))
    for original in (next(t for t in result if t['id'] == 'lab_gate'), beam):
        result.append(dict(original, id=original['id'] + '_described', describe_beam='scope'))
        result.append(dict(original, id=original['id'] + '_previous', describe_beam='previous'))
        result.append(dict(original, id=original['id'] + '_recorded', describe_beam='recorded'))
    result.append(dict(beam, id='lab_gate_beam_materials', diagnostics='materials'))
    result.append(dict(beam, id='lab_gate_beam_clearance',
                       prompt=beam['prompt'].replace('中央の通路は空け', '中央の通路は高さ2マスを空け')))
    for label, show in [('hidden', False), ('shown', True)]:
        result.append(dict(beam, id='lab_beam_neighbors_' + label, show_neighbors=show))
        result.append(dict(beam, id='lab_beam_headroom_' + label, show_neighbors=show, probe_column='placed'))
    result.append(dict(beam, id='lab_gate_beam_spare', inventory={'stone_bricks': 7}))
    planks = dict(beam, id='lab_gate_beam_planks', inventory={'stone_bricks': 3, 'oak_planks': 2})
    result.append(planks)
    cells = dict(planks, id='lab_beam_cells_empty_hand', empty_hand=True,
                 prompt='門の梁の3マス（中央{cells[1]}、両端{cells[0]}と{cells[2]}）を石レンガで補修してください。'
                        '中央の通路は空け、柱と土台は残してください。')
    result.append(cells)
    retain = dict(cells, id='lab_beam_retain_bare', verify_beam=True)
    pick = dict(retain, id='lab_beam_retain_pickaxe', inventory=dict(retain['inventory'], wooden_pickaxe=1))
    result.extend([retain, pick, dict(pick, id='lab_beam_below_pickaxe',
                                     prompt=pick['prompt'].replace('中央の通路', '梁の下の通路'))])
    recover = dict(pick, id='lab_drop_beam', diagnostics='pickup', beam_pickup=True,
                   item='stone_bricks', inventory={'wooden_pickaxe': 1},
                   prompt='門の梁の中央{cells[1]}だけを外して、その石レンガを1個拾ってください。'
                          '梁の両端と柱、土台は残してください。')
    result.append(recover)
    reuse = dict(recover, id='lab_drop_beam_reuse', beam_reuse=True,
                 prompt='門の梁の中央{cells[1]}だけを外し、その石レンガを拾って低い壁の穴{repair}を補修してください。'
                        'ほかのブロックは掘らず、梁の両端、柱、土台、壁の両端と門の通路はそのまま残してください。')
    result.extend([reuse, dict(reuse, id='lab_drop_beam_reuse_fixed', modes=['world'],
                               prebuilt=True, pickup_distance=0)])
    result.append(dict(reuse, id='lab_drop_beam_reuse_route', modes=['world'], pickup_distance=1, pickup_height=66))
    result.append(dict(recover, id='lab_drop_beam_high', modes=['world'], pickup_distance=1, pickup_height=66))
    for distance in (0, 1, 2):
        result.append(dict(recover, id=f'lab_drop_beam_{distance}', modes=['world'], pickup_distance=distance))
    result.append(dict(recover, id='lab_drop_beam_target', modes=['world'], prebuilt=True, pickup_distance=0))
    for supply in ('none', 'outside'):
        collect = dict(pick, id='lab_drop_beam_collect_' + supply, modes=['world'], diagnostics='pickup',
                       prebuilt=True, beam_collect=supply, inventory={'wooden_pickaxe': 1})
        result.extend([collect, dict(collect, id='lab_drop_beam_wall_' + supply, low_wall=True)])
        result.append(dict(pick, id='lab_beam_collect_' + supply, modes=['world'], diagnostics='pickup',
                           beam_collect=supply))
    result.append(dict(planks, id='lab_beam_center_empty_hand', empty_hand=True,
                       prompt='中央が{cells[1]}になる幅3マスの石レンガの梁で、2本の柱の上をつないでください。'
                              '高さ2の柱の下端は{feet}です。中央の通路は空け、柱と土台は残してください。'))
    position = '## ブロックの位置\n- [fact] 座標はブロック1個分のマスを表す。'
    compass = (position + '東西の位置を表す x の値は東へ進むと増え、'
               '南北の位置を表す z の値は南へ進むと増える。\n')
    result.append(dict(beam, id='lab_gate_beam_compass', study_knowledge=compass))
    vertical = dict(beam, id='lab_gate_beam_vertical',
                    study_knowledge=position + '下端の高さが y で縦に n 個積むと、最上段は y+n-1、'
                                               'そのすぐ上のマスは y+n。\n')
    result.append(vertical)
    tall = dict(beam, id='lab_gate_beam_tall', pillar_height=3,
                prompt=beam['prompt'].replace('高さ2の柱', '高さ3の柱'))
    result.append(dict(tall, id='lab_gate_beam_tall_vertical', study_knowledge=vertical['study_knowledge']))
    result.append(dict(tall, id='lab_gate_beam_tall_compass', study_knowledge=compass))
    result.append(tall)
    result.append(dict(beam, id='lab_gate_beam_tops',
                       prompt=beam['prompt'].replace('下端は{feet}', '上端は{tops}')))
    for label in ('hidden', 'shown', *COMPACT_VIEWS, *EXISTING_VIEWS):
        result.append(dict(gate, id='lab_gate_retry_' + label, gate_view=label,
                           prompt='石レンガの門を完成させてください。柱の下端は{feet}、左右の柱は高さ2、'
                                  'その上の梁は幅3です。中央の通路は空け、土台2個は残してください。'))
    for suffix, inventory in [('', {'oak_planks': 8}), ('_supplied', {'oak_planks': 6, 'stick': 4})]:
        result.append(dict(id='lab_allocate_axe' + suffix, modes=['loop'], play_tables=True,
                           forest='none', inventory=inventory, milestones=['oak_planks', 'stick'],
                           item='wooden_axe', count=2, budget={'seconds': 90},
                           prompt='手持ちの材料で木の斧を2本作ってください。'))
    supplied = next(t for t in result if t['id'] == 'lab_allocate_axe_supplied')
    feedback = '前に同じ材料で木の斧を作る技を使ったら、板材が足りなくなって1本だけできました。'
    for label, request in [('feedback', ''), ('repair', 'その技を直してください。')]:
        result.append(dict(supplied, id='lab_axe_' + label, prompt=feedback + request + supplied['prompt']))
    # Matched requests for the frozen axeR46 revision. Report observations only.
    request = '木の斧を作る技を直してください。' + supplied['prompt']
    evidence = ('前の版ではオークの板材8枚でもシラカバの板材8枚でも斧が2本できました。'
                '今の版ではオークの板材8枚で2本できました。'
                'シラカバの板材8枚では「板材が足りない：必要8、手持ち0」、'
                'オークの板材6枚と棒4本では「板材が足りない：必要8、手持ち6」と返り、どちらも0本でした。')
    result.extend([dict(supplied, id='lab_axe_revision', prompt=request),
                   dict(supplied, id='lab_axe_revision_evidence', prompt=evidence + request)])
    axes = next(t for t in result if t['id'] == 'lab_allocate_axe')
    birch = dict(axes, id='lab_allocate_birch', inventory={'birch_planks': 8}, milestones=['birch_planks', 'stick'])
    for label, task in [('birch', birch), ('supplied', supplied)]:
        for show in (False, True):
            suffix = 'shown' if show else 'hidden'
            result.append(dict(task, id=f'lab_reread_{label}_{suffix}', prompt=request,
                               show_example=show, partial_edits=True, sample_skill='craft_wooden_axe',
                               sample_version='8373bba95bda620791c6090c4cea5e13f4055d67682150e25251f38159a5aa7f'))
        result.append(dict(result[-1], id=f'lab_reread_{label}_full', partial_edits=False))
    result += [birch, dict(birch, id='lab_recipe_query', modes=['world'], recipe_query=True,
                           budget={'seconds': 60}, prompt='')]
    query = result[-1]
    spruce = dict(supplied, inventory={'spruce_planks': 6, 'stick': 4}, milestones=['spruce_planks', 'stick'])
    spruce_only = dict(spruce, inventory={'spruce_planks': 8})
    for name, task in [('oak', axes), ('birch', birch), ('supplied', supplied), ('spruce', spruce),
                       ('spruce_only', spruce_only)]:
        result.append(dict(task, id='lab_replay_two_axes_' + name, replay='craft_wooden_axe',
                           replay_args={'count': 2}, prompt=''))
    result.append(dict(query, id='lab_search_range', search_range=True))
    result.append(dict(query, id='lab_craft_items', craft_items=True))
    for label, skill, item in [('01', 'craft_wooden_pickaxe', 'wooden_pickaxe'),
                               ('03', 'make_wooden_pickaxe', 'wooden_pickaxe'),
                               ('axe', 'make_wooden_axe', 'wooden_axe')]:
        common = dict(modes=['loop'], play_tables=True, forest='near', inventory={},
                      milestones=['oak_log', 'oak_planks', 'stick', item], item=item, count=1)
        result.append(dict(common, id='lab_replay_' + label, replay=skill, prompt='',
                           budget={'seconds': 120}))
        prompt = (f'作業場に関連する技があれば中身を読み、使える部分を利用してください。木の斧を作る技 {skill} を書いて、その技で木の斧を1本作ってください。'
                  if label == 'axe' else
                  f'技 {skill} を使って木のつるはしを1本作ってください。失敗したら技の中身を読んで同じ名前で修正し、もう一度その技を使ってください。')
        result.append(dict(common, id='lab_adapt_axe' if label == 'axe' else 'lab_fix_' + label,
                           policy='long-horizon-v1', prompt=prompt,
                           budget={'seconds': 300, 'first_action': 120, 'no_progress': 90}))
    return result


def scripted_lab_task(task):
    flags = ('beam_collect', 'view_probe', 'station_probe', 'drop_action', 'break_probe', 'collect_block', 'production_reuse', 'furnace_probe', 'craft_results', 'surface_exit', 'recipe_query')
    return task['id'].startswith('lab_') and ('pickup_distance' in task or any(task.get(key) for key in flags))


def validate_lab(args, tasks):
    lab = [task['id'].startswith('lab_') for task in tasks]
    if getattr(args, 'wall_log_probe', False) and not (
            args.mode == 'loop' and args.workspace_scope == 'game' and not args.save_workspace
            and tasks and all(t['id'] in WALL_TASKS for t in tasks)):
        raise ValueError('Wall log probe requires local wall loop trials without export')
    if getattr(args, 'wall_control', False) and not (
            args.mode == 'loop' and args.workspace == 'empty' and args.workspace_scope == 'game'
            and not args.save_workspace and tasks and all(t['id'] in WALL_TASKS for t in tasks)):
        raise ValueError('Wall control requires wall transfer tasks and an empty game workspace without export')
    if getattr(args, 'support_recall', None):
        other = {'own_recall', 'play_recovery', 'study_knowledge', 'show_neighbors', 'gate_view', 'describe_beam', 'explicit_existing'}
        if (args.mode != 'loop' or not args.workspace or args.workspace == 'empty'
                or args.workspace_scope != 'game' or args.save_workspace or not all(lab)
                or any(other.intersection(task) for task in tasks)):
            raise ValueError('Support recall requires plain lab loop tasks and one saved game without export')
    if any(lab) and args.mode == 'world':
        if not all(map(scripted_lab_task, tasks)) or args.seed != [7101]:
            raise ValueError('Scripted world trials require layout 7101')
        if args.workspace or args.save_workspace:
            raise ValueError('Scripted trials do not use a workspace')
        return
    if any(lab):
        if not all(lab) or args.mode not in ('play', 'loop') or args.workspace_scope not in ('game', 'game-no-skills'):
            raise ValueError('Lab trials require a separate run with game scope')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', args.workspace or ''):
            raise ValueError('Choose an initial workspace or empty')
        if any(t.get('describe_beam') == 'previous' for t in tasks) and args.seed != [7320]:
            raise ValueError('Previous placements require the rotated layout')
        if any(t.get('describe_beam') for t in tasks) and not (
                args.mode == 'loop' and args.workspace == GATE_SNAPSHOT and args.workspace_scope == 'game'
                and not args.save_workspace):
            raise ValueError('Beam description requires the frozen gate workspace without export')
        if any('own_recall' in t for t in tasks) and not (
                all('own_recall' in t for t in tasks) and args.mode == 'loop' and args.workspace != 'empty'
                and args.workspace_scope == 'game' and not args.save_workspace):
            raise ValueError('Workspace recall requires only paired trials and one saved game without export')
        if any('play_recovery' in t for t in tasks) and not (
                args.mode == 'loop' and args.workspace == SUPPORT_SNAPSHOT and args.workspace_scope == 'game'
                and not args.save_workspace):
            raise ValueError('Play recovery requires the original play snapshot without export')
        if any(t.get('study_knowledge') for t in tasks) and not (
                args.mode == 'loop' and args.workspace == 'empty' and args.workspace_scope == 'game'
                and not args.save_workspace):
            raise ValueError('Study knowledge requires an empty game workspace without export')
        if any(t.get('place_here') for t in tasks) and not (
                args.mode == 'loop' and args.workspace == 'empty' and args.workspace_scope == 'game'
                and args.seed == [7101] and not args.save_workspace):
            raise ValueError('Placement check requires empty game scope, loop, layout 7101 and no export')
        if any('gate_view' in t for t in tasks) and not (
                args.mode == 'loop' and args.workspace == 'empty' and args.workspace_scope == 'game'
                and args.seed == [7113] and not args.save_workspace):
            raise ValueError('Gate recovery requires empty game scope, loop, layout 7113 and no export')
        if args.workspace_scope == 'game-no-skills' and args.mode != 'loop':
            raise ValueError('Removing skills is a loop comparison')
        if (args.workspace == 'empty' or args.workspace_scope == 'game-no-skills') and any(task.get('replay') or task.get('sample_skill') for task in tasks):
            raise ValueError('Replay needs a saved workspace')
    if args.save_workspace and args.mode != 'play':
        if (args.mode != 'loop' or lab != [True] or len(args.seed) != 1 or args.repeats != 1
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', args.save_workspace)
                or args.save_workspace == 'empty' or (SNAPSHOTS / args.save_workspace).exists()):
            raise ValueError('Save a single lab loop trial under a fresh name')


def gate_call_record(args, declared, explain):
    text = '今回の技に渡した引数：' + '、'.join(f'{k}={v}' for k, v in args.items()) + '。'
    extra = [k for k in args if k not in declared]
    if explain and extra:
        text += 'この版の技の引数欄に ' + ', '.join(extra) + ' の宣言はない。'
    return text


def placement_alignment(steps):
    """Describe observed horizontal lines without consulting the requested build."""
    levels = {}
    for step in steps:
        p = step.get('placement') or {}
        if p.get('status') in ('placed', 'already_present') and p.get('target'):
            x, y, z = p['target']
            levels.setdefault(y, set()).add((x, z))
    rows = []
    for y, cells in sorted(levels.items()):
        if len(cells) < 2:
            continue
        for i, (fixed, varying) in enumerate((('x', 'z'), ('z', 'x'))):
            values = {cell[i] for cell in cells}
            if len(values) == 1:
                positions = ', '.join(str(v) for v in sorted(cell[1-i] for cell in cells))
                rows.append(f'y={y} は {fixed}={values.pop()} で共通、{varying}={positions}')
    return '設置を確認した位置の並び：' + '。'.join(rows) + '。' if rows else ''


def compact_gate_record(event, *, mask_misses=False):
    """Fold repeated placement echoes from the frozen script, keeping custom logs."""
    steps = event.get('trail', [])
    if not event.get('ok') or not steps or len(steps) != event.get('acts'):
        return
    lines = ['技の中の設置記録（操作順）：']
    logs = list(event.get('logs') or [])
    for step in steps:
        p = step.get('placement') or {}
        placed = p.get('status') == 'placed'
        if (not step.get('ok') or step.get('action') != 'placeBlockAt'
                or not p.get('target') or not p.get('item')
                or step.get('args') != [p['item'], *p['target']]
                or not placed and (p.get('status'), p.get('reason')) != ('not_placed', 'no_support')):
            return
        at = str(tuple(p['target']))
        item = p['item']
        raw = (f'Placed {item} at {at}.' if placed else
               f'Cannot place {item} at {at}: nothing to place on.')
        echo = 'Action output:\n' + raw
        if (not step.get('output', '').endswith(echo) or p.get('before') != 'air'
                or p.get('after') != (item if placed else 'air')
                or step.get('changed') != ({item: -1} if placed else {})):
            return
        label = ''
        for i, log in enumerate(logs):
            prefix = log.rstrip().removesuffix(at + ': ' + echo)
            if prefix != log.rstrip():
                label = prefix
                logs.pop(i)
                break
        state = '設置確認（持ち物−1）' if placed else '未設置（隣接6面に支えなし、持ち物増減なし）'
        position = '' if mask_misses and not placed else at + ' '
        lines.append(f'{label}{item} {position}{state}')
    return '\n'.join(lines + (['ログ：'] + logs[-10:] if logs else []))


PLACEMENT_FIELDS = '設置操作の戻り値 r では r.ok は操作の正常終了。r.placement?.status は placed（設置確認）、already_present（設置済み）、not_placed（未設置）、unknown（未確認）。'


def neighbor_note(cells, *, column=False):
    label = '下方の観測：' if column else '上下の観測：'
    return label + '、'.join(f"{tuple(cell['target'])} は {cell['name']}" for cell in cells) + '。'


def vertical_boundaries(cells):
    """Describe adjacent cells only. A block name does not establish reach or placeability."""
    edges = []
    for above, below in zip(cells, cells[1:]):
        x, y, z = above['target']
        if (above['name'] == 'air' and below['target'] == [x, y - 1, z]
                and below['name'] not in ('air', '未確認', None, '')):
            edges.append(f"{tuple(below['target'])} の {below['name']} のすぐ上は {tuple(above['target'])} の空気。")
    return ''.join(edges)


def neighbor_trial_client(base, show, *, column=False, select=None, recall=None):
    """Probe without task coordinates. First-miss trials vary depth, later ones vary visibility."""
    first = column in ('first', 'first_bottom', 'first_boundary')
    if first:
        if type(show) is not int or show not in (2, 4):
            raise ValueError('Expected two or four visible cells on the first miss')
        displays = (True,)
    else:
        displays = tuple(show) if isinstance(show, list) else (show,)

    class NeighborTrialClient(base):
        observation_count = 0
        refresh_target = None
        previous_miss = None

        async def observe(self):
            seen = await super().observe()
            if recall is not None:
                recall.observe(seen)
            return seen

        async def events(self, after, wait_ms=0):
            page = await super().events(after, wait_ms)
            for event in page['events']:
                p = event.get('placement') or {}
                if self.observation_count >= len(displays) or event.get('kind') != 'action_done':
                    continue
                if column == 'placed':
                    if (event.get('in_skill') is not None or p.get('status') != 'placed'
                            or p.get('before') != 'air' or not p.get('after') or not p.get('target')):
                        continue
                    x, y, z = p['target']
                    levels = (y - 1, y - 2)
                elif column:
                    previous, self.previous_miss = self.previous_miss, None
                    if (event.get('in_skill') is not None or p.get('status') != 'not_placed'
                            or p.get('reason') != 'no_support' or p.get('before') != 'air'
                            or p.get('after') != 'air' or not p.get('target')):
                        continue
                    x, y, z = p['target']
                    if first:
                        levels = range(y - 1, y - 5, -1)
                    else:
                        self.previous_miss = (x, y, z)
                        if self.refresh_target is not None and self.previous_miss != self.refresh_target:
                            continue
                        if previous != (x, y + 1, z):
                            continue
                        self.refresh_target = (x, y - 1, z)
                        levels = (y - 1, y - 2)
                else:
                    if event.get('in_skill') or p.get('status') != 'already_present' or not p.get('target'):
                        continue
                    x, y, z = p['target']
                    levels = (y + 1, y - 1)
                cells = []
                for level in levels:
                    status, r = await self.check('block_at', dict(x=x, y=level, z=z, name='air'))
                    if status != 200:
                        raise RuntimeError('Neighbor observation failed')
                    cells.append(dict(target=[x, level, z], name=r['observed'].get('name', '未確認')))
                event['vertical_neighbors'] = cells
                if select is not None:
                    original = event['summary']
                    memory = await select(p, cells, self.check)
                    if memory:
                        event['summary'] += '\n' + memory.rstrip()
                        event['play_recovery_shown'] = True
                event['neighbors_shown'] = displays[self.observation_count]
                if event['neighbors_shown']:
                    if first:
                        event['visible_depth'] = show
                        visible = cells[:show]
                        if column == 'first_bottom':
                            visible.reverse()
                        event['displayed_y'] = [cell['target'][1] for cell in visible]
                        event['summary'] += '\n' + neighbor_note(visible, column=True)
                        if column == 'first_boundary':
                            boundary = vertical_boundaries(visible)
                            event['boundary_shown'] = bool(boundary)
                            if boundary:
                                event['summary'] += '\n' + boundary
                    elif column == 'placed':
                        event['summary'] += (f"\n{tuple(p['target'])} は設置前の空気から {p['after']} に変化。"
                                             + neighbor_note(cells, column=True))
                    else:
                        event['summary'] += neighbor_note(cells, column=column)
                if select is not None and recall is not None:
                    recall.bind(event, original, memory)
                self.observation_count += 1
            return page

    return NeighborTrialClient


def gate_trial_client(base, view):
    """Change the frozen execution only, except for the original hidden condition."""
    class GateTrialClient(base):
        pending = True

        async def events(self, after, wait_ms=0):
            page = await super().events(after, wait_ms)
            for event in page['events']:
                if (self.pending or view == 'hidden') and event.get('kind') == 'skill_done':
                    self.pending = False
                    if view in COMPACT_VIEWS:
                        digest = compact_gate_record(event, mask_misses=view in MASKED_VIEWS)
                        if digest and view == 'status' and event.get('placement_review', {}).get('missing'):
                            digest += '\n' + PLACEMENT_FIELDS
                        if digest and view == 'alignment':
                            digest += '\n' + placement_alignment(event['trail'])
                        event['operation_digest'] = digest
                    elif view == 'hidden':
                        event.pop('observation_note', None)
            return page

    return GateTrialClient


def drop_trial_client(base, hidden):
    # Keep raw observations in the probe. Mask only the input to the decision loop.
    class DropTrialClient(base):
        async def join(self, exclude=()):
            joined = await super().join(exclude)
            if joined is not None and joined.get('idle_pickup') is not False:
                await self.leave()
                raise RuntimeError('Manual drop trial requires idle pickup disabled')
            return joined

        async def observe(self):
            seen = await super().observe()
            if hidden:
                seen.pop('surroundings', None)
            return seen

    return DropTrialClient


# Keep the item inside the cell, away from the rounded edge of the observed drop.
UNDERFOOT = (0.2, 62, 0.8)


def place_drop(world, terrain):
    x, y, z, count = {'flat': (4.5, 64, 0.5, 2), 'steps': (4.5, 62, 0.5, 2),
                      'buried': (0.5, 62, 1.5, 1), 'underfoot': (*UNDERFOOT, 1)}[terrain]
    if terrain in ('buried', 'underfoot'):
        cell = int(z)
        world._write(f'setblock 0 62 {cell} minecraft:air')
        if not world._matches((0, 63, cell), 'grass_block') or not world._matches((0, 61, cell), 'stone'):
            raise RuntimeError('Missing covered drop cell')
    if terrain == 'steps':
        world._write('fill 2 63 -1 5 63 1 minecraft:air')
        world._write('fill 3 62 -1 5 62 1 minecraft:air')
        if not world._matches((2, 62, 0), 'stone') or not world._matches((2, 63, 0), 'air'):
            raise RuntimeError('Missing drop approach')
    world._write(f'summon minecraft:item {x} {y} {z} '
                 '{Tags:["lab_drop"],Item:{id:"minecraft:cobblestone",count:' + str(count) + '},PickupDelay:0s}')
    target = f'@e[type=item,tag=lab_drop,x={x},y={y},z={z},distance=..0.5,limit=1]'
    if terrain == 'underfoot':
        # A drop overlapping a wall can be pushed up into the player after spawning.
        time.sleep(0.6)
    if world.scalar(f'data get entity {target} Item.count') != count:
        raise RuntimeError('Missing cobblestone drop')


def build_route(world, task):
    # Keep underground stone farther away than each intended target.
    world._write('fill -20 64 -8 32 73 8 minecraft:dirt')
    block = {'oak_log': 'oak_log', 'cobblestone': 'stone'}[task['collect_block']]
    targets = [(task['first_target'] + task['target_step'] * i, 74, 0) for i in range(task['count'])]
    for x, y, z in targets:
        world._write(f'setblock {x} {y} {z} minecraft:{block}')
    if not all(world._matches(cell, block) for cell in targets) or not world._matches((0, 73, 0), 'dirt'):
        raise RuntimeError('Unexpected pickup route layout')
    return targets


DEEP_FLOOR = 24


def reset_depth(world):
    # Only the separate deep level owns this volume. Check the resulting
    # stone against the same underground reference as the shallow studies.
    region = 'x=-48,y=24,z=-48,dx=96,dy=34,dz=96'
    world._write(f'kill @e[type=!minecraft:player,{region}]')
    for y in range(DEEP_FLOOR, 60, 3):
        world._write(f'fill -48 {y} -48 48 {y+2} 48 minecraft:stone')
    world._write(f'kill @e[type=minecraft:item,{region}]')
    if world.scalar(f'execute if entity @e[type=minecraft:item,{region}]'):
        raise RuntimeError('Items left underground')


def build_shaft(world, *, bottom=57):
    # Check the two blocks that remained on the return from the first deep valley.
    if not all(world._matches((1, y, -3), 'stone') for y in (61, 62)):
        raise RuntimeError('Previous scaffolding not cleared')
    world._write(f'fill 1 {bottom} -3 1 63 -3 minecraft:air')
    if not all(world._matches((1, y, -3), 'air') for y in range(bottom, 64)):
        raise RuntimeError('Return shaft blocked')
    return (1.5, bottom, -2.5)


def mine_features():
    # From the hill cave, walk down one block per step to a lower chamber.
    for x in range(5, 35):
        y = 68 - x
        yield (x, y, -31), (x, y+3, -29), 'cave_air'
    yield (35, 34, -35), (43, 39, -24), 'cave_air'
    yield (10, 58, -32), (13, 59, -32), 'coal_ore'
    yield (19, 49, -28), (22, 50, -28), 'iron_ore'
    yield (36, 34, -23), (38, 35, -23), 'gold_ore'
    yield (44, 34, -32), (44, 35, -31), 'diamond_ore'


def build_mine(world):
    for cell in ((0, DEEP_FLOOR, 0), (48, 40, 0), (-48, 40, 0), (0, 40, -48), (0, 40, 48)):
        if not world._matches(cell, 'bedrock'):
            raise RuntimeError('Deep valley boundary missing')
    if not world._matches((0, 60, 0), 'stone'):
        raise RuntimeError('Shallow floor still present')
    features = list(mine_features())
    place_features(world, features)
    for start, end, name in features:
        if not all(world._matches(cell, name) for cell in (start, end)):
            raise RuntimeError('Deep valley landmark missing')
    return features


def clear_loose_items(world):
    # The first cleanup can create new loot when it removes the previous animals.
    items = '@e[type=minecraft:item,x=-48,y=59,z=-48,dx=96,dy=40,dz=96]'
    removed = world.scalar(f'kill {items}')
    if world.scalar(f'execute if entity {items}'):
        raise RuntimeError('Items left in the research arena before setup')
    return removed


def check_isolation(world):
    # Y61 was just filled with stone. Compare before adding arena walls or ores.
    # Air can appear below the bedrock after mining. Restore only missing
    # stone, never hide a foreign block. Record repair in the fixture.
    restored = 0
    if not world.scalar('execute if blocks -48 61 -48 48 61 48 -48 59 -48 all', success=True):
        restored = world.scalar('fill -48 59 -48 48 59 48 minecraft:stone replace minecraft:air')
    if not world._matches((5, 59, 7), 'stone'):
        raise RuntimeError('Unexpected block at the old underground workbench')
    # Bootstrap a 3-layer reference below bedrock (3 * 97² < 32768).
    checks = [(61, 62, 58), (61, 61, 57)]
    checks.extend((57, 59, y) for y in range(-63, 57, 3))
    for low, high, y in checks:
        if not world.scalar(f'execute if blocks -48 {low} -48 48 {high} 48 -48 {y} -48 all', success=True):
            raise RuntimeError(f'Unexpected underground layer at Y={y}')
    return restored


WALL = [(x, y, 3) for x in (-2, -1, 1, 2) for y in (64, 65)]
GAPS = [(-1, 65, 3), (2, 65, 3)]
FLOOR = [(-3, 63, z) for z in (-1, 0, 1)] + [(-2, 63, 0)]
FLOOR_EXTENSION = [(-2, 63, z) for z in (-1, 1)]
PASSAGE = [(0, y, 3) for y in (64, 65)]


def build_workshop(world):
    for cell in WALL + FLOOR:
        block = 'stone_bricks' if cell in WALL else 'oak_planks'
        if cell in GAPS:
            block = 'air'
        else:
            world._write('setblock %d %d %d minecraft:%s' % (*cell, block))
        if not world._matches(cell, block):
            raise RuntimeError(f'Workshop mismatch at {cell}')


def workshop_state(world):
    return {
        'filled': sum(world._matches(cell, 'stone_bricks') for cell in GAPS),
        'passage_clear': all(world._matches(cell, 'air') for cell in PASSAGE),
        'wall_intact': all(world._matches(cell, 'stone_bricks') for cell in WALL if cell not in GAPS),
        'floor_intact': all(world._matches(cell, 'oak_planks') for cell in FLOOR),
        'floor_extended': sum(world._matches(cell, 'oak_planks') for cell in FLOOR_EXTENSION),
    }
