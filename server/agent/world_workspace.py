"""ゲームとワールドの作業場（docs/project/system-redesign-ja.md の段4、docs/games/world-api-ja.md の作業場）。

判断ループ（world_loop.py）が、遊び・作業の区切りの振り返りで書き、次の文脈の始めに読む。置き場所は世界の側（/workspace）。

- game/KNOWLEDGE.md：どのワールドでも使う技・事実・信念。話題ごとの見出しの下に `- [タグ] 文（日付）`。
  タグは verified（世界の /check で確かめた。check_id を添える）・fact・mistake・hypothesis・refuted（誤りと分かった。消さずに残す）。
- game/skills/*.json：操作の並びの技。名前・使う場面・手順。手順の引数の `@名前` は、ワールドの場所で解決する（座標を技に書かない）。
- world/places.json：このワールドの場所（名前→座標）。別のワールドへは持ち越さない。
- world/EPISODES.jsonl：振り返りごとの出来事（追記だけ）。

`verified` は、その区切りで世界が true と答えた check_id があるときだけ書く。無ければ hypothesis に下げる。
"""
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime

from jst import JST

KNOWLEDGE = 'game/KNOWLEDGE.md'
SKILLS = 'game/skills'
PLACES = 'world/places.json'
EPISODES = 'world/EPISODES.jsonl'
TAGS = ['verified', 'fact', 'mistake', 'hypothesis']
CHANGE_TAGS = TAGS + ['refuted']
MAX_ITEMS = 80          # 知識の項目の上限。超えたら refuted の古い物から外す
MAX_SKILLS = 30
MAX_PLACES = 30
MAX_STEPS = 12
MIN_STEPS = 2          # 1手だけの並びは技にしない（操作をそのまま選べばよい）
SKILL_REPEAT = 3       # 同じ技をこの回数続けて選んだら、実行せずに知らせる
ITEM = re.compile(r'^- \[(?P<tag>[a-z]+)(?: (?P<check>[A-Za-z0-9-]+))?\] (?P<text>.+?)(?:（(?P<date>\d{4}-\d{2}-\d{2})）)?$')


@dataclass
class Item:
    topic: str
    text: str
    tag: str
    check: str = ''
    date: str = ''


@dataclass
class Skill:
    name: str
    when: str
    steps: list
    path: str = ''

    def places(self) -> set[str]:
        return {a[1:] for s in self.steps for a in s.get('args', []) if isinstance(a, str) and a.startswith('@')}


@dataclass
class Workbook:
    items: list[Item] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)
    places: dict = field(default_factory=dict)
    versions: dict = field(default_factory=dict)   # path → 読んだ版（新しく作るときは None）
    available: bool = False


def parse_knowledge(text: str) -> list[Item]:
    items, topic = [], ''
    for line in (text or '').splitlines():
        line = line.rstrip()
        if line.startswith('## '):
            topic = line[3:].strip()
            continue
        m = ITEM.match(line)
        if m and m['tag'] in CHANGE_TAGS:
            items.append(Item(topic, m['text'].strip(), m['tag'], m['check'] or '', m['date'] or ''))
    return items


def render_knowledge(items: list[Item]) -> str:
    out = ['# 作業場の知識', '']
    topics = []
    for i in items:
        if i.topic not in topics:
            topics.append(i.topic)
    for t in topics:
        out.append(f'## {t or "その他"}')
        for i in items:
            if i.topic == t:
                check = f' {i.check}' if i.check else ''
                date = f'（{i.date}）' if i.date else ''
                out.append(f'- [{i.tag}{check}] {i.text}{date}')
        out.append('')
    return '\n'.join(out)


def skill_path(name: str) -> str:
    return f'{SKILLS}/s-{hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]}.json'


async def load(world) -> Workbook:
    """作業場を読む。世界に作業場が無ければ空（available=False）"""
    book = Workbook()
    status, listing = await world.workspace_list()
    if status != 200:
        return book
    book.available = True
    files = {f['path'] for f in listing.get('files', [])}
    r = await world.workspace_read(KNOWLEDGE)
    book.versions[KNOWLEDGE] = r.get('version')
    book.items = parse_knowledge(r.get('content') or '')
    try:
        r = await world.workspace_read(PLACES)   # ワールドが分からない世界では読めない（場所は持たない）
    except RuntimeError:
        r = {}
    book.versions[PLACES] = r.get('version')
    try:
        places = json.loads(r.get('content') or '{}')
        book.places = places if isinstance(places, dict) else {}
    except ValueError:
        book.places = {}
    for path in sorted(p for p in files if p.startswith(SKILLS + '/') and p.endswith('.json'))[:MAX_SKILLS]:
        r = await world.workspace_read(path)
        try:
            s = json.loads(r.get('content') or '')
            book.skills.append(Skill(str(s['name']), str(s.get('when', '')), list(s['steps']), path))
            book.versions[path] = r.get('version')
        except (ValueError, KeyError, TypeError):
            continue
    return book


def usable(skill: Skill, actions: set[str]) -> bool:
    """技として使えるか：2手以上、手順は世界の操作だけ、名前が操作の名前と紛れない"""
    return (MIN_STEPS <= len(skill.steps) <= MAX_STEPS and skill.name not in actions
            and all(isinstance(s, dict) and s.get('action') in actions for s in skill.steps))


def render(book: Workbook) -> str:
    """固定の指示に置く作業場の中身。番号（K1…）は振り返りで項目を直すときに使う"""
    if not book.available:
        return '作業場は使えない。'
    parts = []
    if book.items:
        parts.append('知っていること：\n' + '\n'.join(
            f'K{n} [{i.tag}] {i.topic}：{i.text}' for n, i in enumerate(book.items, 1)))
    else:
        parts.append('知っていること：まだ無い。')
    if book.skills:
        parts.append('技（`skill` で名前を選ぶと、決まった手順を決まった引数のまま順に実行する）：\n' + '\n'.join(
            f'- {s.name}：{s.when}（{" → ".join(step_text(x) for x in s.steps)}）' for s in book.skills))
    if book.places:
        parts.append('このワールドの場所：\n' + '\n'.join(
            f'- {k}：x={v.get("x")} y={v.get("y")} z={v.get("z")}' + (f'（{v["note"]}）' if v.get('note') else '')
            for k, v in book.places.items()))
    return '\n\n'.join(parts)


def step_text(step) -> str:
    return f"{step['action']}({', '.join(json.dumps(a, ensure_ascii=False) for a in step.get('args', []))})"


def resolve(step, places) -> tuple[list | None, str]:
    """手順の引数の `@名前` を場所の座標で解決する。場所が無ければ (None, 名前)"""
    args = []
    for a in step.get('args', []):
        if isinstance(a, str) and a.startswith('@'):
            p = places.get(a[1:])
            if not isinstance(p, dict):
                return None, a[1:]
            args.extend([p.get('x'), p.get('y'), p.get('z')])
        else:
            args.append(a)
    return args, ''


# ---- 振り返り ----

ARG = {'anyOf': [{'type': 'string'}, {'type': 'number'}, {'type': 'boolean'}]}


def reflection_schema(actions: list[str]) -> dict:
    names = sorted(set(actions)) or ['none']
    return {
        'type': 'object',
        'properties': {
            'knowledge_add': {'type': 'array', 'maxItems': 6, 'items': {
                'type': 'object',
                'properties': {'topic': {'type': 'string'}, 'text': {'type': 'string'},
                               'tag': {'type': 'string', 'enum': TAGS}, 'check_id': {'type': 'string'}},
                'required': ['topic', 'text', 'tag', 'check_id'], 'additionalProperties': False}},
            'knowledge_change': {'type': 'array', 'maxItems': 6, 'items': {
                'type': 'object',
                'properties': {'id': {'type': 'string'}, 'tag': {'type': 'string', 'enum': CHANGE_TAGS},
                               'check_id': {'type': 'string'}},
                'required': ['id', 'tag', 'check_id'], 'additionalProperties': False}},
            'places': {'type': 'array', 'maxItems': 4, 'items': {
                'type': 'object',
                'properties': {'name': {'type': 'string'}, 'x': {'type': 'number'}, 'y': {'type': 'number'},
                               'z': {'type': 'number'}, 'note': {'type': 'string'}},
                'required': ['name', 'x', 'y', 'z', 'note'], 'additionalProperties': False}},
            'skills': {'type': 'array', 'maxItems': 3, 'items': {
                'type': 'object',
                'properties': {'name': {'type': 'string'}, 'when': {'type': 'string'},
                               'steps': {'type': 'array', 'maxItems': MAX_STEPS, 'items': {
                                   'type': 'object',
                                   'properties': {'action': {'type': 'string', 'enum': names},
                                                  'args': {'type': 'array', 'items': ARG}},
                                   'required': ['action', 'args'], 'additionalProperties': False}}},
                'required': ['name', 'when', 'steps'], 'additionalProperties': False}},
            'episode': {'type': 'string'},
            'memory': {'type': 'string'},
        },
        'required': ['knowledge_add', 'knowledge_change', 'places', 'skills', 'episode', 'memory'],
        'additionalProperties': False,
    }


@dataclass
class Applied:
    added: int = 0
    changed: int = 0
    downgraded: int = 0      # verified と書いたが、確かめた証拠が無く hypothesis に下げた数
    places: int = 0
    skills: int = 0
    rejected_skills: int = 0
    skill_paths: list = field(default_factory=list)
    episode: str = ''
    memory: str = ''
    conflicts: list = field(default_factory=list)


def merge(book: Workbook, r: dict, *, proven: set[str], actions: set[str], today: str | None = None) -> Applied:
    """振り返りの結果を作業場へ混ぜる（book を書き換える）。proven：この区切りで世界が true と答えた check_id"""
    today = today or datetime.now(JST).strftime('%Y-%m-%d')
    out = Applied()

    def verified_ok(tag, check):
        if tag != 'verified':
            return tag, ''
        if check and check in proven:
            return 'verified', check
        out.downgraded += 1
        return 'hypothesis', ''

    for c in r.get('knowledge_change', []):
        m = re.fullmatch(r'K(\d+)', c.get('id', '').strip())
        if not m or not 1 <= int(m[1]) <= len(book.items):
            continue
        item = book.items[int(m[1]) - 1]
        tag, check = verified_ok(c['tag'], c.get('check_id', '').strip())
        if (tag, check) != (item.tag, item.check):
            item.tag, item.check, item.date = tag, check, today
            out.changed += 1
    known = {(i.topic, i.text) for i in book.items}
    for a in r.get('knowledge_add', []):
        text, topic = a.get('text', '').strip(), a.get('topic', '').strip()
        if not text or (topic, text) in known:
            continue
        tag, check = verified_ok(a['tag'], a.get('check_id', '').strip())
        book.items.append(Item(topic, text, tag, check, today))
        known.add((topic, text))
        out.added += 1
    while len(book.items) > MAX_ITEMS:
        drop = next((i for i in book.items if i.tag == 'refuted'), book.items[0])
        book.items.remove(drop)
    for p in r.get('places', []):
        name = p.get('name', '').strip()
        if not name:
            continue
        book.places[name] = {'x': round(p['x']), 'y': round(p['y']), 'z': round(p['z']), 'note': p.get('note', '').strip()}
        out.places += 1
    while len(book.places) > MAX_PLACES:
        del book.places[next(iter(book.places))]
    for s in r.get('skills', []):
        name, steps = s.get('name', '').strip(), s.get('steps') or []
        if not name or not usable(Skill(name, '', steps), actions):
            out.rejected_skills += 1
            continue
        old = next((k for k in book.skills if k.name == name), None)
        if old is not None:
            old.when, old.steps = s.get('when', '').strip(), steps
        elif len(book.skills) < MAX_SKILLS:
            old = Skill(name, s.get('when', '').strip(), steps, skill_path(name))
            book.skills.append(old)
        else:
            out.rejected_skills += 1
            continue
        out.skills += 1
        if old.path not in out.skill_paths:
            out.skill_paths.append(old.path)
    out.episode = r.get('episode', '').strip()
    out.memory = r.get('memory', '').strip()
    return out


async def save(world, book: Workbook, applied: Applied, *, evidence: list[str]) -> Applied:
    """作業場へ書く。版が変わっていたらその1つは書かずに知らせる（ほかの書き手を上書きしない）"""
    async def put(path, content):
        status, r = await world.workspace_write(path, content, book.versions.get(path))
        if status == 200:
            book.versions[path] = r.get('version')
        else:   # 409 は版の食い違い（ほかの書き手）、それ以外は書けなかった
            applied.conflicts.append(f'{path}:{status}')

    if applied.added or applied.changed:
        await put(KNOWLEDGE, render_knowledge(book.items))
    if applied.places:
        await put(PLACES, json.dumps(book.places, ensure_ascii=False, indent=1))
    for s in book.skills:
        if s.path in applied.skill_paths:
            await put(s.path, json.dumps({'name': s.name, 'when': s.when, 'steps': s.steps}, ensure_ascii=False, indent=1))
    if applied.episode:
        await world.workspace_append(EPISODES, [{'at': datetime.now(JST).isoformat(timespec='seconds'),
                                                 'summary': applied.episode, 'evidence': evidence}])
    return applied
