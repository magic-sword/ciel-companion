"""ゲームとワールドの作業場（docs/project/system-redesign-ja.md の段4、docs/games/world-api-ja.md の作業場）。

判断ループ（world_loop.py）が、遊び・作業の区切りの振り返りで書き、次の文脈の始めに読む。置き場所は世界の側（/workspace）。

- game/KNOWLEDGE.md：どのワールドでも使う技・事実・信念。話題ごとの見出しの下に `- [タグ] 文（日付）`。
  タグは verified（世界の /check で確かめた。check_id を添える）・fact・mistake・hypothesis・refuted（誤りと分かった。消さずに残す）。
- game/skills/<名前>.js：技のスクリプト（世界の説明書の「技のスクリプト」）。判断ループが遊び・作業の途中で書き、直す。
  頭の `// when:`・`// args:` を読んで、名前・使う場面・引数を固定の指示に載せる。場所は座標でなく place(名前) で受け取る。
- world/places.json：このワールドの場所（名前→座標）。別のワールドへは持ち越さない。
- world/EPISODES.jsonl：振り返りごとの出来事（追記だけ）。

`verified` は、その区切りで世界が true と答えた check_id があるときだけ書く。無ければ hypothesis に下げる。
"""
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
MAX_ADDITIONS = 6     # 振り返りと遊びのメモを合わせた区切りごとの上限
MAX_SKILLS = 30
MAX_PLACES = 30
SKILL_NAME = re.compile(r'^[a-z][a-z0-9_]{2,39}$')   # 世界の側（src/world/skills.js）と同じ
SKILL_REPEAT = 3       # 同じ技を同じ引数でこの回数続けて選んだら、実行せずに知らせる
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
    args: list
    path: str = ''


@dataclass
class Workbook:
    items: list[Item] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)
    places: dict = field(default_factory=dict)
    versions: dict = field(default_factory=dict)   # path → 読んだ版（新しく作るときは None）
    available: bool = False
    sources: dict[str, str] = field(default_factory=dict, repr=False)  # skill path → current source, never in render


@dataclass
class SkillChange:
    """Keep the pre-edit source through consecutive repairs until a run returns normally."""
    original: str
    version: str
    failed: bool = False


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
    return f'{SKILLS}/{name}.js'


def skill_info(code: str) -> tuple[str, list[str]]:
    """技のスクリプトの頭の行から、使う場面と引数の名前"""
    when = re.search(r'^//[ \t]*when:[ \t]*(.+)$', code or '', re.M)
    args = re.search(r'^//[ \t]*args:[ \t]*(.*)$', code or '', re.M)
    return (when[1].strip() if when else ''), ([a.strip() for a in args[1].split(',') if a.strip()] if args else [])


def skill_argument_counts(book: Workbook, name: str, version, args: dict) -> dict:
    """Compare names with the exact source that ran. Declarations do not prove use."""
    path = skill_path(name)
    if not version or book.versions.get(path) != version or path not in book.sources:
        return {}
    _, names = skill_info(book.sources[path])
    return dict(declared_args=len(set(names)), undeclared_args=len(args.keys() - set(names)))


def skill_code(when: str, args: list[str], code: str) -> str:
    """Prefer structured names, falling back to the script's leading declaration."""
    body = (code or '').lstrip('\r\n')
    body = re.sub(r'\A//[ \t]*when:.*(?:\n|\Z)', '', body)
    header = re.match(r'//[ \t]*args:(.*)(?:\n|\Z)', body)
    if header:
        if not args:
            names = [name.strip() for name in header[1].split(',')]
            if all(name.replace('$', '_').isidentifier() for name in names):
                args = names
        body = body[header.end():].lstrip('\r\n')
    when = ' '.join((when or '').split())
    return f'// when: {when}\n// args: {", ".join(args)}\n{body.rstrip()}\n'


def edit_skill(code: str, edits: list[dict]) -> str:
    """Apply non-overlapping, inclusive line ranges from the same numbered read."""
    lines = code.splitlines(keepends=True)
    if not edits:
        raise ValueError('empty_edits')
    pieces = []
    cursor = 0
    for edit in sorted(edits, key=lambda e: e['start']):
        start, end = edit['start'], edit['end']
        if type(start) is not int or type(end) is not int or not cursor < start <= end <= len(lines):
            raise ValueError('bad_line_range')
        pieces.extend(lines[cursor:start - 1])
        replacement = edit['code']
        if replacement:
            pieces.append(replacement if replacement.endswith('\n') else replacement + '\n')
        cursor = end
    updated = ''.join(pieces + lines[cursor:])
    if skill_info(updated) != skill_info(code):
        raise ValueError('changed_signature')
    if updated == code:
        raise ValueError('unchanged')
    return updated


def skill_name_ok(name: str, actions: set[str]) -> bool:
    """技の名前：英小文字・数字・_、操作の名前と紛れない"""
    return bool(SKILL_NAME.match(name or '')) and name not in actions and name not in {a.lower() for a in actions}


async def load(world, *, skills=True) -> Workbook:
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
    if not skills:
        return book
    for path in sorted(p for p in files if p.startswith(SKILLS + '/') and p.endswith('.js'))[:MAX_SKILLS]:
        name = path[len(SKILLS) + 1:-3]
        if not SKILL_NAME.match(name):
            continue
        r = await world.workspace_read(path)
        when, args = skill_info(r.get('content') or '')
        book.skills.append(Skill(name, when, args, path))
        book.sources[path] = r.get('content') or ''
        book.versions[path] = r.get('version')
    return book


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
        parts.append('技（自分で書いたスクリプト。`skill` で名前と引数を渡すと動く。中身は `read_skill` で読める）：\n' + '\n'.join(
            f'- {s.name}({", ".join(s.args)})：{s.when}' for s in book.skills))
    else:
        parts.append('技：まだ無い。')
    if book.places:
        parts.append('このワールドの場所：\n' + '\n'.join(
            f'- {k}：x={v.get("x")} y={v.get("y")} z={v.get("z")}' + (f'（{v["note"]}）' if v.get('note') else '')
            for k, v in book.places.items()))
    return '\n\n'.join(parts)


# ---- 振り返り ----

def reflection_schema() -> dict:
    return {
        'type': 'object',
        'properties': {
            'knowledge_add': {'type': 'array', 'maxItems': MAX_ADDITIONS, 'items': {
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
            'episode': {'type': 'string'},
            'memory': {'type': 'string'},
        },
        'required': ['knowledge_add', 'knowledge_change', 'places', 'episode', 'memory'],
        'additionalProperties': False,
    }


@dataclass
class Applied:
    added: int = 0
    changed: int = 0
    downgraded: int = 0      # verified と書いたが、確かめた証拠が無く hypothesis に下げた数
    places: int = 0
    episode: str = ''
    memory: str = ''
    conflicts: list = field(default_factory=list)


def merge(book: Workbook, r: dict, *, proven: set[str], today: str | None = None) -> Applied:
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
    if applied.episode:
        await world.workspace_append(EPISODES, [{'at': datetime.now(JST).isoformat(timespec='seconds'),
                                                 'summary': applied.episode, 'evidence': evidence}])
    return applied
