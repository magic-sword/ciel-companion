// 世界APIの説明書（GET /docs）。ゲームが自分で書いて配る。シエルの中核はこれを読んで遊び方を知る。
// 操作の一覧は Mindcraft の命令の定義から作る（引数の型と説明は上流のまま）。
import '../vendor/mindcraft/src/agent/commands/index.js';   // 先に読む（actions.js と循環している）
import { actionsList } from '../vendor/mindcraft/src/agent/commands/actions.js';
import { queryList } from '../vendor/mindcraft/src/agent/commands/queries.js';
import { PREDICATES } from './checks.js';

// 世界APIでは使わない命令。体のLLMとの会話の制御・任意コード・作業場と重なる記憶・止める・その場で待つ操作（/stop を使う。止まった体はその場で待つ）
export const EXCLUDED = new Set(['!newAction', '!stop', '!stfu', '!restart', '!clearChat', '!goal', '!endGoal',
  '!startConversation', '!endConversation', '!rememberHere', '!goToRememberedPlace', '!savedPlaces', '!help', '!stay']);

export function allowedCommands(blocked = []) {
  const off = new Set([...EXCLUDED, ...blocked]);
  return [...queryList.map(c => ({ ...c, query: true })), ...actionsList.map(c => ({ ...c, query: false }))]
    .filter(c => !off.has(c.name));
}

const TYPES = { float: 'number', int: 'integer', BlockName: 'block', ItemName: 'item', BlockOrItemName: 'block or item', boolean: 'boolean', string: 'string' };

function command(c) {
  const params = Object.entries(c.params ?? {});
  const sig = params.map(([name, p]) => `${name}: ${TYPES[p.type] ?? p.type}`).join(', ');
  const lines = [`- \`${c.name.slice(1)}(${sig})\` ${c.description}`];
  for (const [name, p] of params) {
    const domain = p.domain ? ` 範囲 ${p.domain[2]?.[0] ?? '['}${p.domain[0]}, ${p.domain[1]}${p.domain[2]?.[1] ?? ')'}` : '';
    lines.push(`  - ${name}：${p.description}${domain}`);
  }
  return lines.join('\n');
}

export function worldDocs({ blocked = [], owner = null, world = null, version = '' } = {}) {
  const commands = allowedCommands(blocked);
  const queries = commands.filter(c => c.query).map(command).join('\n');
  const actions = commands.filter(c => !c.query).map(command).join('\n');
  const predicates = Object.entries(PREDICATES).map(([name, p]) => `- \`${name}\` ${p.about}。例：\`${p.args}\``).join('\n');
  return `# Minecraft（Java版 ${version}）

あなたはこのワールドにプレイヤーとして入っている体を動かす。${owner ? `持ち主（博士）のプレイヤー名は \`${owner}\`。` : ''}ワールドの識別は \`${world ?? '不明'}\`。

## 進め方

1. \`POST /join\` で体を受け持つ。返ったトークンを \`Authorization: Bearer <token>\` で送る。
2. \`GET /observe\` で今の様子を見る。座標・持ち物・近くの物・博士の居場所（owner_seen）・博士が指した場所・直前の操作の結果が入る。
3. \`POST /act\` で操作を1つ送る。長い操作は受け付けたらすぐ \`action_id\` を返す。\`wait_ms\` を付けると、その間だけ終わりを待つ。
4. \`GET /events?after=<番号>&wait_ms=<ミリ秒>\` で、操作の終わり・被ダメージ・死亡・チャットなどを順に読む。
5. 止めたいときは \`POST /stop\`。止まったと確かめてから返る。止まった体はその場で待つ。
6. 確かめたいことは \`POST /check\` で世界に判定させる。作業場に「確かめた」と書くときは、その \`check_id\` を添える。
7. 終わったら \`POST /leave\`。体はその場で待つ。

操作は前の操作が終わる前に送ると、前の操作を止めて置き換える。同時に2つは動かない。

## 操作（POST /act）

\`{"action": "collectBlocks", "args": ["oak_log", 8]}\` の形で送る。引数は下の順。文字はブロック・持ち物のIDで書く（oak_log、cobblestone など）。

### 調べる（すぐ答えが返る）

${queries}

### 動く

${actions}

\`obtainItem\` は、材料・道具・作業台・精錬を含む手順を体が計算して順に進める。方法を選ぶ必要があると、結果の文に選択肢が書かれるので \`chooseOption\` で選ぶ。

## 出来事（GET /events）

- \`action_accepted\`・\`action_started\`・\`action_done\`：操作の受付・開始・終わり。\`action_done\` の \`output\` が操作の結果の文。
- \`hurt\`・\`died\`・\`owner_died\`：被ダメージ・倒れた・博士が倒れた。
- \`chat\`：ゲーム内のチャット。\`owner: true\` なら博士の発言。
- \`body_message\`：体の自動の動き（敵から身を守る・引っかかりを外す等）が操作を中断したときの知らせ。どうするかは自分で決める。
- \`night\`・\`day\`・\`weather\`・\`player_joined\`・\`player_left\`・\`base_set\`・\`built\`。

## 確かめる（POST /check）

\`{"predicate": "inventory_at_least", "args": {"item": "oak_log", "count": 8}}\`。結果は \`true\`・\`false\`・\`unknown\`（見えない・読み込まれていない）。

${predicates}

## 作業場（/workspace）

あなたが覚えておくためのファイル。テキストが正本。

- \`game/...\`：Minecraftのどのワールドでも使える技・事実・失敗（例：\`game/KNOWLEDGE.md\`、\`game/skills/stone_pickaxe.json\`）。
- \`world/...\`：このワールドだけのこと。場所・拠点・置いた物・細かい出来事（例：\`world/PLACES.md\`、\`world/EPISODES.jsonl\`）。

\`GET /workspace\` で一覧、\`GET /workspace/<path>\` で中身と版。書き換えは \`PUT /workspace/<path>\` に \`{"content": "...", "base_version": "<読んだ版。新しく作るときは null>"}\`。版が違えば断られるので読み直す。\`.jsonl\` へは \`POST /workspace/<path>\` に \`{"records": [{...}]}\` で追記できる。拡張子は .md・.jsonl・.json、1ファイル256KBまで。

## 決まり

- 任意のコードは動かせない。上の操作だけ。
- このワールドには守る建物は無い。自由に遊んでよい（博士の許可）。
`;
}
