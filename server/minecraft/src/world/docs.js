// 世界APIの説明書（GET /docs）。ゲームが自分で書いて配る。シエルの中核はこれを読んで遊び方を知る。
// 操作の一覧は Mindcraft の命令の定義から作る（製作と照会の数量の単位は世界APIで補足）。
import '../vendor/mindcraft/src/agent/commands/index.js';   // 先に読む（actions.js と循環している）
import { actionsList } from '../vendor/mindcraft/src/agent/commands/actions.js';
import { queryList } from '../vendor/mindcraft/src/agent/commands/queries.js';
import { PREDICATES } from './checks.js';

// 世界APIでは使わない命令。体のLLMとの会話の制御・任意コード・作業場と重なる記憶・止める・その場で待つ操作（/stop を使う。止まった体はその場で待つ）
export const EXCLUDED = new Set(['!newAction', '!stop', '!stfu', '!restart', '!clearChat', '!goal', '!endGoal',
  '!startConversation', '!endConversation', '!rememberHere', '!goToRememberedPlace', '!savedPlaces', '!help', '!stay']);

export function allowedCommands(blocked = [], craftItems = false, inSkill = false) {
  const off = new Set([...EXCLUDED, ...blocked]);
  return [...queryList.map(c => ({ ...c, query: true })), ...actionsList.map(c => ({ ...c, query: false }))]
    .filter(c => !off.has(c.name))
    .flatMap(c => {
      if (!craftItems || c.name !== '!craftRecipe') return [c];
      const variants = inSkill ? [c] : [];
      if (!off.has('!craftItems'))
        variants.push({ ...c, name: '!craftItems', params: { item: c.params.recipe_name, quantity: c.params.num } });
      return variants;
    });
}

const TYPES = { float: 'number', int: 'integer', BlockName: 'block', ItemName: 'item', BlockOrItemName: 'block or item', boolean: 'boolean', string: 'string' };

function command(c) {
  if (c.name === '!getCraftingPlan')
    return '- `getCraftingPlan(targetItem: string, quantity: integer)` 製作前の照会。追加で欲しい個数を指定すると、手持ちの材料で作れる例では各工程の製作回数と産出数を、ほかは標準レシピの見積もりを返す。';
  if (c.name === '!craftItems')
    return '- `craftItems(item: item, quantity: integer)` 手持ちの材料で指定した品を追加で quantity 個作る。製作はこの品だけ。1回分の産出数の倍数に切り上げる。';
  if (c.name === '!craftRecipe')
    return '- `craftRecipe(recipe_name: item, num: integer)` 指定したレシピを num 回製作する。1回で複数個できる品もある。';
  const params = Object.entries(c.params ?? {});
  const sig = params.map(([name, p]) => `${name}: ${TYPES[p.type] ?? p.type}`).join(', ');
  const signature = `- \`${c.name.slice(1)}(${sig})\` `;
  if (c.name === '!goToCoordinates')
    return signature + '指定座標へ移動する。closeness は許容距離（0以上）。0は指定マスを目指し、1は隣のマスでも移動を終える。結果に終了時の足元のマスが入る。';
  if (c.name === '!placeHere')
    return signature + '操作開始時の足元のマス（現在の座標の各軸を切り下げた位置）にブロックや松明を1個置く。設置中に体が移動することがある。';
  const lines = [signature + c.description];
  for (const [name, p] of params) {
    const domain = p.domain ? ` 範囲 ${p.domain[2]?.[0] ?? '['}${p.domain[0]}, ${p.domain[1]}${p.domain[2]?.[1] ?? ')'}` : '';
    lines.push(`  - ${name}：${p.description}${domain}`);
  }
  return lines.join('\n');
}

export function worldDocs({ blocked = [], craftItems = false, owner = null, world = null, version = '' } = {}) {
  const commands = allowedCommands(blocked, craftItems);
  const queries = commands.filter(c => c.query).map(command).join('\n');
  const itemMode = commands.some(c => c.name === '!craftItems');
  const actions = commands.filter(c => !c.query).map(command).join('\n');
  const obtain = commands.some(c => c.name === '!obtainItem')
    ? '\n\n`obtainItem` は、材料・道具・作業台・精錬を含む手順を体が計算して順に進める。方法を選ぶ必要があると、結果の文に選択肢が書かれるので `chooseOption` で選ぶ。'
    : '';
  const predicates = Object.entries(PREDICATES).map(([name, p]) => `- \`${name}\` ${p.about}。例：\`${JSON.stringify(p.args)}\``).join('\n');
  return `# Minecraft（Java版 ${version}）

あなたはこのワールドにプレイヤーとして入っている体を動かす。${owner ? `持ち主（博士）のプレイヤー名は \`${owner}\`。` : ''}ワールドの識別は \`${world ?? '不明'}\`。

## 進め方

1. \`POST /join\` で体を受け持つ。本文の \`{"exclude": ["obtainItem"]}\` で、この受け持ちで使わない操作を外せる。返ったトークンを \`Authorization: Bearer <token>\` で送る。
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

${actions}${obtain}

## 出来事（GET /events）

- \`action_accepted\`・\`action_started\`・\`action_done\`：操作の受付・開始・終わり。\`action_done\` の \`output\` が操作の結果の文。
- \`hurt\`・\`died\`・\`owner_died\`：被ダメージ・倒れた・博士が倒れた。
- \`chat\`：ゲーム内のチャット。\`owner: true\` なら博士の発言。
- \`body_message\`：体の自動の動き（敵から身を守る・引っかかりを外す等）が操作を中断したときの知らせ。どうするかは自分で決める。
- \`skill_started\`・\`skill_done\`：技のスクリプトの開始・終わり。\`skill_done\` に \`ok\`・\`result\`（main の戻り値）・\`error\`・\`line\`（誤りの行）・\`logs\`・\`acts\`（送った操作の数）が入る。技の中の操作の \`action_done\` には \`in_skill\` が付く。
- \`night\`・\`day\`・\`weather\`・\`player_joined\`・\`player_left\`・\`base_set\`・\`built\`。

## 確かめる（POST /check）

\`{"predicate": "inventory_at_least", "args": {"item": "oak_log", "count": 8}}\`。結果は \`true\`・\`false\`・\`unknown\`（見えない・読み込まれていない）。

${predicates}

## 作業場（/workspace）

あなたが覚えておくためのファイル。テキストが正本。

- \`game/...\`：Minecraftのどのワールドでも使える技・事実・失敗（例：\`game/KNOWLEDGE.md\`、\`game/skills/stone_pickaxe.js\`）。
- \`world/...\`：このワールドだけのこと。場所・拠点・置いた物・細かい出来事（例：\`world/PLACES.md\`、\`world/EPISODES.jsonl\`）。

\`GET /workspace\` で一覧、\`GET /workspace/<path>\` で中身と版。書き換えは \`PUT /workspace/<path>\` に \`{"content": "...", "base_version": "<読んだ版。新しく作るときは null>"}\`。版が違えば断られるので読み直す。\`.jsonl\` へは \`POST /workspace/<path>\` に \`{"records": [{...}]}\` で追記できる。拡張子は .md・.jsonl・.json と、技の .js。1ファイル256KBまで。

## 技のスクリプト（POST /run）

何度も行う手順は、JavaScript の技にして作業場の \`game/skills/<名前>.js\` に置ける（名前は英小文字・数字・_ で3〜40文字）。\`POST /run\` に \`{"skill": "<名前>", "args": {...}}\` を送ると動き、すぐ \`run_id\` が返る。終わりは出来事 \`skill_done\` で届く。動いている技は、\`/stop\`・次の操作・次の技で止まる。

\`\`\`js
// when: 原木から作業台を作るとき
// args: wood
async function main(args) {
  const wood = args.wood ?? 'oak';
  const got = await act('collectBlocks', \`\${wood}_log\`, 1);
  if (!got.changed[\`\${wood}_log\`]) return \`原木が取れない：\${got.output}\`;
  await act('craftRecipe', \`\${wood}_planks\`, 1);
  const r = await act('craftRecipe', 'crafting_table', 1);
  log(r.output);
  return (await check('inventory_at_least', { item: 'crafting_table', count: 1 })).result;
}
\`\`\`

${itemMode ? '技の中では craftItems(品名, 追加個数) と、上の例の craftRecipe(品名, 製作回数) の両方を使える。\n' : ''}- 1行目の \`// when:\` に使う場面、2行目の \`// args:\` に引数の名前（なければ空）を書く。\`async function main(args)\` の戻り値が結果になる。
- 使えるのは次だけ（ファイル・ネットワーク・import は無い）。
  - \`await act(名前, ...引数)\`：上の操作を1つ行い、終わるまで待つ。\`{ok, output, changed}\` が返る。\`ok\` は操作が最後まで走ったかで、作れた・取れたかではない。作れなかった理由は \`output\` の文に書かれる。\`changed\` は持ち物の増減（例 \`{"oak_planks": 4, "oak_log": -1}\`）で、欲しい物が増えたかはこれで確かめる。調べる操作は \`output\` が答え。
  - \`await observe()\`：\`GET /observe\` と同じ様子（\`pos\`・\`inventory\` など）。
  - \`await check(述語, 引数)\`：\`POST /check\` と同じ。\`{result, observed}\`。
  - \`await place(名前)\`：このワールドの作業場の場所（\`world/places.json\`）の座標 \`{x, y, z}\`、無ければ \`null\`。技に座標を書かず、場所の名前で受け取る。
  - \`await sleep(ミリ秒)\`（30秒まで）、\`log(...)\`（40行まで）。
- 1回の技は180秒・操作200回まで。誤りは \`skill_done\` の \`error\` と \`line\` で分かるので、読んで直す。
- 書くときに文法を確かめる。誤りがあれば \`PUT\` が \`bad_skill_code\` で断る。

## 決まり

- コードは技のスクリプトとしてだけ動く。体へは上の操作でだけ働きかける。
- このワールドには守る建物は無い。自由に遊んでよい（博士の許可）。
`;
}
