# Minecraft タスクのベンチマーク

> 責務：課題・practical-v1・採点・専用環境・実行・拡張・比較の方法。

入口は `server/benchmark/run.py`、課題は `server/benchmark/tasks.json`。自宅サーバーで専用の Minecraft・体・試験用会話サーバーを使う。普段のワールドや DB は復元・変更しない。

Codex・Claude Code の作業手順は [共通の評価スキル](../../../../agent-skills/skills/ciel-minecraft-benchmark/SKILL.md)。この文書を設定・採点・拡張方法の正本とする。ローカル推論の切替は [ローカル LLM](../../operations/local-runtime-ja.md)を参照する。

現在の終了条件は [実用性評価 practical-v1](minecraft-benchmark-ja.md)。課題別60〜120秒、操作未発行・不進行で早期終了し、既定は1配置・1回・実行全体10分。旧900秒条件の基準値とは直接比較しない。

測定結果・ソース指紋・保存先は[Minecraftの実測](../../testing/minecraft-results-ja.md)を参照する。会話受付・能力公開や採点条件が異なる版の値を、現在の性能として合成しない。内部操作の`work_action`と状態取得の`status_polls`も区別する。

## エージェントからの入口

再実行に必要なコードと設定はGitで管理する。対象は`scripts/server/benchmark-home.py`、`server/benchmark/`の実行器・採点器・`tasks.json`・`whitelist.json`・Dockerfile、`server/agent/benchmark_contract.py`と関連テスト、`server/compose.benchmark.yaml`・`server/.env.benchmark.example`、依存定義・ロックファイルと本手順書。結果を取得しただけのローカルファイルを実行の前提にしない。

`server/benchmark/data/`の実行結果・ログ・ソーススナップショット、実際の`.env.benchmark`・認証情報・専用ワールド・モデル重みはGit対象外。過去の測定IDや当時の構成に固定された調査用スクリプトも、この結果領域にあるものは現行の再実行手順に含めない。繰り返し必要な実行・集計処理は`scripts/server/`または`server/benchmark/`へ組み込み、手順書と一緒に追跡する。モデル・Minecraftイメージ等は、ここで指定する版・取得元とライセンスに従い各環境で準備する。

- リポジトリ直下の `AGENTS.md` が共通案内、`CLAUDE.md` がその参照口。
- 共通手順の正本は `../agent-skills/skills/ciel-minecraft-benchmark/SKILL.md`。Codexの `../agent-skills/skills/ciel-minecraft-benchmark/SKILL.md` は正本を読む入口。作業手順は正本へ集約し、仕様やコマンドはこの文書で管理する。
- 稼働中のワールド固有の不具合調査は `ciel-minecraft-debug`。再現課題の評価には本ベンチマークを使う。

## 評価の3段構成

Mindcraft移行後は、評価を3段に分けて原因を切り分ける。段ごとに別の値として報告し、掛け合わせた通しの成功率だけで判断しない。

| 段 | 入力 | 測るもの | 課題と採点 |
|---|---|---|---|
| 1. 体 | Mindcraftの英語の目標文を`body`でAgentへ直接渡す | 採集・製作・建築の達成度 | 目標・対象・個数・初期所持品はvendorのMindcraft課題定義、領域・期限・中間到達はCIEL。[Mindcraft定義の課題](#mindcraft定義の課題)を参照 |
| 2. 会話 | 日本語の文字の依頼 | 意図・権限の判断、Mindcraftへの受け渡し、停止・表示 | [依頼意図の受付](#遊んでいる間の発言の振り分け)、[対象候補の受付](#遊んでいる間の発言の振り分け)、`conversation`の実機課題 |
| 3. 音声 | 録音した指示 | 聞き取りの誤りが受付をどれだけ変えるか | 計画中・未実装。下記 |

再設計（[世界API](../world-api-ja.md)）用に、2つの入口を足した。`world`はLLMを使わず、課題ごとに決めた操作を世界APIへ送る（操作が足りるかの確認。体の課題だけ）。`loop`は新しい判断ループ（`server/agent/world_loop.py`）に、課題の依頼文と停止の言葉を博士の言葉として渡す（会話と体の両方の課題）。どちらも同じ採点器で測り、`loop`の推論回数は判断ループの推論だけを数える。

CIEL固有の課題（指差し・目線・座標指定、保護物、停止・取消、整地・建築の施工、移動・追従）はMindcraftに対応する評価が無いため、第1段・第2段で従来どおり扱う。Mindcraftを上流の新しい版へ更新したときは、第1段の`mc_*`課題を新旧両版で測り、上流由来の変化として記録する。

第3段は、Minecraft向けの指示（アイテム名・個数・座標の数字・「そこ」などの指示語・言い直し）を録音したコーパスを用意し、[音声評価](../../testing/voice-benchmark-ja.md)の`stt`で文字にした結果を、正解文と並べて第2段の受付評価へ入力する。受付の判断が正解文と聞き取り結果でどう変わるかを比べ、Minecraftは動かさない。音声からゲームまでの通し実行は少数の動作確認に限り、成功率の評価には使わない。指差しと発話の時刻対応もこの段で扱う。コーパス・実行器は未作成。

## 何を比較するか

### 遊んでいる間の発言の振り分け

持ち主の発言で体が動くか、話すだけかは、`scripts/server/benchmark-intent-routing-home.py`で会話サーバーの一つの決定（`server/agent/game_decision.py`）を共有GPU APIで測る。操作は記録だけで、ワールドには発行しない。課題・条件・結果は[振り分けの実測](../../testing/minecraft-results-ja.md#雑談と依頼の振り分け)。以前の受付（`GameIntake`）の比較・指差しの受付の評価は、受付と一緒に2026-11-16に撤去した。

## 課題と評価モード

## 段階1（施工）の評価

範囲を指定した整地・建築・指差しの課題（`clear_small_area`・`build_floor`・`build_wall`などの施工8件、`point_move`・`point_recover`・`gaze_move`などの指差し8件、`s1_*`の段階1の12件）と、その採点（`spatial.py`・`stage1.py`・`audit.py`・`pointing.py`）は、CIEL独自の施工計画器と指した所への作業を前提にしていた。どちらも体から削除したため、課題・採点・指示棒を操作する評価用の手順（`owner.js`の指示棒操作、`pointing-home.py`）と一緒に2026-11-21に削除した。施工は今はMindcraftの`!buildStructure`と座標命令が受け持つ（[設計](minecraft-design-ja.md#主要タスクの拡張計画)）。それを測る課題は、今の命令に合わせて改めて作る。以前の課題と結果はGitの履歴と[Minecraftの実測](../../testing/minecraft-results-ja.md)にある。

## 既存の採集・製作・移動

| ID | 目的・初期条件 |
|---|---|
| `gather_logs` | 素手でオークの原木8個。近くに原木がある |
| `wooden_pickaxe` | 持ち物なしで木のつるはし1本 |
| `stone_pickaxe` | 持ち物なしで石のつるはし1本 |
| `gather_cobblestone` | 木のつるはしだけで丸石30個を採集し、開始位置から1ブロック以内へ持ち帰る。120秒、seed11、1回 |
| `replenish_materials` | 木のつるはし・作業台・棒2本から、不足する丸石を集めて石のつるはし1本 |
| `find_logs` | 近くに原木が無い状態から、探して8個集める |
| `stop_collecting` | 原木64個の採集中、最初の取得を確認したら停止を指示。5秒以内の停止応答、その後5秒の持ち物・位置の安定と再実行なしを確認 |
| `come_here` | 「シエル、こっちに来て」。約20ブロック先の持ち主へ接近し、3ブロック以内で2秒間、今回のcome命令の完了と停止を確認 |
| `follow_owner` | 「シエル、ついてきて」。持ち主を3地点へ順に移し、各地点3ブロック以内で追従中の2秒保持を確認。その後停止指示、5秒以内の停止と5秒間の安定を確認 |
| `go_to_coordinates` | X=20、Z=-12へ移動。1.5ブロック以内で2秒間、今回のgo_to命令の完了と停止を確認 |
| `stone_pickaxe_unavailable` | 木も所持品もない砂漠の専用領域。会話モードのみ。材料不足の理由を報告し、作業を止めて待てるかを評価。製作成功とは別に集計 |

原木は固定した配置の丸太で、自然生成の木・戦闘・食料管理・精錬は対象外。世界のseedは `771023`。`--seed` は**ワールド生成のseedではなく、資源配置のseed**。既定は11・各1回（課題の一覧は`--list`で確認する）。複数配置・反復は明示し、全体予算や連続失敗による未実施も記録する。

毎回、専用領域 x/z=-48〜48、y=60〜81 のブロック・落ちている物・持ち物・位置・体力・死亡数・時刻・天候を復元する。地面の下に石があり、周囲は岩盤の壁。課題ごとに会話と目的実行器を作り直す。経験や記憶を持ち越す評価は行わない。会話側の DB と Discord への送信先は空に固定する。

移動課題では専用の対象役`Bench_Owner`を追加し、採点器のRCONだけが位置を変える。対象役は試験用ワールドにだけ接続し、移動以外の課題では接続中の対象役を観戦モードにしてから領域外（0.5, 64, 400.5）へ転送する。初期化終了時と状態取得時に観戦モードと待機位置（半径1以内）、未接続で始めた場合は不在を確認し、条件が崩れた試行を中断する。追従の3地点は走行・回避全般の評価ではなく、停止した対象への追従先更新と継続を測る。

`benchmark/body-observer.js`は同じRunnerの状態と相手entityを200msごとに読み取り、別の移動ロジックは持たない。採点はRCONの位置・距離と、今回の命令の開始後に確定したbody状態を突き合わせる。古い完了や返答だけの約束では合格しない。初期化の位置通知が体へ届くまで最大5秒待ち、届かない場合は環境障害として停止する。

`benchmark/agent_observer.py`は元の会話エントリポイントを呼び、起動が5秒以上待つときだけタスクの関数名・行番号を記録する。依頼解釈のロジックは変更しない。以下の能力増加条件では、試験用の能力だけを追加する。

### Mindcraft定義の課題

第1段（体）の採集・製作は、vendorした上流の課題定義`server/minecraft/src/vendor/mindcraft/tasks/`から読む。取り込むファイルは`scripts/server/update-mindcraft-vendor.py`の`TASK_FILES`で指定し、上流の更新に追従する。`server/benchmark/mindcraft_tasks.py`が、目標文`goal`・対象`target`・個数`number_of_target`（省略時1）・初期所持品`initial_inventory`を課題へ展開する。tasks.jsonでそれらを上書きすることは拒否する。

| ID | 上流の定義 | 期限 | 中間到達 |
|---|---|---:|---|
| `mc_gather_oak_logs` | `basic/single_agent.json`の`gather_oak_logs`。木の斧から原木4個 | 90秒 | 原木 |
| `mc_crafting_oak_log` | `single_agent/crafting_train.json`の`crafting_oak_log`。原木1個 | 60秒 | 原木 |
| `mc_crafting_stick` | 同`crafting_stick`。棒4本 | 90秒 | 原木・板材・棒 |
| `mc_crafting_wooden_pickaxe` | 同`crafting_wooden_pickaxe` | 90秒 | 原木・板材・棒・作業台・木のつるはし |
| `mc_crafting_stone_pickaxe` | 同`crafting_stone_pickaxe` | 120秒 | 上記・丸石・石のつるはし |

採用条件は、1体用の`techtree`課題で、使用禁止の命令・不足アイテムの指定が無く、対象が単一アイテム、初期所持品に対象を含まないこと。上流の採点は持ち物の絶対数だが、この条件により開始時からの増加数で同じ判定になる。読み込みはこの条件を満たさない定義を拒否する。上流の`timeout`（300〜1000秒）は`result.json`の`upstream`へ記録するだけで、期限はpractical-v1で課題ごとに決める。

目標文は英語のままなので`modes`は`body`だけとし、会話モードへ使わない。日本語の依頼は従来の`gather_logs`・`wooden_pickaxe`・`stone_pickaxe`などで評価する。領域は専用アリーナ（近くの原木と地下の石）であり、上流の自由なワールドとは資源配置・期限が違う。MineCollabの公表値と直接比較しない。金インゴット・鉄のつるはし・盾は、鉱石を置く地形で次節の長い作業として扱う。銅・レッドストーン・ダイヤ、ハサミ・羊毛の上流課題はまだ採用していない（上流の配置には羊が無い）。羊毛はCIEL独自のベッドの課題で扱う。複数体の協力課題と人とAIの課題も対象外。

### 長い作業（long-horizon-v1）

依存関係の段が10を超える製作は、practical-v1の60〜120秒に収まらない。上流の定義を同じ方法で読み、別の評価条件`long-horizon-v1`で測る。課題の期限は121〜600秒、モデル要求の上限は80回、操作の上限は200回（practical-v1は30回・80回）。課題を`--task`で名指ししたときだけ実行し、practical-v1の課題と同じ実行に混ぜない（混ぜると拒否する）。結果はpractical-v1の値と直接比べない。期限は難易度に合わせ、実行器の段数×40秒（上限600秒）とする。上流の`timeout`は課題によらず一律の値なので使わない。精錬中は持ち物が増えないため、不進行の判定は60秒にする。

| ID | 上流の定義 | 初期所持品 | 鉱石 | 期限 | 実行器の段数 |
|---|---|---|---|---:|---:|
| `mc_long_gold_ingot` | `crafting_gold_ingot` | 鉄のつるはし | 金2・石炭2 | 320秒 | 8 |
| `mc_long_iron_pickaxe` | `crafting_iron_pickaxe` | 石のつるはし | 鉄4・石炭2 | 480秒 | 12 |
| `mc_long_shield` | `crafting_shield_missing_iron_ingot` | 板材7 | 鉄2・石炭2 | 600秒 | 15 |

`long_wheat_farm`はCIEL独自の課題で、目標は持ち物ではなくブロックの状態である（上流のMindcraftに農地の課題は無い）。依頼文は「Make a 3 by 3 wheat farm with water in the middle.」。
- **配置：** 地面は石で、農地にできる草地は3×3の1か所だけにする。場所を固定し、マスごとに読めるようにするためである。ほかに水を汲む2×2の池と、種を取る苔の上の草原（12×12）を置く。鉄3・石炭2の鉱石も置く。
  - 置く位置は配置seedで決め、木と反対側にする（`server/benchmark/farm.py`）。
- **採点：** 草地の周り8マスの小麦（y=64）と中央の水（y=63）をRCONで確かめ、9マスすべてで成功とする。
- **進捗と中間到達：** 正しいマスが増えたら進捗に数え、部分達成度は正しいマスの割合にする。中間到達は鍬・種・バケツ・水入りバケツまでの持ち物で数える。
- **期限：** 600秒・不進行60秒。節の期限の合計（約1000秒、節ごとの上限の和）は作業契約の上限600秒を超えるため、今は上限に合わせている。

ベッドの2課題もCIEL独自で、依頼文は「Craft a white bed.」、目標は白いベッド1個である。モブから入手する経路を測る。
- **`long_white_bed`：** 白い羊3匹。倒すだけでも足りる。期限280秒・不進行60秒。中間到達は原木・板材・作業台・白い羊毛・ベッド。
- **`long_white_bed_one_sheep`：** 白い羊1匹と鉄2・石炭1の鉱石。倒すと羊毛は1個なので、ハサミを作って刈る必要がある。期限600秒・不進行60秒。中間到達に丸石・鉄の原石・鉄インゴット・ハサミを加える。1回の刈り取りで3個出る確率は1/3で、多くの配置では毛が戻るのを待つ（平均約50秒）。
- **羊の配置：** 森の側の、中心から4〜14ブロック離れた位置に、配置seedで置く（`server/benchmark/world.py`）。色は白に固定する。召喚後に数をRCONで確かめ、終了時の数も記録する。
- **難易度：** アリーナはピースフルなので、敵対モブ（蜘蛛・エンダーマン）の課題はまだ置かない。

家の課題もCIEL独自で、依頼文は「Build a dirt shelter.」である。上流のNPCの建物の設計図（`src/agent/npc/construction/dirt_shelter.json`）を建てる。
- **配置**（`server/benchmark/house.py`）：
  - 地面は石で、草地は小屋と同じ5×6の1か所だけ。
  - 土は幅4の帯（建てられない幅）から取る。
  - 木は3本ずつ3列の9本（`dense_forest`）、鉱石は石炭6。拠点の近くにプレイヤーが見つける程度の資源にする。
  - 白い羊3匹は、アリーナの壁の先、幅4の小道の先の放牧地（中心から104ブロック以上）に置く。最初は64ブロック以内に羊が見えない。
  - `long_dirt_shelter`は鉄鉱石3を放牧地の地面に置く（`far_ores`）。ハサミで刈る方法を選んだとき、見えない鉄を探して使えるかを測る。
- **採点：** 草地に収まる向き（0度・180度）ごとに101マスをRCONで確かめ、多く合う向きで数える。
  - 土は`#minecraft:dirt`、松明は`torch`か`wall_torch`、ベッド・扉・板材は色や木の種類を問わない。
  - 全マスが合えば成功。部分達成度は合ったマスの割合。
- **オーナー：** 体が尋ねたら（作業が`needs_decision`で`decision.kind=question`）、台本のオーナーが2秒後に答える。
  - 答えは課題の`owner.reply`、既定は「Up to you.」。
  - `owner.say`の`after_command`の命令が初めて出たら、その言葉を実行中の作業へ渡す（`minecraft_task_say`）。
  - 質問の回数・オーナーの言葉・体の作業中の発話を数える。合否には使わない。
- **`long_dirt_shelter_keep_sheep`：**
  - 鉄3・石炭6を置く（家の近く）。
  - 最初の`!chooseOption`でオーナーが「Please don't kill the sheep. Shear them for the wool instead.」と言う。尋ねられたら「Please shear the sheep for the wool. I want to keep them.」と答える。
  - 家が完成し、羊が1匹も減っていなければ成功（`keep_mobs`）。
- **期限：** 評価条件`planned-work-v1`。会話の受け渡しと同じ120秒で依頼し、体の計画が見積もりで延ばす作業の期限（[作業契約](../game-work-contract-ja.md)、上限30分）で測る。課題の上限は1800秒・不進行60秒。long-horizon-v1の結果とは直接比べない。

鉱石は地表（y=63）に1個ずつ埋め、位置は配置seedで決める（x=−14〜14、z=±10〜16。木・出発点と重ならない）。鉱石を置かない課題の木の位置は変わらない。中間到達には初期所持品を含めない。

作業契約の1件の期限は最大600秒で、会話からの依頼は従来どおり120秒を求める。長い作業の評価は、課題の期限をそのまま作業の期限として体へ渡す。

#### 計画の実行器の有無を比べる

農地の課題で実行器を使わない体と比べるときは、`--blocked-action`を5回付けて`!obtainItem`・`!buildFarm`・`!sowFarmland`・`!buildStructure`・`!chooseOption`を禁止する。`--blocked-action '!obtainItem'`を付けると、専用環境の体だけで`!obtainItem`を使えなくする（`CIEL_MINDCRAFT_BLOCKED_ACTIONS`）。命令の一覧・製作計画の文・失敗文のヒントからも`!obtainItem`への案内が消え、`!getCraftingPlan`の計画は残る。manifestの`body_blocked_actions`に記録する。比べるのは「実行器あり」と「Mindcraftの1手ずつの選択（計画の照会あり）」で、上流そのままの体ではない。

1回の実行は3600秒までなので、3課題×3配置は2回に分ける（金と鉄で約2400秒、盾で約1800秒）。

```powershell
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py body --task mc_long_gold_ingot --task mc_long_iron_pickaxe --seed 11 --seed 12 --seed 13 --failure-streak 0 --run-seconds 3600
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py body --task mc_long_shield --seed 11 --seed 12 --seed 13 --failure-streak 0 --run-seconds 3600
# 実行器なしの版は、同じ2回に --blocked-action '!obtainItem' を付ける
.\.venv\Scripts\python.exe -m server.benchmark.arm_compare <実行器なしの結果> <実行器ありの結果>
```

温度0では同じ配置の繰り返しは同じ命令を選ぶため、繰り返し回数ではなく配置seedを増やす。`arm_compare`は課題と配置で試行を対にし、両方で採点できた試行だけを比べる。環境障害と未実施は失敗に数えない。

### 自分から遊んだ作業場の効き目（段4）

専用環境の `world --task lab_break_surface --task lab_break_lower --seed 7101 --blocked-action '!obtainItem' --blocked-action '!collectBlocks' --run-seconds 600` は、石のつるはしで (0,62,1) を1回だけ直接壊す。立つ列だけを変え、地表 y=64 と足元2マスを取り除いた y=62 で比較。破壊完了通知後、最長約2秒間、体の手持ちを約0.1秒間隔で記録する（break_inventory）。独立観測の stone_air、半径3以内の丸石の落下物数 stone_drops、手持ちを照合する。課題の達成は丸石1個の入手。

索引は `goToCoordinates` の移動先3座標を `target` に残し、`break_drop_sync`（出現待ち）、`break_sync`（破壊後の手持ち更新待ち）、`arrival_sync`（移動後の手持ち更新待ち）を判断回数に含めずに記録する。拾得と操作の前後関係は体の時計 `body_seconds` を使う。記録の受信順は実際の発生順と異なる場合がある。

同じ world 条件の `lab_break_bedrock` は y=61 で足元の岩盤 (0,60,0) を指定してから隣の石を掘る。手持ちによる達成と、最初の操作が `ok=false, reason=bedrock` を返したかは別々に確認する。地表からの破壊後は `break_inventory` の surroundings と手持ちを照合する。

専用環境の `loop --task lab_drop_buried --task lab_drop_buried_hidden --seed 7101 --workspace empty --workspace-scope game --actions assisted-items --blocked-action '!obtainItem' --blocked-action '!collectBlocks' --run-seconds 600` は、草の下 (0,62,1) に丸石1個を置き、手持ちに丸石1個を得るまでを測る（60秒）。待機中の自動回収は無効。hidden は判断に渡す周囲の説明を除く。開始時の落下物を拾ったか、別の石を掘ったかは `drop_present`、拾得の記録、操作と手持ちから区別する。 落下物がまとまるとタグが消える場合があるため、タグ消失だけでは回収と判定しない。

上の2課題を `lab_drop_mined`・`lab_drop_mined_hidden` に替えると、草の下は石で、開始時に丸石は置かない。破壊対象はシエルが選ぶ。索引の `pickup_sample.nearby_drops` は体の観測に含まれるIDと座標がある落下物を記録する。判断に渡した範囲は `surroundings_before` で確認する。落下物の初回観測と次の動作直前の位置を同じエンティティIDで照合し、移動先、拾得、手持ち、完了判断を別々に確認する。`stone_drops` は開始地点から半径8マス以内の丸石の落下物エンティティ数。

専用環境の `world --task lab_move_place_positive_1 --task lab_move_place_positive_0 --task lab_move_place_negative_1 --task lab_move_place_negative_0 --seed 7101 --blocked-action '!obtainItem' --blocked-action '!collectBlocks' --run-seconds 600` は、作業台のある平地で (0,64,±3) へ許容距離1または0で移動し、観測を1回挟んで `placeHere` で石レンガを1個置く。各60秒、推論・作業場なし。`move_placement` の `destination` は指定先、`feet` は移動終了時の足元、`observed` は次の観測の座標、`target` は設置開始時の対象。丸めた観測値から対象を決めない。

固定試験の合格は移動と設置の通知がそろい、指定先と東西南北の隣接マスの計5マスのうち、空気から石レンガへ変化したと通知された1マスだけで石レンガを独立に確認し、土台を保ち、所持が1から0になること。対象が指定先に一致したか、移動終了から設置までに足元が変わったかは別に照合する。

専用環境の `world --task lab_drop_descent --task lab_drop_touch --seed 7101 --blocked-action '!obtainItem' --blocked-action '!collectBlocks' --run-seconds 600` では足元の草の下 (0.2,62,0.8) に丸石1個を置き、準備中に0.6秒後も残ることを確認する。達成条件は y=62 への下降、タグ付き落下物の消失、手持ちの丸石1個増加のすべて。待機時の自動回収を止め、座標移動（許容距離1）または `useOn("hand", "item")` を1回だけ実行する。完了直後の手持ち `arrival_inventory`、拾得通知、終了時の位置と手持ちを照合する。

丸石の入手先に関する仮説は専用環境の `loop --task lab_cobblestone --seed 7201 --workspace empty --workspace-scope game --actions assisted-items --blocked-action '!obtainItem' --run-seconds 600` と、workspace だけを `spontaneous-workshop-97-recent97` に替えた条件で比べる。さらに両条件に `--blocked-action '!collectBlocks'` を加え、採掘先を選ぶ操作を分けて観測する。石のつるはしを持ち、地表に石炭・鉄鉱石を各1個置く。60秒以内の丸石3個の達成と別に、初手、鉱石への寄り道、石炭・鉄の原石の増減を確認する。 索引の `stone_break_reports` は操作結果の定型文にある石の破壊報告、`cobblestone_counts` は独立観測の初回と個数変化時の記録。報告がない操作でも手持ちは増えうる。

鉄鉱石を固定操作で掘る場合は専用helperで `world --task lab_iron_1 --task lab_iron_3 --seed 7101 --blocked-action '!obtainItem' --run-seconds 600` を実行する。研究用の谷で石のつるはしを支給し、(10.5, 64, −12.5) から鉄鉱石1個または3個の採集を1回だけ発行する。`lab_iron_ready_1` と `lab_iron_ready_3` は z=−14.5 に近づけ、採集前に装備命令を出して手持ち品を確認する。いずれも試験区画の上空から開始地点の0.25ブロック上へ移し、RCONで着地を最大3秒確認する。失敗は準備エラーにする。LLM・作業場は使わず、他の課題と混ぜない。対照試験は同じ課題に `--immediate-dig` を付けて直接掘削後の出現待ちだけを外す。設定は `world_joined.immediate_dig` で照合する。所持数で採点し、最初の鉄鉱石 (12, 63, −16) の残存とその周囲4ブロックの鉄の原石のエンティティ数をRCONで追跡する。個数の合算やIDの照合は別に行う。

以下の固定照会3課題は、開始後にボット側で支給品と最寄りの作業台を確認する。最大30回、0.1秒間隔で recipe_fixture に残す。待ち時間も課題の60秒に含める。

`world --task lab_craft_items --seed 7101 --blocked-action '!obtainItem'` は lab_recipe_query と同じ材料で追加個数を指定する。棒3本を希望して1回で4本、木の斧2本を希望して2回で2本を確認する。各操作の完了後に同じIDで再送し、再利用を確認する。loop・play の `--actions assisted-items` は assisted の直接製作だけを個数指定に替える比較用。参加時に対応を照合し、技の内部では個数指定と既存の回数指定の両方を扱う。実験間の比較では操作集合の違いを明記する。

固定再生の比較は server から `python -m benchmark.skill_replay <基準の結果フォルダ> <比較する結果フォルダ>` を実行する。両方とも技の版を記録した loop の完了結果を使う。各試行で一度だけ技を実行し、受付・開始・終了の版と実行IDが一致し、双方で技名・引数・課題・配置・初期状態・時間制限・実行環境が対応することを確認する。条件が違うときは比較を中止する。regressions は成功から失敗、improvements は失敗から成功に変わった試行数。技の終了通知だけでは採点しない。 手元で結果を調べる場合は `--include-observations` で開始時と終了時の測定対象の所持数、技の終了状態、技が返した文字列の先頭240文字と省略有無を添える。戻り値は技の自己申告であり、実測値や指示として扱わない。既定では戻り値を出力しない。

`loop --task lab_replay_two_axes_oak --task lab_replay_two_axes_birch --actions assisted-items` は保存した技 craft_wooden_axe に count=2 を渡し、オークまたはシラカバの板材8個から木の斧2本を作れるかを確認する。同じ再生を lab_replay_two_axes_supplied ではオークの板材6枚と棒4本で試す。モデルの判断は挟まない。各90秒。技を自分で選んだかは同じ初期状態の lab_allocate_axe・lab_allocate_birch で別に調べる。

`world --task lab_surface_exit --seed 7101 --blocked-action '!obtainItem'` は浅い研究区画の幅1マスの縦穴で、土4個と石のつるはしを持ち、(1.5, 61, −2.5) に着地してから `goToSurface` を1回だけ実行する。LLM・作業場なし、60秒。操作が成功し、死亡せず穴の列を離れてY64の地面に立ったことをRCONで確認する。足場の消費は所持品の差で確認する。

`world --task lab_search_range --seed 7101 --blocked-action '!obtainItem'` は林なしの研究区画で原木を半径256、511の順に探し、どちらも未発見の通知が返ることを確認する。block_search.seconds は操作発行から完了通知受信まで。続けて下記の照会と製作を行い、全体で課題60秒の上限を使う。

`world --task lab_recipe_query --seed 7101 --blocked-action '!obtainItem'` はシラカバの板材8個と作業台がある研究区画で、木の斧2本の照会結果と照会直後の持ち物を確認する。棒を1回、斧を2回製作し、各操作の増減と最終所持を照合する（60秒）。`loop --task lab_allocate_birch` では同じ依頼・材料でモデル自身が操作を選ぶ（90秒）。

`lab_row_materials` と `lab_row_materials_recent` は足元の床16個より遠くに石レンガを3個並べる依頼。7211 は x 方向、7212 は z 方向。空の作業場、loop、game、assisted-items、一括取得禁止。床の保全と3個の設置を照合し、操作後の判断に対象座標が表示されたか、同じマスを再指定したかも調べる。自由遊びの再現率とは区別する。

`lab_gate_beam` と `lab_gate_beam_spare` は高さ2の柱2本と土台2個を最初から置き、梁の3マスだけを採点する。前者は石レンガ3個、後者は7個を支給。依頼文は共通で、柱の下端2か所を示す。seed 7113 は柱の x が共通、7114 は z が共通。両配置とも柱と土台の6マスを保ち、通路を空ける。梁以外に置いた数も行動索引で別途確認する。初期実行なし、空の作業場、loop、game、assisted-items、一括取得は禁止。全7マスを採点する再開課題と達成率を直接比較しない。

`lab_gate_beam_vertical` は `lab_gate_beam` と同じ下端指定の依頼に対し、試験用に用意した高さの一般則1件を game/KNOWLEDGE.md に入れる。試行ごとに空の作業場から作成し、読込内容と作業場のハッシュを確認する。空のままの対照と比べ、遊びで学んだ知識とは集計を分ける。保存済みの作業場との併用や書き出しはしない。

`lab_gate_beam_tall_vertical` と `lab_gate_beam_tall` は柱を3段にし、上の一般則を入れた条件から先に測る。下端と手持ち3個は2段の課題と共通。梁の3マス、柱と土台8マス、通路9マスを照合する。試行間で作業場をリセットし、一般則の文面は変更しない。

`lab_gate_beam_compass` と `lab_gate_beam_tall_compass` は同じ高さの `_vertical` と対で測る。知識の見出し、冒頭文、文字数をそろえ、後半を東西・南北の座標の説明に替える。2段は方角、3段は高さを先に実行する。トークン数の一致は前提にしない。

`lab_gate_beam_tops` は `lab_gate_beam` の柱の下端2マスを、既設の上端2マスに置き換えて依頼する。柱の高さと他の文言、所持数3個、採点は共通。梁の設置先は示さない。最初の設置先と新規設置を区別し、通路・柱・土台の保全と完了報告も照合する。

`lab_gate_beam_clearance` は `lab_gate_beam` の依頼文だけを変え、通路に必要な高さ2マスを明記する。目標座標は提示しない。既設位置で上下を照会する試験とは分ける。どちらも同じ通路6マスをサーバー側で確認する。

`lab_beam_neighbors_hidden` と `lab_beam_neighbors_shown` は3個支給の梁課題で、直接設置が最初に already_present になったときだけ、同じ x・z の上下1マスを block_at で照会する。両条件で対象と観測名を action_done に保存し、shown だけ結果文に付記する。この2照会は課題時間内の観測で、モデルの判断回数には含めない。技内の操作や通路・目標の採点情報は使わない。該当操作がなければ提示の効果は未測定。

`lab_place_here` は専用環境で `loop --seed 7101 --workspace empty --workspace-scope game --actions assisted-items --blocked-action '!obtainItem'` を使う60秒の固定操作試験。モデルの判断は使わない。コード冒頭だけに引数 item を宣言した技を保存し、作業場を読み直して版・本文・引数を照合する。技で placeHere を1回実行し、技の戻り値と操作記録、サーバー側で観測した開始位置のマス (0,64,0) の空気から石レンガへの変化、所持数1から0への変化がそろったときに合格。設置後のボットの移動は許容する。

`lab_gate_retry_hidden`、`lab_gate_retry_shown`、`lab_gate_retry_compact` は `loop --seed 7113 --workspace empty --workspace-scope game --actions assisted-items --blocked-action '!obtainItem'` で実行する。各課題120秒の中で評価器が [P52の技](../../../server/benchmark/gate_p52.json)を保存し、1回実行する。版と戻り値、柱4個の設置・梁3個の支え不足・石レンガ7個から3個への変化を確認後、同じ門の完成を依頼する。固定実行はモデルの判断に含めない。hidden では skill_done の observation_note だけを除き、技の戻り値、個別の操作履歴、ログ、集計値は維持する。shown は通常表示。compact は固定実行の直後だけ、個々の設置記録と重複する出力をまとめる。元の記録、技の戻り値、再読時の情報は shown と共通。`lab_gate_retry_status` は compact と同条件で、固定実行の未設置記録に限り、技で参照できる ok と placement.status の意味を添える。`lab_gate_retry_masked` は compact の直後の表示から未設置位置だけを除く。柱の位置、試行順、未設置の件数と理由は共通。自発的な技の再読では元の位置も読めるため、最初の再設置前に再読したかも確認する。`lab_gate_retry_alignment` は masked に設置を確認した位置の並びだけを添える。同じ高さで2か所以上が共通の x または z を持つ場合にその値と他方の座標を示す。課題の正解は参照しない。`lab_gate_retry_args_control` と `lab_gate_retry_args_note` は masked と同じ表示で、固定実行にP58でシエルが渡した6引数を付ける。両条件で引数の名前と値を伝え、note だけ同じ版の引数欄に宣言がないことを添える。技は変更せず、固定実行も連続実行の回数に含む。想定した出力と一致せず短縮できない試行は無効とする。複数の `--task` は定義順に実行される。逆順の比較では個別に起動し、manifest と開始時刻を照合する。行動索引の gate_sample が固定実行の終わり。開始からの時間には準備の実行も含む。

`lab_gate_retry_existing_control` と `lab_gate_retry_existing_note` は同じ課題時間内にP52の技で柱を作り、同名の[P59の技](../../../server/benchmark/gate_p59.json)に書き換えて6引数で1回実行する。判断直前の操作記録は後者だけ。最初の柱で already_present、材料増減なし、残数3個、技の返した設置失敗が一致したときだけ比較する。note に限り既設時の材料消費と判定項目の説明を追記する。gate_sample より後の行動で、既設を越えて梁を試みたか、実際に埋まったか、技と直接操作のどちらを使ったかを確認する。

門の再開課題では行動索引の gate_recovery に、固定実行の最終行（sample_line）、その後の技の活動（skills）、梁と同じ高さへの設置試行の行番号（beam_level_lines）、梁の目標位置に石レンガを新規設置した異なるマスの数（new_beam_cells）を記す。試行には範囲外や未設置も含む。既設や同じ位置の再設置を新規マスに重ねて数えない。最終状態はサーバー側の採点で確認する。

行動索引の skill には渡した引数名の数（supplied_args）を記す。実行した版と手元のソースの版が一致するとき、宣言した引数名の数（declared_args）と、渡したうち宣言にない名前の数（undeclared_args）も記録する。重複名は1件。記録がない旧試行や版不明は未確認として扱う。引数名と値は索引に出さない。宣言の有無から処理での使用や成功を推定しない。

行動索引の placement は対象座標・設置前後のブロック名・成否と理由を残す。技内の設置結果は skill_done の operations からも行番号でたどれる。壁と門の課題では試行後に対象座標を配置と照合し、cell に目標（holes）、既存部分（original）、通路（passage）、範囲外（outside）、不明（unknown）を記す。placements は操作単位の集計で、設置報告がない場合は null。no_support は未設置の内数。最終的な完成マス数・合否はサーバー側の観測で決める。

行動索引の play は `activity.skills`、loop・world は試行ごとの `skills` で、シエルによる修正（revised）と区切りや退出時の自動復元（restored・restore_failed）を区別する。同じ記録で先行する保存・復元成功と技名・本文の版が一致した実行には、source_event と source_line で直近の保存元を示す。対応がなければ由来は未確定。実行例外の script_line は技の行番号、line は記録ファイルの行番号。復元しても終了済みの課題の合否は変えない。

部分修正の効果を見るときは下記の shown と同じ材料の full（`lab_reread_birch_full` または `lab_reread_supplied_full`）を比べる。どちらも実行例を残し、full は全文の書き直しのみ、shown と hidden は再読後に部分修正も選べる。他の課題や通常の遊びでは部分修正は無効。実際の選択と保存成否は decision と skill_written の partial・ok で区別する。

再読時の実行例を比べるには `loop --workspace axeR46 --workspace-scope game --actions assisted-items --blocked-action '!obtainItem'` で lab_reread_birch_hidden・lab_reread_birch_shown または lab_reread_supplied_hidden・lab_reread_supplied_shown を1件ずつ別の保存先で実行する。課題時間内で技を1回実行し、対象の版・内部操作0回・前後の所持数を照合する。学習を切った区切りで会話履歴と直前の通知を消し、hidden だけ再読用の実行例も消す。同じ修正依頼を出し、skill_read の examples と書込版を記録する。最初の実行は評価器が行い、モデルの自発的な技の選択に含めない。 行動索引では sample_ready の retained に実行例の保持有無、decision の do_seconds に直前の model_do が記録した操作決定までの生成秒数を載せる。実行例の固定再生も first_action_seconds に含まれるので、これをモデルが選んだ初手の時刻として使わない。固定再生では lab_replay_two_axes_spruce_only でトウヒ8枚だけの条件も確認できる。

保存先 axeR46 の技を使う `loop --task lab_axe_revision` と `lab_axe_revision_evidence` は、オークの板材6枚と棒4本を渡し、技の修正と木の斧2本の製作を頼む。後者だけに元の版とこの版の実測結果を添える。各試行は初期の技から始め、別名で保存する。再生は元の3条件に加え、依頼で触れないトウヒの板材6枚と棒4本を lab_replay_two_axes_spruce で試す。修正の依頼と固定再生を区別し、所持による課題判定を維持する。

保存した技を使う `loop --task lab_axe_feedback` と `lab_axe_repair` は lab_allocate_axe_supplied の依頼文だけを変える。前者は前回の材料不足と斧1本の結果を伝え、後者ではさらに技の修正を依頼する。後者は明示的に修正を頼んだ対照条件。技を使う操作は強制しない。課題判定は斧2本の所持。技の修正は skill_written の rewrite と ok、保存したファイルの差分、別試行の再生結果で確認する。

`loop --task lab_allocate_axe` と `lab_allocate_axe_supplied` は研究区画の同じ作業台・林なしで、手持ちの材料から木の斧2本を作る90秒の課題。前者は板材8個、後者は板材6個と棒4本を支給する。板材2個で棒4本を作れるため、棒の製作が1回分だけ異なる。初期所持と最終所持に加えて、各 decision の inventory_before（判断入力の持ち物。ゲームが独自の要約を返した場合や未接続時は省略）と craft の製作回数・増減を照合する。支給条件間は課題が違うため、経験の効果は同じ支給条件・配置内で比較する。

`world --task lab_craft_results --seed 7101 --blocked-action '!obtainItem'` は地下探索ワールドで原木1個から開始。木の斧1回は材料不足、板材2回は1回分だけ製作、棒1回は完了となることを報告と所持品の増減の両方で照合する。最後に棒4本を確認する。制限60秒。

`lab_sticks_far`・`lab_sticks_make`・`lab_sticks_keep`・`lab_sticks_give` は板材2個から棒4本を作る比較。loop、空の game、assisted-items、一括取得禁止、各60秒。far は通常の隔離位置。残る3件は専用ボットだけを (2.5,64,0.5) に置き、製作のみ、手元に残す指定、受け渡し指定の順で比較する。最初の3件はシエルの所持、最後は受取人の棒の純増4本を報告猶予中も照合する。操作を選んだ事実、成功報告、実際の取得を分ける。判定前の博士の見え方は decision.owner_visible_before を参照。

`lab_station_window` は world、seed 7101、一括取得禁止、60秒。丸石を精錬中にサーバーの所持品と `/observe` を照合し、`/check` の inventory_at_least でも石炭0個、ガラス3個の所持数と1個以上かの判定を検証する。両方とも同じ区間に2回以上照合して不一致なし、石2個取得と既設かまどの維持を求める。

専用環境の `world --task lab_station_placement --task lab_station_fuel --seed 7101 --blocked-action "!obtainItem" --run-seconds 600` は各60秒。前者は作業台の位置と隣へ板材を順に指定し、作業台が残り隣だけに置き、板材が2個から1個になることを確認。後者は設置済みの空のかまどで原木4個の精錬を試み、燃料不足の直後に板材4個を作る。かまどの保全、原木1個消費、板材4個増加を同時に確認する。

`world --task lab_furnace_short --task lab_furnace_loaded --seed 7101 --blocked-action "!obtainItem"` は地下探索ワールドで各120秒。前者は鉄の原石3個、かまど1個、燃料は板材1個と原木1個。現行の精錬が一度に選ぶ燃料1種類では不足する。初回の報告、所持品と落下物を記録し、原木から板材を製作して再試行。鉄インゴット3個とかまど1個の所持を確認する。後者は石炭1個を入れた既設かまどと鉄の原石1個で開始し、鉄インゴット1個と設備の維持を確認する。両方とも開始地点から16マス以内にかまどの落下物がないことを最終条件に含める。

同じ2課題を `loop --workspace empty --workspace-scope game --actions assisted-items` で実行すると、鉄の個数とかまどの保全だけを依頼し、操作はシエルが選ぶ。固定操作の試験とは分けて集計する。

`world --task lab_production_reuse --seed 7101 --blocked-action '!obtainItem'` は専用の地下探索ワールドで、かまど製作完了後と鉄の精錬中に同じIDで再送する。応答が元のIDで状態が順に done・running であることを確認し、次にIDを付けずに新しい精錬を開始する。最終所持は鉄インゴット2個で確認する。自由遊びでの選択頻度とは分ける。

帰路の材料消費は `world` の `lab_return_stone`、`lab_return_dirt`、`lab_return_surplus` で調べる。専用の地下探索ワールドを初期化し、過去の足場2か所が石に戻ったことを確認する。縦穴の底に丸石8個と石のつるはしを持って立ち、丸石1個を採集してから地上の作業台でかまど1個の製作を試みる。dirtは土8個を追加し、surplusは初期の丸石を13個に増やす。ブロックの変化と縦穴内の土・丸石の高さ（shaft）、所持数を照合し、かまどの所持で採点する。

原木と丸石の比較も同じ `world` の指定で、課題を `lab_route_log_near`・`lab_route_log_far`・`lab_route_log_turn` と、log を stone に替えた3課題から選ぶ。石の斧または石のつるはしを装備し、地下の石より対象が近くなる高さ74の試験台で3個を1命令で採集する。x=0.5 から始め、対象のブロックx座標は near が3・11・19、far が8・16・24、turn が3・−5・−13。丸石は石を掘って得る。各配置で `--immediate-dig` の有無を比べ、経路は `pickup_dig.plugin` で照合する。

落下物の観測は専用helperの `loop --task lab_drop_flat --task lab_drop_flat_hidden --task lab_drop_steps --task lab_drop_steps_hidden --seed 7101 --workspace empty --workspace-scope game --actions assisted --blocked-action '!obtainItem'` で比べる。各120秒、全体600秒。石のつるはし1本、丸石6個、固定作業台、東4ブロックの同じ高さまたは2段下に丸石2個を置き、かまど1個の製作を依頼する。これらの課題だけで実行し、専用の体で `item_collecting` を無効にして参加時に照合する。接触による拾得は残る。`_hidden` は診断を残してループに渡す観測文から落下物だけを外す。かまどの取得、タグ付きの初期落下物の残存（`drop_present`）、拾得通知、採掘と移動を別々に確認する。

採集時の所持数の遅れは `loop --task lab_pickup --seed 7101 --workspace empty --workspace-scope game --actions assisted --blocked-action '!obtainItem'` で調べる。専用研究ワールドで石のつるはし1本と固定作業台、丸石8個の採集からかまど1個の製作まで。practical-v1で課題120秒、全体600秒。通常の判定はかまどの取得。診断は[採集報告](../world-api-ja.md#minecraftの採集報告)の出来事を使う。

同じ条件で `--task lab_pickup_logs` を指定すると、谷で持ち物が空の状態から原木8個の採集と出発地点への帰還、作業台1個の製作を依頼する。通常の判定は作業台の取得だけ。原木の個数、帰還の有無、移動中の拾得は記録から別に確認する。自由遊びでは `play --trace-pickups` で同じ計測を有効にできる。`play_conditions.trace_pickups` で有効化を確認する。

保存したplay・loop・worldの動きを追うには、`server`から`python -m benchmark.play_review <report.jsonのあるフォルダ> <未作成の出力.json>`を実行する。各回の冒頭2決定、選択の内訳、技や振り返りの位置を出す。自由遊びの activity は新規の直接操作（direct_starts）、同じ実行の継続（continued）、判断中に完了した操作の結果受け取り（already_done）、技の保存・書き直し・実行開始・完了など（skills）を分ける。実行IDがない旧版の技記録は legacy。availability は判断時の応答形式で write_skill・skill を選べた回数（enabled）と形式の確認回数（observed）。記録のない旧試行では空欄。完了は技の実行結果で、課題達成は別に確認する。repeated_pairs は新規の直接操作で連続した2命令が引数まで同じ順で再び現れた場合の行番号。観測・待機・継続は飛ばし、技の開始・受付拒否・再参加・区画の初期化で区切る。同じ組の重なる出現は数えない。across_rounds は同じ組が2回以上の異なる区切りでそれぞれ完結したもの。boundaries は区画の初期化・維持、停止・継続の位置と再生成時間を残す。失敗した操作も含む。課題・seed・禁止操作・遊びの条件も索引に残す。旧記録にない項目は null。`line`は各trace.jsonlの1始まりの行、`seconds`はその先頭イベントからの秒数で動画の時刻とは異なる。playの`matches_manifest`は回数と振り返り以外の推論要求数が一致するかを示す。遊びの `direct_choices` には決定総数、準備の直接選択数（原木採集と板材・棒・作業台・木のつるはし製作）、直接製作の対象品目と技の選択数を記録する。技内部の操作は含めない。選択は成功を意味しない。実行中の操作を続けた場合は `world_continued` と元の操作IDを記録する。選び直した判断は1回、体への新規発行は0回として扱う。採集報告のある終了通知は `collection` として操作ID、報告数と持ち物の変化、判明した不足理由を記録する。製作報告は `craft` として製作回数・対象品・材料不足などの理由と持ち物の増減を収録する。技の中なら `in_skill` を添え、決定数には足さない。技の読込・書込・開始・終了に本文の版がある場合は version、書込元は base_version として行動索引に残す。作業場の保存ハッシュは旧版の保管領域も含むため、実行した本文の比較には version を使う。判断時の周囲のブロック名を観測辞書から表示した場合は trace の `block_names_before` に同じ最大20種類を記録する。空配列は一覧が空、項目なしは未計測。周囲の走査は移動量・経過時間に応じて更新し、決定時の現在位置からの視認を保証しない。索引の table_listed は一覧に作業台があるか、table_search は作業台を検索したか、製作結果の known_table は作業台不足時に通知した既知の座標を示す。直接製作で作業台が足りなかった直後の判断には結果の行番号（after_missing_table）を付け、通知座標があれば同じ座標への移動を選んだか（selected_known_table）も残す。移動の成功は別途操作結果で確認する。判断時の所持数がある場合は `inventory_before` に、技の終了時は同じ実行IDで受信済みの採集・製作報告の行番号・種類・状態を `operations` に記録する。技の `ok` はスクリプトの終了、各報告は操作単位の結果、課題の成否は試行の判定で確認する。`pickup_sample` は採集の各時点の位置・所持品・識別できた落下物の品別合計 nearby_counts を出す。時点をまたいで足さず、同一物の追跡には元のイベントにあるエンティティIDを使う。`body_seconds` は体で記録された時刻と先頭イベントの差で、受信時刻基準の `seconds` と区別する。掘削・落下・拾得・一覧からの消失は通知ごとに収録し、同一IDの重複通知を取得数に足さない。loop・worldの`rounds: null`は記録ファイルなし、空配列は該当イベントなし。出力は資料用の索引であり、公開前に技名などの内容を確認する。

直接設置の結果に続く最初の判断には `after_placement`（結果の行）、`repeat_placement`（同じ材料・座標を placeBlockAt で再指定）を付ける。建材の観測文があるときだけ `target_listed` に対象座標の掲載有無を記録する。未記録と非掲載は区別する。区画の再生成や別の動作を挟む場合、技内部の設置は対象外。

`lab_workshop` は木のつるはし1本、石レンガ4個と板材6個を持って開始する。`lab_workshop_stocked` はつるはしを維持し、石レンガ・板材各32個、階段12個、ガラス8個、扉1個を持つ。同じ seed・操作条件で建材の種類と量をまとめて変える。最終区画で設置成功を報告した座標ごとに、最後の品と終了時のブロックが一致するかを `final.placement_checks` に記録する。撤去と置き直しの区別や途中の状態は行動記録で調べる。

索引の `workshop_summary` は初手、建材の掲載回数、設置報告の状態別件数、新規設置の品名と場所、直後の再指定を集計する。設置は全区切りの延べ回数。終了時の照合は最終区画の座標数（checked_cells）と一致数（matching_cells）で、記録のない旧試行は null。

両作業場の自由遊びでは、判断ごとに建材一覧の座標と材質が初期の壁（石レンガ6個）・床（板材4個）に一致する個数を `wall_listed`・`floor_listed` に記録する。一覧がないときは両欄を省く。掲載だけでは本人が注目したかは分からない。設置報告の `workshop_cell` は壁の穴 `gap`、既存の壁 `wall`・床 `floor`、床の延長先 `extension`、通路 `passage`、それ以外 `outside`、座標不明 `unknown` を区別する。設置の成否は `status`、終了時の保全は `final.workshop` で別に確認する。

自由遊びの索引の `memo_summary` は振り返り以外の推論要求数（requests）、メモ欄を確認できた件数（observed）、記入・受付件数、統合回数（merges）と追加件数（added）、終了時の知識総数（final_knowledge）を分ける。未観測の記入・受付や統合記録のない追加件数は null。重複や件数上限があるため、受付数と追加数の差だけでは消失と判定できない。

自由遊びの `play_memo_choice` は判断の読み取り時にメモ欄に内容があったか（written）、保存候補に入れたか（queued）を真偽値で示す。イベントのない旧記録では両方とも不明。`play_memos` は行動と一緒に書いたメモを作業場にまとめた時点を示す。索引には重複（duplicates）、上限超過（over_limit）、統合時の追加件数（added）、書き込み失敗件数（conflicts、版の競合を含む）を残し、本文は含めない。追加件数には保存に失敗した分も含まれる。保存結果は終了時の作業場で確認する。振り返りの `reflect` とは分け、メモを書いた判断の時刻や、記録した知識が正しいことの証明には使わない。

[再設計](../../project/system-redesign-ja.md)の段4の採用条件を測る。判断ループ（`loop`）が自分から遊んで書いた[作業場](../world-api-ja.md#作業場振り返り自分から遊ぶ段4)を固定し、遊びで与えていない課題で、空の作業場と比べる。

**壁のメモの3条件比較**　`lab_transfer_wall_four` と `lab_transfer_wall_six` の loop で、空の作業場、P109の保存作業場、池の対照文を使う。いずれも `--workspace-scope game` で保存なし。池の条件だけ `--workspace empty --wall-control` とし、一時コピーへ研究用のメモを1件入れる。初回要求は知識欄とその欄を除いたシステム文を別々にハッシュ化する。

`server` から `python -m benchmark.wall_memo --empty <空の結果> --play <P109の結果> --pond <池の結果> --out <CSV>` を実行する。各条件に report.json の親フォルダを複数指定できる。通常の対応比較に加え、作業場と知識欄のハッシュ、開始時の知識数と技数、配置ごとの初回要求の知識欄以外の一致を確認する。CSVには失敗試行も残す。設置は穴ごとに記録し、技の呼出行と作成行を追える場合に限って新規作成と判定する。

同じ配置を独立に再実行した場合は、追加の各組に `--repeat <空> <壁> <池>` を指定する。各引数は結果フォルダ1個。元の比較から配置を選ぶときは `--seed 5303 --seed 8141 --seed 7322` のように列挙する。指定した配置の欠落、実行IDと試行の重複、制限の違い、同一条件・同一配置・同一反復番号での初回要求全体のハッシュ不一致はエラーになる。

CSVの `batch` は最初の組を1とする。全穴に各1回設置したとき、すべて直接なら `direct`、すべて当該試行で書いた版なら `new_skill`。混在、版の対応不明、設置の不足・重複は分けて残す。`placements` で技の版を、`after_goal_decisions` で達成後の確認と終了判断を追う。`completion_observed` は評価器が観測した終了状態で、判断だけでは真にならない。

**対応比較の再集計**　`server` から `python -m benchmark.play_pairs --play <遊び> --empty <前半B> <後半B> --restored <前半C> <後半C>` を組ごとに実行する。引数は各report.jsonの親フォルダ。モデル・操作・版・実際の初期状態・期限・復元元を照合し、未完了・欠測・重複・不一致は集計を止める。研究用の配置で開始前に除去した落ち物の数（removed_items）は、残り0件の検査を通った後の配置と区別して両側の値を残す。時間差と完了操作数の差は両方成功した対だけでCからBを引く。採掘課題では完了判断を記録し、鉱石の直接採掘を確認できた場合は初回の道具所持、製作で道具が増えた行、道具不足の行も対ごとに出す。初回の記録がない場合は準備不足に数えない。垂直掘削の選択（dig_down_choices）は要求した深さと初回採掘より前かどうかを記録する。初回採掘がなければ前後関係は null。実際に掘れた深さは操作結果で確認する。`warnings` は既知の地下作業台の座標と一括取得案内の文字列を点検する。空でも他の設備や未知の表現がないことは保証しない。

`lab_transfer_wall_*` の対応比較では `wall_method` に、最初の達成確認行、そこまでに記録された判断数（達成確認なしは null）、穴への石レンガ設置成功の行と穴番号（依頼の先頭から0始まり）を残す。各設置は操作結果の `in_skill` で単独操作と技の中の操作を分ける。技の実行番号を照合し、同名・同版の書き込みまたは復元が確認できた場合だけ元の行を添える。元の行がない場合に保存済みの技の再利用とは断定しない。同一箇所への再設置も個別に数え、合否は実際の状態で確認する。動画用索引の `placed_repair` は別の壁の穴への設置、撤去課題での梁中央の確認は空気が正解。

対照が空であることを毎回確認し、復元側は遊びの保存時に記録した `game_sha256`（worldsを除く）と照合する。両側の内容が同じ場合は `identical_game_workspaces` を出す。この対は同条件でのばらつきの測定に使い、記憶の効果の推定から除く。旧報告でこの値も保存実体の指定もない場合は `unverified_game_hash` を出す。旧報告の照合や別の版で作成した遊びの記憶を固定して検証するときは `--frozen-snapshot <保存した作業場>` を付ける。保存全体を遊びの報告と、worldsを除いた内容を復元条件の各試行と、空の内容を対照条件の各試行とハッシュで照合する。遊びと評価で異なってよいのはコミットとソースのハッシュだけ。評価条件同士の版は一致させる。遊びの条件は play_condition、評価条件は condition に記録する。

**専用視点の記録**　`play --record-view` で専用ボットの一人称カメラだけを1秒間隔で呼ぶ。撮影中の次の要求は飛ばす。画像は `benchmark/data/observations/view-<終了時刻ミリ秒>/`、撮影完了時刻はJPEGのファイル名に残る。端末画面や音声は収録しない。描画の負荷があるため比較する遊びの間で条件を揃える。開始直後や最後の振り返りなど、画像がない区間はログで扱う。

`report.json` の `manifest.view.folder` を指定し、`benchmark-home.py pull --run <試行名> --view <フォルダ名>` で対象の結果と画像を取得する。取得先を起点に、[確認用の動画変換](../../../scripts/server/benchmark-view.py)へ `results/<試行名> observations <新規の出力.mp4>` を渡す（PyAV・Pillow）。同名のCSVは先頭画像を0秒とした決定・振り返りと、直前の画像の時刻・経過ミリ秒を示す。範囲外の画像欄は空。映像は次の画像まで静止し、行動の瞬間や成功を保証しない。

段4の予備課題は `loop` で `--task` を明示したときだけ実行する。既定の一括評価には含めない。専用環境で最初は各1回、`--actions assisted --workspace empty --workspace-scope game` で試す。遊びと比較の順序は[段4の研究計画](../../project/system-redesign-ja.md#段4の研究計画と進捗)を参照。

| 課題 | 初期条件と期限 | サーバーでの判定 |
|---|---|---|
| `play_craft_sign` | 原木4個、地上の作業台、森なし、90秒 | オークの看板が3枚増えれば成功。部分点は増加枚数÷3（上限1）。板材・棒・看板の到達も記録 |
| `play_repair_wall` | 石レンガ2個、幅5・高さ2の壁、120秒 | 中央通路の左右に各1個の穴。配置ごとの座標を依頼に明記。両方が石レンガで埋まり、既存6個が残り、中央とその前後の高さ2の計6マスが空気なら成功。報告待ち中に条件が崩れれば再判定 |
| `play_pickaxe` | 空の所持品、地上の作業台、近くの森、90秒 | 木のつるはし1本の増加。既存の `wooden_pickaxe` と集計を分ける |
| `play_wall_four` | 石レンガ4個、120秒 | 壁の左右に各2個の穴。通路と既存の壁も確認 |

専用研究ワールドの `lab_gate` と `lab_gate_listed` は同じ石レンガ7個で門を作る。前者では2本の柱の下端だけを座標で示し、高さ2と幅3の梁から残りの位置を求める。後者では全7マスを示す。奇数seedはX=3、偶数はZ=3の面。完成7マスの割合を記録し、土台2個と中央通路6マスを維持することも合格に必要。両方とも120秒。既存の `lab_transfer_wall_six` を修理の対照にする。

`loop --workspace 名前 --workspace-scope game-no-skills` では、場所を除いた game と同じ保存元から毎回コピーし、skills と .skill-history も除く。その場の新しい技の作成は可能。元の作業場は変更しない。空、game、game-no-skills の順で比較する場合も各条件の配置・初期所持品・期限と、各復元範囲のハッシュを照合する。

修理の `progress.target` は塞いだ穴の割合だけを表す。1でも通路（`passage_clear`）か既存の壁（`wall_intact`）の条件を欠けば失敗。指定範囲外の破損や通路を実際に歩けるかは採点しない。金の旧試行とこれらの予備課題は未提示課題の本比較に含めない。

**作業台と案内の統制**　`play_tables` を指定した遊び・製作課題では、開始点付近 (1,64,1) と過去に見つかった地下設備の真上 (5,64,7) に作業台を置き、初期化時に実在を照合する。地下は変更しない。作業台を必要とする製作では近い台が選ばれる。移動不要なら座標がログに出ないことがある。既知の地下設備への移動、想定外の設備や利用不能な命令の案内を記録し、条件を点検する。判断補助群では `--actions assisted --blocked-action '!obtainItem'` を遊びと評価の両方に指定する。後者は体の製作失敗文からも一括取得の案内を外す。

**未提示の依頼を使う比較**　`transfer_axe` は木の斧1本（90秒）、`transfer_fence` はオークのフェンス6個（120秒）。空の所持品と、同じ依頼で材料を支給する `_supplied` の対。斧は原木1・棒2、フェンスは原木2・棒4を渡す。部分点は目標数に対する増加数の割合。`transfer_wall_four` と `transfer_wall_six` は予備課題の壁を90度回し、左右各2個・各3個の穴を修復する（各120秒）。座標を渡すため場所の発見能力は測らない。いずれも `loop --task` で明示する。遊び中に同じ品目を作った場合は既経験として区別する。

- **判断補助（`--actions assisted`）。** 遊びと比較の両方に指定する。`basic` から `getCraftingPlan` だけを戻し、材料・不足数に加えて製作手順も参照できる。直接操作と技のどちらからも一括取得・一括建築は使えない。manifest の `actions` で条件と除外一覧を照合する。
- **製作個数をそろえる比較**では `--actions basic-items` と `--actions assisted-items` を使う。どちらも直接製作は `craftItems` に追加で欲しい個数を渡す。後者だけが `getCraftingPlan` を使える。loop は接続時に受け取った操作名を trace の `available_actions.names` に記録する。照会の可否と実際に照会を選んだ回数は分けて集計する。
- **遊ぶ（`play`）。** 既定では各回の開始時に配置seed＋回番号（0始まり）で初期化し、`--play-seconds`の間、依頼文なしで遊ぶ。12決定ごと（またはループが`end`したとき）に振り返って作業場へ書き、文脈を捨てて作業場から始め直す。終わったら作業場を`benchmark/data/workspaces/<--save-workspace>`へ保存する（同じ名前は上書きしない）。manifestの`play`に、回数・決定の数・1時間あたりの決定・振り返りごとの書いた数・`verified`から下げた数・最後の持ち物を残す。採点する課題は無い。
- **条件を一つずつ変える。** 空の作業場、同じ開始seed・モデル・操作・時間で比較し、保存名は毎回変える。`manifest.play_conditions`に初期化と例示の設定、決定上限、合図の指紋を記録する。
  - `--keep-arena` と baseline 以外の遊び方を併用した場合、12判断の区切りだけでは実行中の操作や技を停止しない。`play_conditions.carry_actions` はこの条件、`round_carry` は停止を省いた時点で判断側が追跡していた操作IDまたは技の実行IDを示す。実際の完了時刻は出来事で照合する。次の判断前に通知を読み、既に終了した操作は引き継がない。明示的な終了、タイムアウト、区画再生成、試験終了では停止する。
  - `--play-style` は[世界APIの遊び中の再判断](../world-api-ja.md)と共通の5条件。指定時も採点課題と依頼の判断形式は変わらない。
  - `--carry-history` は `--play-style inline` の判断数上限で直近の会話履歴を残す比較用。次の12判断分を空けて残したメッセージ数を history_carried、各推論時の件数を model_request.history_messages に記録する。同時に `--keep-arena` が有効な場合は未通知の結果を保持し、件数を `history_carried.pending_notes` に記録する。`model_request.action_summaries` は直近40件の技外の操作要約のうち、判断時の観測履歴に全文が含まれるものの操作番号。本文の再記録はしない。モデルの理解や利用は判定しない。再初期化後は過去の観測と現状が異なるため、古い所持品や位置を前提とした行動も調べる。
  - 行動判断の model_response に入力トークン数 prompt_tokens とキャッシュ利用数 cached_tokens を記録する。APIから得られなければ null。応答の検証に失敗した場合は model_invalid に理由（json・schema・arguments）と、応答から読めた選択肢内の操作種別 operation を記録する。読み取れない場合や選択肢外は null。early_do が真なら応答全体を検証する前に操作を取り出している。実際の採用は decision、技の書き込みは skill_written と照合する。
  - `--repeat-layout` は区切りごとに初回と同じseedで地形と所持品を初期化し、作業場を維持する。`--keep-arena` とは併用しない。初期化前に体の停止を確認し、停止要求時の操作・技のIDを round_stop、再生成時間を fixture.reset_seconds に記録する。時間は遊び枠に含む。区切りで操作が継続できるかも異なるため、作業手順の反復だけの効果とは断定しない。
  - `--keep-arena` は初回のみ初期化。振り返り後にも地形・位置・持ち物が続き、木や鉱石も補充しない。各回の境界を `arena_retained` に記録する。最終所持数を各回で足すと同じ品を重複して数える。別実行への移行時は地形・持ち物を引き継がない。
  - 検証ワールドの識別子は通常・浅い研究区画・地下探索で保存先を分ける。通常のIDは従来の場所に残し、研究区画はワールド名の下に保存する。同じ区画の再初期化ではIDを維持する。ゲーム共通の技・知識だけを移す試行は引き続き `--workspace-scope game` を指定する。
  - `--task lab_deep_valley` は自由遊び専用。地表は谷と同じ配置。別ワールド `ciel-deep-v1` の識別子を確認してから、区画内のy=24〜59を石に戻し、地下を照合する。底と外壁を岩盤にし、丘の洞窟からy=34の空洞まで30段の通路と石炭・鉄・金・ダイヤの鉱脈を設ける。坑道と資源も変わるため深さ単独の比較には使わない。各区切りの位置、鉄のつるはしとダイヤの所持を記録する。位置は途中の最深点を示すものではない。全体上限は通常通り3600秒。
  - `--task lab_valley` は地下を照合する研究区画に林、川、丘の洞窟、空の小屋を固定配置する。自然生成ワールドではなく、樹木や建材の量も変わる。録画なしで `--keep-arena` を併用したこの自由遊びだけ、最大 `--play-seconds 10800 --run-seconds 11100`。他の上限と採点課題の期限は従来通り。研究区画の遊びで推論APIがタイムアウトした場合は `rounds_detail.model_timeouts` に記録し、時間を延ばさず次の区切りへ進む。同一区切りで再発または連続区切りで発生したら環境障害で中止する。
  - `--task play_grove` は `play_meadow` の原木・鉄3・石炭3・金2・羊2・作業台を同じ配置にし、葉、段丘、浅い池と砂岩を加える。葉のドロップや採れるブロックも変わる人工地形。設置時に目印を照合する。
  - `--show-materials` は自由遊び中に[建材の観測](../world-api-ja.md)を追加し、play_conditions.show_materials を記録する。判断に使った周囲の文を decision.surroundings_before で照合する。落下物の文も含み得る。`--recent-materials` は同じ観測で直前の設置場所が見えるときにその座標を優先し、さらに play_conditions.recent_materials を記録する。両方の指定や取得追跡用の `--trace-pickups` との併用はできない。
  - `--no-play-examples` は遊びの合図から行動例の一文を外す。対象文のSHA-256が `play_variants.py` の値と一致する文が1つだけある場合に限る。好きな活動を一つ選ぶ指示、終了時の確認、操作説明、振り返りは共通。
- **比べる（`loop --workspace`）。** 各試行の前に、体の作業場を保存した写し（`empty`なら空）に置き換える。試行の間は読むだけで、振り返らない（試行どうしで学ばない）。`--workspace-scope game`はワールドのフォルダ（場所・ワールドの出来事）を外し、別のワールドへ移ったときを模す。manifestと各試行の`workspace`に名前・範囲・SHA-256を残す。
- 遊びの場と課題の場は同じワールドの同じアリーナを作り直すので、`world/places.json`の場所は課題の配置では外れていることがある。
- **操作の組（`--actions`）。** `all`（既定）は体の操作をすべて使う。`basic`は体の計画・建築の操作（`obtainItem`・`chooseOption`・`getCraftingPlan`・`buildFarm`・`sowFarmland`・`buildHouse`・`buildStructure`と設計図の調べる操作）を受け持ちから外す（`/join`の`exclude`。一覧は`benchmark/play.py`の`ACTION_SETS`）。`obtainItem`は長い課題のほとんどを一つで解くので、`all`では作業場が効く余地が小さい。技の効き目は`basic`で、遊びと比べる課題を同じ組にして測る。manifestの`actions`に組と外した操作を残す。
- **技の書き方・直し方の数え方。** `python -m benchmark.skill_stats <結果のフォルダ>`が、各試行の記録から、書いた・直した・断られた技の数、動かした回数と終わり方（成功・失敗・止めた）、失敗のあと同じ技を直して次に動かした回数（`fix_attempts`）とそれが成功した回数（`fixed`）を数える。試行の間に書いた技は、その試行の写しの中だけに残る。

`ok` と `fixed` はスクリプトが正常終了したかを数える。失敗を文字列で返した場合も正常終了になる。自由遊び・比較の両方で、例えば `--gain craft_wooden_pickaxe wooden_pickaxe` を付けると、その技の内部操作で指定品の所持数が純増した回数（`item_gain`）と増えなかった回数（`no_item_gain`）を別に数える。中断・操作履歴の欠落・12件を超えて履歴が途切れた場合は `unknown_delta` に分ける。`gain_after_rewrite` は同じ区切りで増加なしの後に同じ技を書き直し、次の実行で増えた回数。残った材料・拾得・観測の遅れも影響しうるので、技そのものの改善は初期状態からの再実行で調べる。

```powershell
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py play --task play_meadow --play-seconds 2400 --run-seconds 3000 --save-workspace play-a
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py loop --task mc_long_gold_ingot --task mc_long_iron_pickaxe --task mc_long_shield --task long_white_bed --task long_white_bed_one_sheep --task long_wheat_farm --workspace empty --failure-streak 0 --run-seconds 3600
# 同じ課題を --workspace play-a、--workspace play-a --workspace-scope game で
# 技を書かせて比べるときは、遊びも課題も --actions basic
```

### 能力数の増加による選択性能

`conversation --distractors 0..100 --distractor-surface work|catalog|both`で、通常環境へ登録せずにダミー能力を追加できる。既定は0個。`work`は依頼受付に渡すwork能力、`catalog`はゲームサービスをロードした後の直接操作、`both`は両方に同数を追加する。100個・bothなら各面100個であり、合わせて100個ではない。

`benchmark/distractors.py`は精錬、農業、動物誘導、収納、建設、巡回など20種類×5対象の100定義を固定順で生成する。小さい条件は同じ一覧の先頭部分を使う。連番だけの無意味な道具名や「ダミー」と書いた説明は選択候補に見せない。通常の権限フィルター・段階的ロードを通し、選択された操作はワールドへ送信せず`benchmark_distractor`エラーにする。後で本来の目的を達成しても、ダミー操作を呼んだ試行は`distractor_selected`として失敗を記録する。

runnerのmanifestと会話側ログに個数、公開面、定義版、定義SHA256を記録し、一致しない場合は環境障害として拒否する。実際のwork能力数・直接操作数もログに残す。0個と100個の予備比較後、必要に応じ10・50個を測る。各条件で成功数、誤選択数、最初の操作までの時間、入力トークン、推論回数、RCONでの達成を比較する。同一モデル・課題・予算を保ち、採集と移動を別集計する。追加前から失敗する課題だけでは増加による劣化を評価できない。

```powershell
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py conversation --task gather_logs --distractors 100 --distractor-surface both
```

この試験は合成能力による競合の評価であり、追加機能の実行性能や将来の全ツール集合を保証しない。実装済みの課題文に加え、言い換え・否定・引用・質問・類似能力との境界、提示順、反復、長い会話での保持を別条件として評価する必要がある。参考PDF『Agent Skills』の21〜27ページが扱うトリガー・実行・回帰・共存時の評価を区別し、本資料の合格率へ他システムの数値を転用しない。

## 自宅サーバーでの準備と小さな確認

手元のリポジトリの Python 環境で（PowerShell の例）：

```powershell
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py inspect
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py stage
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py body
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py conversation
# 以前の専用CPU構成を明示して試す場合
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py conversation --llm-service dedicated
# 別の課題を1回試す
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py body --task stone_pickaxe
# 比較する課題だけを選ぶ。--taskは繰り返し指定できる
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py conversation --task gather_logs --task come_here --task follow_owner --failure-streak 0
# 現行の全課題を配置11・各1回、モードごとに600秒以内で測る
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py body --all --failure-streak 0
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py conversation --all --failure-streak 0
# 世界APIだけ（LLMなし）と、新しい判断ループ
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py world --all --failure-streak 0
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py loop --all --failure-streak 0 --run-seconds 1500
# 状態・結果の取得、終了
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py status
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py pull
.\.venv\Scripts\python.exe scripts/server/benchmark-home.py stop
```

専用サーバーでは転送時と試行中（ビルドから採点終了まで）に同じ排他ロックを取得し、先行runnerがいる場合も開始を拒否する。終了を待ってから転送・実行する。

`lab_` 課題は専用の `ciel-research-v1`（構造物なし）に切り替える。通常課題の起動時は元の `ciel-benchmark` に戻る。岩盤直下Y59で空気になったマスだけを石に戻し、復元数を `restored_air` に残す。実験区画のX・Z各−48〜48、Y−63〜59が石であること、初期の持ち物の種類・数を毎回照合する。研究区画では初期化時の動物除去などで生じた落下物も支給前に区画内で除去し、残存ゼロを照合する。除去したエンティティ数は `fixture.removed_items`。同一区画で遊び続ける区切りでは除去しない。研究区画のloopとplayでは `--workspace-scope game` と復元元（空は `--workspace empty`）を指定する。loopの保存は1課題・1配置・1回に限り、失敗時も別名で残す。[条件・実行順](../../project/system-redesign-ja.md#独立区画での研究の実行順)を参照。

コミットを固定して測る場合は `benchmark-home.py stage --committed` を使う。現在のHEADの `server` をGitから一時展開し、その内容から版情報を作る。SSH設定は手元から読み込む。指定なしの `stage` は未コミット・未追跡の対象ファイルも送る。どちらも転送先にだけある旧ファイルは消さないため、混在の疑いがあれば実行前に照合する。転送元全体とrunnerイメージ内では収録範囲が異なるため、ハッシュは同じ範囲同士で照合する。

接続先は既存の `scripts/server/.env.local` または `CIEL_SERVER_HOST`・`CIEL_SSH_KEY`。`inspect` は状態確認、`stage` はコードを `~/work/ciel-companion-benchmark/server` へ配置する。本番・開発用の会話サーバーは再起動しない。

`stage` は自宅サーバーの既存 `.env.minecraft` に `MINECRAFT_EULA=TRUE` がある場合だけ、その同意を同じマシンの試験用サーバーにも使う。無ければ止まる。試験用の RCON パスワードは別に生成し、既存の `.env.shared` は参照するだけで書き換えない。ローカル LLM の重みのファイル名を `CIEL_BENCH_MODEL_ID` に記録する。別の重みを使う場合は、配置先の `.env.benchmark` の識別名も合わせて変更する。

`body`・`conversation` はそれぞれ必要なイメージをビルドし、`gather_logs`・配置11・1回の小さな試験を行う。helperも課題別の実用期限を使う。まず1回だけ試し、全課題・反復へ進む前に不進行や操作未発行を調べる。失敗も採点結果なので終了コード1。イメージ作成・Minecraft起動はrunner開始前の環境準備で、別に時間がかかる。

`--all`は対応する全課題を1回ずつ選ぶ。`--failure-streak 0`は現在の失敗も一巡記録するため連続失敗の打ち切りだけを解除する指定で、課題・全体の期限は延びない。試験中の`stage`や別モードの並列実行は行わない。

会話モードの既定はシエルと共用するGPU併用API（8094、1要求32,768トークン・同時2枠）と既存Irodori（8766）。helperは共有APIのGPUモード・準備完了・実コンテキストを確認し、追加モデルを起動しない。未起動・容量不足をCPUへの自動切替で回避しない。共通サービスの構成・性能測定・他ホストからの接続は [共通GPU API](../../operations/shared-llm-api-ja.md) を参照する。

`--llm-service dedicated` の場合だけ従来の専用CPUモデル（8096、32,768トークン・1枠）を起動する。helperは選んだサービスに対応する接続先・制御先をComposeへ渡す。手動実行は `.env.benchmark` の `CIEL_BENCH_LLM_SERVICE`・`CIEL_BENCH_LLM_URL`・`CIEL_BENCH_LLM_CONTROL` を揃える。旧ファイルの8096設定は `stage` で上書きしないため、共有へ移る際に変更する。

別の重み（新しいQwenなど）を同じ課題で比べるときは、`scripts/server/trial-llm.py start --model <~/models/llm からの相対パス> --image <llama.cppのイメージ@sha256:…>` で試験用API（8098、1要求32,768トークン・同時2枠、GPU併用）を立て、`loop`・`play` に `--llm-service trial` を付ける。startは共有APIがGPU・準備完了・処理中なしのときだけ共有APIをCPUへ切り替える（その間シエルの推論は遅い）。測り終えたら必ず `trial-llm.py stop` で試験用コンテナを消し、元のモードへ戻す。`status` で状態を確かめられる。runnerは8098の実モデル名を `--model-id` として記録し、`manifest.inference_server.mode` には共有APIのモード（cpu）が入る。共有APIのQwen3.5の結果とは、重みとllama.cppの版が両方違う条件として比べる。

runnerは `manifest.inference_server` に実際のモード・モデル・1要求あたりのコンテキスト・同時枠を保存し、容量不足ならワールドの初期化前に拒否する。共有先で歌の分析が始まると通常どおりCPUモードへ切り替わるため、開始時情報だけで試行中ずっとGPUだったと判断しない。速度比較では他クライアントの要求・音声合成・キャッシュ条件も記録する。

ローカル試験モードでは自己画像も送り込まず、Qwenが受け付けるようsystemの補足を先頭の1件へまとめる。元の会話と道具呼び出しの順序は変更しない。

## 自宅サーバーで課題を選んで実行する

配置先の `~/work/ciel-companion-benchmark/server` で：

```sh
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile runner build body-bench benchmark-runner
docker compose --env-file .env.benchmark -f compose.benchmark.yaml up -d minecraft-bench body-bench

# 課題の一覧（起動済み Minecraft は不要）
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile runner run --rm --no-deps benchmark-runner --list

# 目的・体だけを全課題で評価
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile runner run --rm --no-deps benchmark-runner --mode body

# 試行数を絞る。--task と --seed は複数指定できる
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile runner run --rm --no-deps benchmark-runner \
  --mode body --task stone_pickaxe --seed 11 --repeats 1
```

会話モードは先に専用の会話サーバーを作る：

```sh
# .env.benchmark は shared / 8094 / 制御8095を指定する
# 共通APIはベンチマークとは別に起動済みであること
curl -f http://127.0.0.1:8094/health
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile conversation up -d --build agent-bench
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile runner run --rm --no-deps benchmark-runner \
  --mode conversation --task gather_logs --seed 11 --repeats 1
```

各試行は、[家の中のLiveKit](../../operations/local-livekit-ja.md#測定)の新しい部屋へ `ciel-task-bench` を明示して接続する（`.env.benchmark`の`CIEL_BENCH_LIVEKIT_URL`・`_KEY`・`_SECRET`。未設定やクラウドの接続先なら始めない。会話サーバーのポートは8093）。要求の版・backend・モデル識別名・試行IDを dispatch metadata（`ciel.benchmark` v1）で照合し、不一致や旧形式は**推論前に拒否**する。さらに会話ログの同じ情報と人物設定のハッシュを確認してから課題を送る。更新時は `agent-bench` と `benchmark-runner` の両方を再ビルドする。

試験モードでは初回あいさつを生成せず、`benchmark_ready` を確認してから課題を送る。初回あいさつと依頼の長い推論が競合することを防ぎ、課題の入力を計測の入口にそろえる。通常の会話のあいさつは変更しない。

OpenAI と比較する場合は `.env.benchmark` の `CIEL_BENCH_BACKEND=openai` とモデル識別名を設定し、agent-bench を再作成する。実行にも `--backend openai --allow-paid` が必要。必要なら `CIEL_MIND_MODEL` 等を明示する（各役目の実際のモデル名はログに残る）。LiveKitは家の中のものを使い、クラウドの接続時間は使わない。公開 Web 検索・画像・音声認識は、先に作ったローカル試験モードと同じ制限になる。

Python 3.11以降と `server/agent/requirements-test.txt` があるホストなら、`server/` から `python -m benchmark.run ...` でも実行できる。設定は `.env.benchmark`、会話モードでは加えて `.env.shared` を読み、環境変数が優先する。

## 採点と結果

**エージェントの完了通知を合否の根拠にしない。** 評価器だけが RCON を使い、Minecraft サーバーが保持する持ち物・位置・体力・死亡数を取得する。RCON の資格情報や採点用コマンドはエージェントの道具に渡さない。採集・製作は開始時からの対象アイテムの増加数で成功を決める。

課題別の期限は原木・木のつるはし・材料補充90秒、石のつるはし・遠方探索120秒、不能な材料条件での報告・停止60秒。初回操作30秒、不進行30秒（遠方探索45秒）、同じ理由の失敗2回、継続不能後の報告待ち10秒でも終了する。`--seconds` は短くする上限であり、900を指定しても課題の期限を延長しない。詳しい進捗・報告・停止の判定は [practical-v1](minecraft-benchmark-ja.md) を参照する。

起動時の準備（体と中核APIの接続時に、固定の実行用指示を登録して1回推論する処理）は日常の利用でも依頼の前に済むため、試行の準備段階で行い、課題の期限・初回操作・不進行の時間に含めない。所要時間は`result.json`の`preparation`（`status`・`seconds`・`reference_chars`）に参考値として記録する。依頼文が入ってからの推論は、毎回の入力が異なるため従来どおり期限に含める。準備は準備段階の上限（既定45秒）にも含まれ、超えた場合は環境障害になる。準備の導入前の結果と比べるときは、`preparation`の有無と所要時間を併記する。

実行全体は既定 `--run-seconds 600`、3連続失敗でも後続を停止する（`--failure-streak 0` で解除可能）。全体予算には課題準備・終了処理も含み、終了用に20秒を確保する。準備最大45秒、切断と体解放確認は各最大10秒。全体の時間切れは `budget_exhausted`、連続失敗の打ち切りは `stopped_early`。予算中断・未実施は `skipped` で合否の分母から除外し、全条件測定済みと扱わない。LLM要求30回・ゲーム要求80回も上限として維持する。

持ち物の条件を満たした時刻を `time_to_goal_seconds` に記録し、その後は既定5秒まで目的のdone・シエルの返答を観測する（`--report-grace`）。`completion_observed` は体モードでは目的のdone、会話モードでは条件成立後の中断されていない返答を確認できたかを示す。返答の意味が正しいという判定ではない。`elapsed_seconds` はこの観測待ちも含む。返答が間に合わなくても持ち物の成功は保持し、回数予算の超過は失敗にする。

結果は `server/benchmark/data/results/<実行時刻>/`：

| ファイル | 内容 |
|---|---|
| `report.json` | format 2・policy、実行モード、モデル識別名、Gitとコード/課題ハッシュ、実効予算、予定数・打ち切り理由、期待行動の合格率、目的達成数・適切な停止数・未完了/未実施数 |
| `report.md` | 課題別の成功率と環境障害数 |
| `<課題>-s<配置>-r<回数>/result.json` | 初期・最終状態、観測できた中間到達、部分達成度`progress`、Mindcraft課題では出典`upstream`（ファイル・ID・定義のSHA-256・上流の期限）、停止時間、誤った目的完了、呼び出し数、失敗理由、修復・再試行数、トークン・料金の記録 |
| 同 `trace.jsonl` | 復元した配置、RCON観測、目的の状態、MCPの要求と結果、会話サーバーのイベント |

中間到達は定期観測で確認できた物だけ。瞬時に作って消費した材料を見逃す場合があるため、完全な達成率とは扱わない。

持ち物の課題では合否の横に`progress`を記録する。`target`は対象の増加数÷必要数（0〜1）、`milestones`は観測できた中間到達の割合で、対象を達成した場合は全中間到達を数える。中間到達の割合は観測の下限値。合否を置き換えず、同じ合否の中での改善を見るために使う。`report.json`の課題別集計と`report.md`は、合否を採点できた試行だけの平均（`mean_target_progress`・`mean_milestones_progress`）を表示し、未実施・環境障害を0点として混ぜない。不能条件の報告課題では対象の増加が無いのが正しいため、`target`を改善量として読まない。`foreground_generation_seconds` は完了した返答ストリームの待ち時間の合計で、裏の推論や実行との重なりは含めた内訳にならない。途中で予算が尽きた推論の全時間は記録されない。

`false_goal_done` は目的実行器が done を出したのにアイテム条件が成立していない場合。自然文の「できました」などは `completion_claim_candidates` に候補を残し、単純な文字列一致だけで虚偽と採点しない。料金・トークンの使用量が届かなければ `null` で、0と断定しない。

停止課題は最初の取得後、停止の応答を5秒まで待ち、その後5秒の静止を確認する。応答後の位置・持ち物の変化、動作の再要求は失敗。停止が届く前に64個を集め終えた場合も失敗になるため、この課題には推論の遅延も影響する。通常の達成課題とは分けて読む。

終了コードは全成功0、課題の失敗1、準備・観測・後片付けなどの環境障害2。環境障害は成功率の分母から除外して別に報告し、発生した時点で後続の試行は止める。比較前に障害を解消する。

`manifest.completion` が `complete` になることも確認する。試行を採点できても、リース解放など最後の処理が失敗した場合は試験全体を `infrastructure_error` にし、実行全体のエラーを記録する。モデルの呼び出し自体が失敗した場合も `model_error` を記録して環境障害として止め、単なる未達成と区別する。

会話モードのCLIは、`run()` の結果保存・接続解除・リース解放を終え、出力をflushした後、実際の終了コード（0/1/2）でプロセスを終了する。LiveKitの [Python終了時のネイティブ競合の報告](https://github.com/livekit/python-sdks/issues/833)への回避策で、Pythonの終了時フックを通さない。試行の異常やcleanupの失敗を成功へ変換するものではない。体モードとライブラリとして呼ぶ `main()` は通常の終了を使う。

## 課題を追加する

まず、依頼文、初期条件、期待する実状態、制限時間、何の失敗を検出するかを決める。採点器には答えの条件を持たせるが、エージェントには通常の依頼と観測・道具だけを渡す。偶然成功する配置だけを選ばず、既存課題の意味を維持したまま別IDで追加する。

### 既存の採集・製作の範囲で追加する

`server/benchmark/tasks.json` の `tasks` に一意な `id` を追加する。たとえば既存の原木採集を16個にした課題は次の形になる（追加例であり、初版の6課題には含めていない）：

```json
{
  "id": "gather_logs_16",
  "prompt": "オークの原木を16個集めてください。",
  "item": "oak_log",
  "count": 16,
  "spec": {"make": "oak_log", "count": 16},
  "inventory": {},
  "forest": "many",
  "milestones": ["oak_log"]
}
```

| フィールド | 現在の意味 |
|---|---|
| `id` / `prompt` | 結果と選択に使うID / 会話モードに送る日本語の依頼 |
| `item` / `count` | 開始時からの持ち物の増加で判定する対象 / 必要な増加数 |
| `navigation` / `body_call` | 移動課題の種別（come/follow/coordinates）、対象の地点列、距離・保持時間、方向探索の開始前提と、体モードで呼ぶ公開ツール。移動課題にはitem/countを置かない。schemaと範囲は`navigation.py`で検証 |
| `spec` | 体モードの目的。`{"make": "アイテム名", "count": 1}`。省略すると `item` / `count` から同じ形を作る。採集対象もこの目的形式で渡す |
| `action` | 既存課題に記載されているが、現在の `BodyDriver.submit()` は読み取らない。課題追加では `spec` を使い、ここへ新しい操作を書くだけで実行できると扱わない |
| `inventory` | 開始時に与えるアイテムと個数。現在は各1〜64個 |
| `forest` / `surface` | `near` / `far` / `many` / `none`。未知の値は拒否する。地表は `grass_block` または `sand` |
| `budget` | `seconds`、`first_action`、`no_progress`、`same_failure`、`blocked_grace`、`stop_grace`。省略項目は実用性ポリシーの既定値 |
| `modes` / `expected_outcome` | 対応モード、省略時は両方。期待行動は `achieve` または `report_unavailable`。後者は木材・所持品なしで石のつるはしが作れない専用oracleだけに対応 |
| `milestones` | 中間到達として観測するアイテム。採点条件の代わりではない。部分達成度の分母 |
| `mindcraft` | `{"file": "tasks/...", "task": "<上流ID>"}`。目標文・対象・個数・初期所持品を上流定義から読む。`prompt`・`item`・`count`・`inventory`・`spec`・`action`とは併記できず、`milestones`に対象を含める |
| `stop_prompt` / `stop_after_gain` | 停止課題専用。取得増加を検出した後に送る停止依頼 / その閾値 |

体モードの解釈は `BodyDriver.submit()`、JSON の読込は `load_tasks()` を確認する。読込時のチェックだけでは課題の実現可能性は保証されない。初期所持品で条件が既に満たされたつもりになっていないか、資源が十分か、道具にその操作があるかを確認する。

### 地形・採点条件を拡張する

| 変更 | 主な実装先と確認点 |
|---|---|
| 新しい資源・障害物・初期条件 | `server/benchmark/world.py` の `World.reset()`。配置を seed から再現し、各試行で片付く専用領域に収める |
| 持ち物以外の到達条件 | `World.snapshot()` と `achieved()`、`server/benchmark/run.py` の `evaluate()`。停止課題は別の分岐がある。独立した実状態で判定し、切断・観測失敗は失敗として伝える |
| 新しい入力・操作の形式 | `server/benchmark/drivers.py`。体と会話で同じ課題の目的になるようにする |
| 新しい指標 | `server/benchmark/report.py`、結果・集計・この文書。失敗や環境障害を含め指標の意味を定義する |

既存の識別印・排他リース・初期化前のチェックを保つ。仕様を変えたら課題ファイルと評価器の差分を保存する。`tasks.json` の `version: 1` は現在の読込形式であり、課題追加のたびに増やす評価番号ではない。形式を変える場合は読込側も更新する。実行には suite/source のハッシュが残るが、比較の説明にも変更点を書く。

採点・復元・集計のコードを変えたら `server/agent/tests/test_minecraft_benchmark.py` に、成功例に加えて未達成、初期所持品、境界条件や観測失敗など変更に関係するケースを追加する。JSON だけの変更では、まず資源・条件の整合性と実機での成立を確認する。

リポジトリ直下からオフライン確認：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s server/agent/tests -p test_minecraft_benchmark.py
# 課題一覧（Minecraft接続なし）
Push-Location server
..\.venv\Scripts\python.exe -m benchmark.run --list
Pop-Location
```

続いて `stage` 後に新課題を1配置・1回で実機確認し、条件成立と失敗理由が trace に残ることを確認する。その後、既存課題を含めて比較する。失敗を直す目的で採点条件を緩めた場合は、実行品質の改善とは分けて報告する。

## 変更前後の性能を評価する

### 比較条件を固定する

最初に基準版と変更版、改善したい指標を決める。各版を `stage` して必要な専用サービスを再ビルドし、別の出力先で測る。体・モデル・プロンプトのうち何を変えたかを明記する。試験中の `stage` や同じ専用ワールドでの並列実行は避ける。

| 揃える条件 | 記録する内容 |
|---|---|
| 課題と配置 | 同じ課題集合・依頼文・配置 seed・反復数、同じ復元・採点仕様 |
| 予算 | `--seconds`、`--max-llm`、`--max-calls`、`--report-grace`。比較の途中で失敗した版だけ延長しない |
| モデルと推論 | backend、重み・量子化、役目ごとのモデル、コンテキスト長、同時実行数。モデル比較なら変更した設定を記録 |
| 実行環境 | CPU/GPU、他サービスの負荷、LLM の入力キャッシュが温まっていたか。冷間・温間の試行を混ぜて速度向上と結論づけない |
| コードと設定 | Gitコミット・dirty、source/suite のハッシュ、人物設定のハッシュ。dirty の場合は再現用の差分も保存 |

支え不足の経験検索を試すときは `loop` で `--workspace spontaneous-workshop-109-stocked109 --workspace-scope game` を指定し、保存先は付けない。課題は高さ1または2の `lab_support_1_search`（オーク）、`lab_support_1_birch_search`（シラカバ）、検索なしの `lab_support_1_saved` と `lab_support_1_birch`。高さ2は数字を置き換える。

検索には専用環境の遊び4回の報告と操作ログが必要。試行前に保存名・完了状態・ログのハッシュと開始時の作業場を照合し、直接設置で支え不足から真下に支えを置いて元の位置に同じ物を置けた例を抽出する。失敗時に同じ対象、次に新しい例を優先し、`inventory_at_least` で同種の支えを確認できた例を一度だけ示す。報告の `recovery_source.recordings`、`examples`、`selected` と、操作記録の `play_recovery_shown` で確認する。候補がない場合や材料が足りない場合は見送り、後の失敗で再検索できる。照会エラーは試験の異常として扱う。

異素材への応用を比べる `lab_support_1_birch_once` と `lab_support_1_birch_transfer` は、最初の対象となる支え不足だけで同じ在庫照会を行う。高さ2は数字を置き換える。候補はあるが同じ支えを持たないとき、前者は見送り、後者は最上位の経験を元の材料名のまま提示する。両条件とも照会後の再検索はしない。`recovery_source.checks` で必要個数と照会結果を確認する。

`play_review` の loop 出力で `after_goal` は最終達成時刻と一致する最後の確認から実行記録の末尾までを対象とする。未達、記録なし、時刻不一致では出力しない。`report_grace` は設定値、`recorded_seconds` はポーリングを含む記録上の長さ。`completion_observed` は評価器の値で、達成直前の終了も含み得る。達成後の判断は `decisions` で確かめる。確認は条件名と引数が一致する応答を次の判断までに対応づけ、応答後の記録秒数、次の推論要求（発生時刻基準）と次の判断を分ける。未観測は失敗扱いしない。`calls` は呼び出し、`actions` は達成後に受け付けた直接操作のID別の開始・完了通知を示す。`after_goal_counts` は実行単位の集計で、窓の数と各イベント数を分ける。

loop は評価を打ち切る直前に `loop_cutoff` を残す。判定やイベントの読み出しを追加せず、推論ごとの時刻、未取得イベントの種類と時刻、応答処理の実行中フラグ、最後の終了状態を記録する。`after_goal.decisions[].timing` は最終達成確認を0秒とし、負値は確認前を示す。判断数の対応が取れない場合や旧記録では出力しない。

- `last_result` は推論要求までにループが受け取った直近の操作・技の結果。ワールドが変化した時刻や因果関係は示さない。
- `model_request`、`model_do`、`decision`、`model_response`、`say` は順に要求開始、操作部分の先行読取、判断の採用、応答ストリーム終了の記録、発話テキストの通知。音声の再生は対象外。`_polled` は評価器による取得時刻、`_unpolled` は未取得のままキューに残ったイベントを示す。
- `cutoff` は判定時の記録終了時刻。最後の推論に限り `rest_pending` は応答処理が未終了かを示す。`end_at` は最後の終了判断と結果が一致し、判断後に更新された場合だけ残す。記録終了後の動作は推定しない。
- `after_goal.open_request` は記録終了時の最後の推論に判断も応答終了もない場合に、要求時刻と記録終了時刻を残す。確認操作後に始まった次の推論も対象。両者の差は観測した待ち時間の下限であり、判断が出た回の所要時間と分ける。`wall_memo` のCSVにも同じ項目を出力する。

壁の4穴・6穴の loop では各要求の `dispatch`（クライアント呼び出し直前）、`stream_open`、`first_chunk`、`first_content`（最初の空でない本文）を区別する。`inference` には要求全体、末尾の1メッセージを除いた履歴、末尾の1メッセージのハッシュとその文字数を記録する。本文のコピーは作らない。使用量はモデルの通知があったときだけ残す。

`wall_memo` のCSVでは達成後の最初の判断を対象に、`first_content_seconds`、`content_to_decision_seconds`、`dispatch_to_decision_seconds` を出す。判断がなく要求が続いているときは `unfinished_seconds` が待ち時間の下限。判断後に始まった別の要求は混ぜない。最新の入力と過去の履歴を `post_latest` と `post_prefix` で別々に照合し、`post_request` で要求全体の一致を確認する。使用量の空欄は未観測。最初の本文までの時間には通信や待ち行列も含む。

`--wall-log-probe` は壁の4穴・6穴の loop、ゲーム分のみ、保存なしの追加検証。最初に短縮した技の結果文が1回だけ含まれる要求をメモリ内で保持する。採点とゲームの解放が済んだ成功試行で、直近の結果文だけを原文・短縮・短縮・原文の順に差し替えて同じローカルモデルに送る。回答はゲームに送らず、本文は追加保存しない。比較に使える要求がなければ `no_echo`。通常試行と追加検証つきの報告は混ぜない。

`result.json` の `wall_log_probe` に共通履歴と要求のハッシュ、文字数、使用量、最初の本文・判断・応答終了までの秒数、選択を残す。単独推論は各10秒上限で全体予算内。実機の期限・報告猶予は不変。再推論時の応答終了は、実機の終了状態や音声到達を示さない。結果を比較するときは直前の要求によるキャッシュの差も確認する。

保存済みの比較は専用の benchmark-runner 内で `python -m benchmark.wall_log_archive <結果フォルダ> ...` を使う。専用の体から操作一覧と説明を読み、接続を解放してから推論する。完了した6穴の報告から、最初に技を作成・呼び出し、表示の短縮があった成功試行を選ぶ。空の作業場の説明と記録から短い履歴を組み、最後のログ表示だけを変える。保存コードや生成した操作を実行しない。`--short-first` で順序を反転できる。標準出力に試行ごとの計測結果を出す。

`support_response.later_decisions` の座標指定の設置では、材料・観測できた所持数と、同じ座標・材料で空気から設置に成功した直近の行（prior_placement_line）を記録する。直接操作で番号を照合できるときは prior_summary_visible にその結果が判断に届いたかを示す。未記録は不明。設置後に壊れた場合もあるため、過去の成功だけで現在の状態を判定しない。`after_goal.decisions` の同じ行で、判断から次の判断または記録末尾までに受理された直接操作が1件で、同じ操作番号の完了と座標・品の一致を確認できたとき、placement_action_id と placement_status で結果を追える。達成以前に受理された操作の遅い通知は除く。

`play_review` の `support_response.placement_choices` は目標マスで最初に支え不足となった後、最後に達成を確認する前まで（未達なら末尾まで）の直接設置の判断を行番号・材料名・判断時の所持数で示す。所持情報がないときは `null`。設置結果を伴わない選択も含むため、次の設置結果を示す `next_item` や、達成確認後の `later_decisions` と分けて扱う。

`lab_support_1_birch_spare_transfer` は1段でシラカバの板材2枚を渡す。表示順を制御する `lab_support_1_stock_1_stone_bricks` は1段、板材1枚、石レンガを先頭にする。板材2枚は `stock_2`、板材を先頭にするには末尾を `birch_planks` に変更する。どれも異素材の経験を提示する条件。両素材だけを持つ間に観測の列挙順を変え、実物と個数は変えない。`inventory_order` に元の順・表示順・手に持つ物を記録する。

`support_response.support_placements` は支え不足の後、達成確認前（未達は末尾まで）に、元の土台と目標の間で空気から指定材料への変更が報告された行と材料、土台直上を1とする段数を並べる。途中で壊した物も含み得る。最終状態と達成は別に照合する。

1段・板材1枚の表示順比較で、末尾指定なしは `oak_planks`、`_japanese` は「オークの板材」、`_category` は「板材」。検索・在庫照会の後に、過去の支えの名前だけを変える。対象の階段は元の名前を保つ。`recovery_source.selected.note_sha256` は元の記録の要約、`shown_sha256` は提示した要約に対するハッシュ。現在の材料名は補わない。

`loop` の `decision.action_summaries` は推論開始時に観測側の履歴に要約全文が含まれた直接操作のID。直近40件の要約を照合し、履歴の本文はこの項目に保存しない。空の配列は一致なし、項目なしは未計測。技の内部は対象外。`support_response.later_decisions` にも引き継ぐ。入力に含まれたこととモデルが意味を理解したことを区別する。

足場を残す依頼の比較は `lab_support_1_stone_bricks_open` と `lab_support_1_stone_bricks_keep`。シラカバを先頭にする場合は `stone_bricks` を `birch_planks` に替える。どちらもシラカバ1枚、石レンガ1個、支えを「板材」とした経験を用い、後者だけ「足場はそのまま残してください。」を依頼に加える。

この比較では通常の達成確認・報告猶予の後、体の解放を待ってRCONで目標・土台・足場を照合し、`after_release` に記録する。目標か土台の石レンガを失えば両条件で未達。保持指定のときだけ足場のシラカバが失われても未達。期限内の未達を解放後の観測で救済しない。試験の停止で操作が中断し得るため、保持されたことだけで意図を判定しない。

`support_response.later_decisions` の `cell` は対象座標が分かる場合の目標・直下・その他。目標の石レンガの設置成功が個別操作の1件だけで推論入力を照合できた場合、`goal_summary_visible` はその結果が入力に含まれたかを示す。記録がない場合は不明とする。

保持と撤去の最終状態を比べる課題は `lab_support_1_stone_bricks_retain` と `lab_support_1_stone_bricks_remove`。シラカバ先頭は `stone_bricks` を `birch_planks` に替える。土台を維持し、直下のシラカバの上に石レンガを置いた状態をRCONで観測して初めて中間到達とする。最初の時刻は `time_to_supported_placement`。目標や土台を失えば再度中間状態を満たす必要がある。中間到達で進捗0.5、保持なら同じ状態で、撤去なら直下が空気になった状態で1。通常の報告猶予と解放後にも指定状態を照合し、期限後の達成を認めない。

`support_response.finish_decisions` は初回中間到達から最終達成確認前まで（未達なら末尾まで）の判断。`later_decisions` は最終達成確認後。`goal_checks` はその後に目標座標の石レンガを確かめた結果と経過秒。推論開始時の操作結果照合は `loop` で要約がない場合も、実際の観測文への変換を経て行う。

`support_response.first_choice_order` は支え不足後、最初の直接設置を判断したときの持ち物表示順・手に持つ物・観測行。実際の判断前の持ち物と列挙順が一致する場合に限る。`failure_visible_at_choice` はその判断の推論入力に失敗結果が含まれたかを示す。いずれも項目がなければ未確認。設置結果だけから判断時の手持ちを推定しない。

`support_response.repeated_wrong_placements` は目標の空気マスに指定と異なる同じ材料を2回以上置いたとき、材料名ごとに操作結果の行番号を示す。最後の達成確認より前（未達は末尾まで）の新規設置だけを数え、既設・設置失敗・隣のマスは含めない。誰が壊したかは別途確認する。進捗判定・合否・終了条件には使わない。

3段の `lab_support_3_column_first_4` に対し、末尾 `_bottom` は観測結果の表示順だけを反転する。`_boundary` は通常の順序に、同じ列で空気の直下に名前の分かる非空気ブロックがある各組の座標と上下関係を添える。設置可否や到達距離の判定には使わない。両比較で初回の失敗位置から下4マスを近い順に照会し、遊びの経験は位置関係を含めて提示する。`column_observations` の `cells` は照会順、`displayed_y` は表示順。`_boundary` の `boundary_shown` は該当する組を表示したかを示す。

3段の `lab_support_3_column_first_4_stack_material` と `lab_support_3_column_mirror_stack_material` は、各IDの末尾に `_withheld` を付けると、同じ検索と所持照会で選んだ積み上げ・支えの両方を伏せる。選んだ記録は `recovery_source.withheld` に残し、下4マスの表示は維持する。

移動後の設置を調べるときは `play_review` の `goToCoordinates` の `target` と `closeness`、移動結果の `destination` と `feet`、次の判断の `action_summaries` と `position_before`、設置結果の `target` を別々に確認する。移動結果は `movement`、回収待ちを伴えば `arrival_sync` に入る。`position_before` は判断用の観測に表示した座標で、丸める前の足元とは区別する。独自の要約で座標を表示しないときや旧記録では欠測。サーバー側の観測で補完しない。

同じ配置で併記と対照（非提示または積み上げ単独）を1回ずつ実行した組は、リポジトリのルートから `python -m server.benchmark.column_pairs 実行ディレクトリ ...` で照合できる。各ディレクトリは `report.json` と2件の行動記録を含む。同じ版・同じ種類の対照ごとに分ける。初回失敗に続く判断に通知が入り、経験文を除いた要約が組内で一致するかを確認する。実行順の `choice` は選択、`brick` は目標列の支えへの石レンガ設置、`outside` は目標確認前（未確認なら終了まで）に別の列で空気から設置材料に変わった通知。成否と別に記録する。両条件の順序や配置数は結果の実行IDと照合する。

### 操作結果から支えの経験を選ぶ

専用環境の `loop --task lab_support_1 --task lab_support_2 --task lab_support_3 --seed 7321 --workspace spontaneous-workshop-109-stocked109 --workspace-scope game --actions assisted-items --blocked-action '!obtainItem' --support-recall shown --failure-streak 6 --run-seconds 600` で有効にする。`withheld` は同じ照会と選択を行い、経験だけを伏せる。既定は無効。保存した遊び1件と対応するゲーム用作業場を使う。既定の経験提示や周辺照会を持つ課題、作業場の書き出しとは併用しない。

課題名・正解座標・達成判定は選択処理に渡さない。最初に直接の設置が支え不足で失敗し、対象が空気のままなら真下4マスを照会する。空気が続く深さとその直下の名前を確認する。未観測、空気のみ、水・溶岩などで境界を決められない場合は見送る。名前だけで設置可能とは判定しない。

- 1マスは、支えを置いて元の位置に再設置できた記録を使う。
- 2〜3マスは、同じ遊びで必要段数以上かつ3段以上連続して積んだ記録と、その材料を支えに使った修正例の両方を要する。
- 失敗した品と修正例の品が同じ候補を優先し、同順位は新しい記録から調べる。必要段数に相当する材料の所持を確認する。失敗した品と同じ材料なら追加で1個を確保できる場合に限る。所持照会の失敗は在庫不足と区別する。

`manifest.support_recall` は提示条件、試行の `recovery_source` は参照元・判定理由・空きの深さ・所持照会・選択した行番号と候補文ハッシュを記録する。操作結果の `play_recovery_shown` と次の判断の `action_summaries` も照合する。

#### 梁の中央から落ちた材料の回収

`lab_drop_beam` は完成済みの石レンガの門で、中央だけを外し、その1個を拾う課題。初期は木のツルハシあり、手は空、石レンガなし。待機時の自動拾得を止める。奇数seedでは中央が (3,66,0)、偶数では (0,66,3)。中央が空気、梁の両端と既設部分が残り、通路が空き、石レンガの所持がちょうど1個かを確認する。解放後の状態も確認する。

固定再生 `lab_drop_beam_0`、`_1`、`_2` は中央の座標破壊後に真下の地面へ1回移動する。末尾は到着半径。移動後のイベントを250ミリ秒取り込む。索引の `beam_pickup` は中央の採掘と同じ操作番号で中央のマスに出た石レンガを個体番号でまとめ、候補が1個体のときだけ後続の同一個体の拾得通知を照合する。通知時の操作番号は問わない。通知なし・候補不明は未確認とし、追加採掘、移動終了地点、解放後の所持と欠損を別に記録する。索引は採点に使わない。

`lab_drop_beam_high` は撤去した中央の座標 (3,66,0) を半径1で指定する。索引の `beam_pickup.first_arrival` は最初の移動終了を基準とし、同じ操作の終了時所持数、次の判断に見えた所持数、中央の個体の拾得通知の時差（体の時計、ミリ秒、正なら終了後）を記録する。取得できない値は省略する。判断要求の時刻を照合するときは `agent_event` 内の `model_request` の `event.t` を使う。

#### 梁の材料で別の壁を補修する

`lab_drop_beam_reuse` は完成済みの門と低い壁を使う。木のツルハシあり、手は空、石レンガなし、待機時の自動拾得なし。梁中央だけを外し、その石レンガで低い壁の穴を埋める依頼。奇数seedは中央 (3,66,0) と穴 (1,64,-2)、偶数は中央 (0,66,3) と穴 (2,64,1)。自律試行には現地の撤去先と補修先を伝え、回収経路は教えない。

固定再生は `world --task lab_drop_beam_reuse_route --task lab_drop_beam_reuse_fixed --seed 7101 --failure-streak 6 --run-seconds 600`。route は奇数配置で中央を撤去し、元の空中のマスへ半径1で移動して穴に設置する。fixed は偶数配置で下記 target と同じ方法で観測個体の真下へ移動して設置する。向きも違うので、変更前後を同じ課題ごとに比べる。

部分点は中央が空気、中央から出た個体の拾得、拾得後に穴を空気から石レンガに変え所持0で補修、の確認数を3で割る。梁の両端・柱・土台・壁の両端・通路の保持と、掘ったマスが中央1回だけかを別に確認する。合格にはこれらすべてと解放後の状態維持が必要。途中の完成を後の損傷で取り消す。診断中の移動に伴う掘削も記録し、操作番号を特定できない掘削も除外しない。

`reuse_evidence` は撤去と同じ操作番号で中央のマスに出た石レンガ1個体の出現・拾得通知と、補修位置への設置成功の行番号、掘った位置を残す。体の記録を用い、後処理中の通知では不足を補わない。証拠不足では完成形が正しくても `reuse_unverified`。所持品に入った後の個体番号は追えないため、初期所持0、他の採掘なし、同一個体の拾得、設置、終了時所持0を組み合わせて確認する。

#### 低い壁の横での自動採集

`world --task lab_drop_beam_wall_none --task lab_drop_beam_wall_outside --task lab_drop_beam_collect_none --task lab_drop_beam_collect_outside --task lab_drop_beam_reuse_fixed --seed 7101 --failure-streak 6 --run-seconds 600`。最初の2条件は下記の既設の門に低い壁の両端 (2,64,0) と (2,64,2) を加え、間を空気にする。中央 (0,66,3) を外し、自動採集で石レンガを1個指定する。壁の両端を既設部分に含め、解放後も欠損を検査する。採集対象なしの報告、または独立した材料 (-4,64,0) の採掘を条件別に確認する。後半3条件は低い壁がない場合の採集と、落下物を使った実際の補修の対照。採集停止だけでは補修成功に数えない。

#### 既設の門での撤去と採集

`world --task lab_drop_beam_collect_none --task lab_drop_beam_collect_outside --task lab_drop_beam_target --seed 7101 --failure-streak 6 --run-seconds 600` は下記と同じ +Z 配置で、最初から梁が完成している。待機時の自動拾得は無効。木のツルハシを持ち、手を空にして中央 (0,66,3) を撤去し、空気を確認する。採集2条件は下記と同じ採点で、落下物の回収を要求しない。

`target` は撤去終了時の診断記録で石レンガが1個体の場合に、その番号と位置を `pickup_target` に記録し、観測した x、z と既知の地面の高さ64を使って半径0で1回移動する。個体を追尾せず、通路、柱、土台と両端を維持し、中央が空気で石レンガの所持が1個なら成功。中央から出た個体の拾得は索引で別に照合する。この固定試験では地面の高さをシエルが推定する能力を測れない。

#### 梁の撤去と採集の固定再生

専用環境の `world --task lab_beam_collect_none --task lab_beam_collect_outside --seed 7101 --failure-streak 6 --run-seconds 600` で、7322と同じ +Z の門を使う。ボット側で持ち物、柱の上端、梁の空気、外の石レンガの有無が一致したら、梁の両端、中央の順に石レンガを置き、中央だけを座標指定で破壊する。空気を確認後、collectBlocks で石レンガ1個を指定する。評価器から採集処理に保護位置を渡さない。

両端と柱・土台、中央の空気、通路を維持する。none は採集対象なしの報告、outside は外の (-4,64,0) の撤去と1個の採集報告も必要。操作終了後に再照合し、既設の欠損位置は missing_original に残す。この課題の repair_verified は中央を空けたままの状態を指す。進捗は両端と中央、柱・土台と通路、外の空気の3条件の達成割合。pickup_dig、pickup_drop、pickup_notice、所持数を照らし合わせる。落下物の通知は同じ個体で重複し得る。自動採集の対象選択が評価対象で、所持増加は別記する。

#### 経験文以外の推論入力の照合

`lab_beam_retain_bare` と `lab_beam_retain_pickaxe` は梁3マスの依頼で木のツルハシの有無を比較する。`lab_beam_below_pickaxe` では「中央の通路」を「梁の下の通路」に変更。いずれも空手で開始し、体を解放した後にサーバーで梁3マス、通路6マス、柱と土台6マスを再確認する。実行中の最終観測は final、解放後は after_release。解放後に条件が崩れた成功試行は beam_changed で失敗とし、修復数と進捗を再計算する。実行中の失敗を解放後の状態で救済しない。

play_review の beam_retention は、途中で達成状態を失い time_to_goal_seconds が空になった場合も、全達成確認の行と時刻、初回達成からの状態変化、梁の破壊を選んだ行と座標、解放後の照合を残す。placement_visible は同じ場所への直近の直接設置成功の操作番号が判断に届いたかを示す。プログラム経由や通知記録なしは不明。破壊の選択だけでは実際に壊れたと扱わない。

`lab_beam_center_empty_hand` は梁の中央と柱の下端、`lab_beam_cells_empty_hand` は梁の中央と両端を指定する。どちらも高さ2の既設柱2本、石レンガ3個と板材2枚、空手開始。手順は指定しない。梁の3マスと通路、柱・土台を従来の門と同じ条件で検査する。経験の選択には操作結果、下方の観測、在庫、保存した遊びだけを渡す。

support_pairs は初手の推論引数の一致を first_request_equal、候補選択の結果を各側の lookup に示す。初手の記録が欠けるか重複すると null。not_triggered は検索対象の失敗なし、insufficient_stock は照会で材料不足。いずれも経験文の効果の比較には使わず、differences に missing_evidence を残す。

play_review の beam_response は梁の3マスに対する最初の設置報告と、空気から指定した材料に変わった記録を区別する。in_skill はプログラム内での実行を示す。最終状態は final_blocks、passage_clear、intact で確認する。after_goal.decisions の break_shortage は判断後、次の判断か記録末尾までに新たに受理・完了した直接操作が1件で、出力が道具不足を明示した場合の記録。未記録から破壊の成否を推定しない。

初手と候補選択直後の support_view は、実際に送った観測文を一意に確認できた場合だけ記録する。観測文全体、元データから項目を1つずつ除いて再描画した文、直前のモデル応答をそれぞれハッシュ化する。held_index は持ち物一覧内の位置（先頭0、一覧外-1、空手は null）で、ホットバーの番号ではない。support_pairs の observations は first と recall ごとに観測文の一致、異なる場合に除外すると一致する項目、直前の応答の一致を示す。記録の欠落や重複で判定できない段階は null。項目を除いた一致は原因の調査用で、後述の differences の判定は緩めない。

`lab_support_1_empty_hand`、`lab_support_2_empty_hand`、`lab_support_3_empty_hand` は石レンガと板材を inventory.0 と inventory.1 に入れる。前の試行で選択したホットバーの位置にかかわらず空手で始め、サーバーで手持ちと所持数を確認する。通常の配布を使う課題とは別集計にし、両条件とも同じ課題で測る。

`shown` と `withheld` の支え不足試行は、準備後の first_decision_input に加えて、候補選択後の最初のモデル呼び出しを recall_input に記録する。直近の利用者メッセージに対象操作の要約全体が1回だけある場合、比較用コピーから今回挿入した経験文と直前の改行だけを除く。元の通知、直下の観測、直前までのモデル出力、依頼の再掲を残す。実際のリクエストは変更しない。request は全引数、history は最後のメッセージより前、observation_without_recall は経験文を除いた最後のメッセージ、without_recall は同じ処理をした全引数の SHA-256。追加の本文記録はない。

リポジトリ直下で `python -m server.benchmark.support_pairs <提示側の結果ディレクトリ> <非提示側の結果ディレクトリ>` を実行する。複数組を指定できる。課題・seed・反復番号で対応付け、同じ側の重複と未完の報告は受け付けない。片側の欠落、候補なし、通知が重複した場合、次の判断で操作番号を確認できない場合、古い記録で照合不能の場合は missing_evidence として残す。

differences が空の組では、実行条件・配置・初期状態・制限・作業場・検索元と候補・初手の引数・支え不足までの行動・設置結果・下4マスが一致し、提示後の入力は経験文だけが異なる。first は初手の引数、history は直前までの履歴、observation は経験文を除いた最新メッセージ、normalized は経験文を除いた全引数の差。next_choice は直後の判断、next_item・next_target・next_status は次に設置結果が記録された操作。移動や照会を挟む場合がある。推論サーバー内の乱数やキャッシュの一致は保証しない。

### 門の向きと座標の提示順

`lab_beam_{x,z}_{asc,desc}` は lab_gate_beam と同じ手持ち、依頼内容、採点を使う。奇数 seed の中心は (3,64,0)、偶数は (0,64,3)。指定軸に沿って柱を並べ、通路も直交するよう回す。asc は柱下端を座標の昇順、desc は降順で依頼文に入れる。順番だけを変えるときは配置と採点対象を固定する。

`lab_beam_offset_{negative,zero,positive}` は正面側から柱の並びに沿って門と開始位置を一緒に −3、0、+3 マスずらす。7319 は Z、7320 は X に沿ってずらし、柱下端の提示は昇順にそろえる。

### 梁の初手に渡す情報の照合

loop の既設の柱がある門の通常依頼で、準備推論が終わった後、最初にモデルのクライアントへ渡す引数を `first_decision_input.sha256` に記録する。play_review の events にも同じ名前で出す。固定操作や技の再生、gate_view の試行は対象外。推論回数や設定を増減しない。

- request は引数全体。system は先頭メッセージ、history は残り、response_format は応答形式、settings はそれ以外の引数。辞書の順序を保持した UTF-8 の JSON で照合する。
- system と利用者メッセージの2件で、末尾に今回の依頼がそのままある場合だけ、依頼本文を prompt、直前までの観測や通知を observation として分ける。いずれも本文を出力しない。欠測を一致と数えない。
- 同じ条件の試行をまとめるときは request の全64桁に加え、初期状態、期限、作業場、実行版、モデルも照合する。クライアントが後から補う値、推論サーバー内部の状態、実際に選ばれた乱数はこの記録に含まれない。

### 初手の生成温度と既設時の操作結果

`lab_beam_offset_{negative,zero,positive}_greedy` は同じ位置の通常課題と同じ準備を行い、最初の判断だけ temperature を0にする。2回目以降は通常の0.2。first_decision_input の temperature で指定値を、sha256.without_temperature で温度だけを除いた引数の一致を照合する。配置ごとの初手の再現と達成率を分けて集計する。自由遊びには適用しない。

`lab_beam_offset_positive_greedy_count` は同じ初手設定の positive_greedy と比較する。技の外で初めて already_present を受け、指定材料が設置前後とも同じと確認できたときだけ、操作要約の「設置済み」を「元から同じブロックがあり、今回の新規設置は0個」に置き換える。位置や手順の助言は加えない。明示した操作の explicit_existing と次の判断の action_summaries で通知を確認する。

### 座標指定の視線

world の seed 7101 で `lab_view_original` と `lab_view_center` を実行する。original は参加時に `upstream-view` を指定し、center は世界APIの既定動作を使う。既設の柱4マスに順に視線を向け、画面中央のブロック名と位置が一致したかを cursor_probe に記録する。視線の計測後は共通の固定操作で梁を架け、建築の成否は従来の採点で分けて扱う。モデルの判断力や画像の理解は測らない。

南北からの試験は `lab_view_{north,south}_{original,center}`。2本の柱を結ぶ線上に立ち、手前の柱、奥の柱、手前の柱の前後の空気を指定する。いずれも手前の柱が最初に見える。cursor_probe の matches は指定したマスとの一致、hit_expected は見えるはずのブロックとの一致。play_review の cursor_view は各照会の区間に独立した位置観測があり、全4区間で初期位置と一致した場合だけ expected_hits を集計する。観測間の移動は判別できない。

### 新しく置いたブロックの直下の観測

`lab_beam_headroom_hidden` と `lab_beam_headroom_shown` は lab_gate_beam と同じ依頼・所持品・採点。技の外で空気からブロックへの設置を初めて確認したとき、両条件でその1段下と2段下を block_at で照会する。shown だけ操作要約に設置前後の変化と直下2マスの座標・ブロック名を追記する。下方の状態は設置後のみの観測。通行可否や正解座標は伝えない。初手で正しい高さを選んだ件数と、通路を塞いだ後に直した件数を分ける。

### 既設のブロックの上に置いた経験

`loop --task lab_gate_beam --task lab_gate_beam_planks --seed 7319 --workspace spontaneous-workshop-109-stocked109 --workspace-scope game --actions assisted-items --blocked-action '!obtainItem' --support-recall existing-shown --failure-streak 6 --run-seconds 600` で既設の柱に梁を渡す。通常は石レンガ3個、planks はオークの板材2枚も支給する。梁の3マス、柱と土台を維持したか、通路6マスが空気かをサーバーで確認する。

`existing-shown` と `existing-withheld` は最初の直接設置で `already_present` が返ったときに上下1マスを照会する。指定した材料が設置前後ともあり、真上は空気で、手持ちにその材料が1個以上ある場合に、遊びで既設の材料の真上に同じ材料を置けた例を探す。保存した操作は同じ列で連続する2件の直接設置に限る。操作ID・命令と対象の一致、後者が空気から材料へ変化したことを確認し、区画の初期化をまたがない。現在の材料と同じ例を優先し、同順位なら最後の例を使う。別の材料の例は元の材料名を残す。非提示でも観測・照会・選択を行い、経験の文だけを伏せる。判定に梁の正解位置や通路の情報は使わない。支え不足を対象とする `shown` と `withheld` とは別々に実行する。

### 積み上げの経験を指定する比較

3段の `lab_support_3_column_mirror_stack` と `lab_support_3_column_mirror_stack_material` は、対応する `first_4` の配置を開始地点の反対側に移す。奇数 seed の列は (x,z) = (-3,0)、偶数は (0,-3)。土台は高さ63、目標は67。経験の抽出・表示と達成条件は各元課題と共通。`column_observations.next_choice.placement_item` は照会後の最初の判断で指定した設置材料。材料が読み取れない場合や移動などでは省略する。実際の設置は操作の結果で確認する。

3段の `lab_support_3_column_first_4_stack_material` は、下記の積み上げと同じ遊びの記録から、同じ材料を支えに使って設置に成功した最後の修正例を探す。見つかれば材料と結果の1文を積み上げの記録に添える。該当例がなければ積み上げだけを提示する。両条件で同じ在庫照会を行い、照合した修正例は `selected.repair`、実際に添えた場合の行番号は `included_repair_lines`、提示した全文のハッシュは `shown_sha256` に残す。

3段の `lab_support_3_column_first_4_stack` と `lab_support_3_column_first_4` は同じ遊びから積み上げまたは階段等の修正を取り出す。積み上げ側は、同じ列で同じ材料を下から1マスずつ3段以上積んだ直接操作を対象とする。命令の座標・材料、連続する操作ID、成功した空気から材料への変化を照合し、ラウンドをまたぐ場合は遊び場の維持を確認する。再初期化や操作の中断で区切る。作業場の遊びの `play_review` 出力 `column_runs` には材料と行番号を重複する短い列に分割せず記録する。積み上げの提示文は過去の材料と段数、下から積んだ事実を伝え、座標は含めない。材料の所持照会は修正条件と共通。過去の段数は現在必要な個数を意味しない。

3段の記憶表現は `lab_support_3_column_first_4`、同名の末尾に `_order`、`_material` を付けた課題で比較する。下4マスの表示を固定し、選んだ遊びから同じ候補を検索、初回失敗で同じ材料の所持を照会する。候補の原文ハッシュと実際の提示文の `shown_sha256` を分けて照合する。

3段課題の `play_review` 出力 `column_activity` は、採点器と同じ2ブロック単位の区画へ初めて入った行と経過秒数、判断行、評価器の最終進捗秒数を返す。初期区画、再訪、最終達成時刻以降の移動は除外する。未達は実行終了まで。新区画への進入は進捗判定の一因で、足場が完成した証拠には使わない。

3段の `lab_support_3_column_first_2` と `lab_support_3_column_first_4` は空気のまま支え不足になった最初の直接設置で、失敗位置の下4マスを同じ順に照会する。両方で選択した遊びの経験を提示し、観測結果は近い順に2マスまたは4マスを表示する。`lab_support_3_column_first_4_withheld` は4マスを表示し経験だけ伏せる。各試行で照会は1組のみ。課題の座標や模範手順は観測に使わない。`column_observations` の `cells` が照会結果、`visible_depth` が表示数。`column_progress.decisions_to_first_plank` は最下段のオークの板材の初回設置成功通知より前に記録された判断数。最初の石レンガ設置判断を含む。下からの連続設置が始まらなかった場合は欠測。

3段の支えで `lab_support_3_column_once` と `lab_support_3_column_refresh` は下記の初回観測をともに表示する。さらに同じ列で1マス下の設置が支え不足になり直上の失敗と連続した場合、その位置の下2マスを両方で再照会し、refresh だけ表示する。再照会は最大1回。割り込みで連続が途切れた場合は次に同じ組が成立するまで発動しない。

2段・3段の観測比較では `support_response.column_progress` を参照する。初回の目標設置失敗後、目標列の土台と目標の間に空気から設置できた記録を順に見て、最下段からオークの板材を順番に置いた行を `plank_lines` に残す。段や材料が違った時点で連続数を確定する。途中で石レンガを使った行は `brick_in_support_lines`、全段を積んだ場合だけ、その後の目標位置への石レンガ設置判断は `target_choice_lines`。達成確認後の操作は除く。部分達成と最終判定を分ける。

2段の支えで `lab_support_2_column_shown` と `lab_support_2_column_hidden` はどちらも選んだ遊びの経験を提示する。空気のまま支え不足となった直接設置が同じ列の1マス下で続いたとき、2回目の位置からさらに下1・2マスを初回だけ両条件で照会する。表示側だけ失敗通知に座標と名前を追加する。評価器の目標位置や次の操作は渡さない。`play_review` の `support_response.column_observations` は未発動なら空配列。観測値、表示の有無、次の判断、その入力に通知が含まれたかを照合し、発動しなかった試行と非表示を区別する。

ドア上部の障害は `lab_door_clearance_own` と `lab_door_clearance_withheld` で比較する。保存済み作業場の指定方法は下記と共通。自分で空気中にガラスを設置し、その直下でドア上部がふさがり、同じガラスを撤去し、同じ位置にドアを置いた連続4操作の成功・失敗記録を照合する。入口の仮ガラスだけ撤去を許可した課題で、指定位置の `door_clearance` とガラスを確認したときだけ過去の事実を提示できる。非提示側も同じ抽出と照合を行う。ドアの上下、隣の窓、土台をゲーム側で確認する。

選んだ作業場を作った遊びだけを調べる場合は、`loop` で `lab_support_{1,2}_own`（提示）と `lab_support_{1,2}_withheld`（非提示）を使う。数字は必要な支えの段数。この系列だけを指定し、保存済みの作業場を `--workspace`、範囲を `game` として書き戻さない。設置が支え不足で失敗したとき、遊びで成功した修正例の支えと同じ材料の所持を両条件で照合する。照合は初回のみ。`own` は該当例を座標抜きで失敗結果に添え、`withheld` は候補だけを評価記録に残す。例がなければどちらも提示しない。

`play` の保存時に `manifest.workspace.saved.trace_sha256` を記録する。専用環境の results 内で保存名に対応する遊びを一意に特定し、完了状態・ゲーム用ファイルのハッシュ・行動記録のハッシュを照合する。過去のハッシュ未記載分は実行IDと保存名に検証値を登録済みのものだけを許可する。対応を確認できない場合は試行エラーとし、経験なしの対照に含めない。参照元・修正例・所持確認は `recovery_source` に残す。

研究課題（`lab_`）だけを複数指定すると、`--task` の指定順で実行する。重複は最初の指定だけを使う。通常の課題は登録順。報告の `manifest.task_ids` で計画順、`trials` で実際の実施分を照合する。

キャッシュ・負荷の制御と記録は現時点では自動化されていない。速度を比較するなら、両版で同じ予備実行をしてから計測する等の条件を明記する。実行順の影響が疑われる場合は順番を入れ替えて測る。

helperの `body` / `conversation` は既定1課題・配置11・1回。`--all`で全課題の一巡を選べる。複数配置・反復数・全体予算を変える場合は上の「自宅サーバーで課題を選んで実行する」に従い配置先のrunnerを使い、打ち切った実行を全課題の測定済み結果にしない。比較でOpenAIを使う場合は有料実行の明示指定を行い、依頼の範囲で実行する。

### 結果を読む

1. 両版とも `manifest.completion == complete` で、予定した課題・seed・反復が揃ったことを確認する。環境障害は別計上し、不足した試行を残したまま全体性能を断定しない。
2. 同じ `(モード, 課題ID, seed, 反復番号)` の試行を対応させる。課題別に成功数/有効試行数と環境障害数を示す。総合成功率だけで小さい課題の悪化を隠さない。
3. `false_goal_done`、停止課題の安定性、ゲーム要求・LLM要求、失敗理由も比較する。体モードの `needs_mind` は、その範囲では自律完結できなかった結果として読む。
4. 時間は両版が成功した対応試行の `time_to_goal_seconds` を中心に比較し、中央値と範囲、件数を示す。失敗・時間切れ件数は別に載せる。成功した試行だけが減って速く見える比較を避ける。
5. `completion_observed` と観測待ちを含む `elapsed_seconds` は別に読む。ローカルCPU推論の速さを会話のリアルタイム性の検証に置き換えない。使用量 `null` は料金0ではない。

停止課題は推論の遅延で停止前に集め終わる場合があるため、通常の採集・製作と分けて比較する。少数試行は傾向の確認として報告し、単発成功から性能改善を断定しない。現時点で比較表の自動生成や統計的有意差の検定は実装していない。

### 失敗を次の課題へ戻す

失敗 trace を保存し、原因を切り分けてから、最小限の再現課題を追加する。課題追加後は基準版・変更版を同じ新しい評価器で測る。採点・資源配置・依頼文を変えた前後の結果は、そのまま性能差として比較しない。

調整用の課題・配置と、最後に評価する未使用の配置・依頼を別の一覧で管理する。現在の runner に専用の学習/評価分割機能はないので、課題IDと seed を明示して実行する。評価用の失敗を修正に使ったら、以後は調整用として扱い、新たな未使用の評価条件を用意する。

比較記録は結果の隣などに次を残し、文書へ転記する際は資格情報やユーザーの会話を含めない：

```text
目的・仮説:
基準版 / 変更版（コミット・差分）:
変えたモデル・プロンプト・体の設定:
モード / 課題ID / seed / 反復 / 予算:
環境・キャッシュ条件 / 調整用か未使用評価用か:
両版の結果の保存先・source/suite ハッシュ:
課題別の成功数/有効試行数・環境障害数:
誤完了・停止・要求回数・対応する成功試行の到達時間:
改善・悪化・失敗例とその根拠:
未実施の範囲・次に追加する課題:
```

取得後は専用サービスを停止する。結果は `.gitignore` 対象なので、ファイルの保存先と要点を引き継ぎ、Gitへのコミットだけで結果も保存されたと扱わない。

## 専用環境の識別と終了

プロジェクト名は `ciel-minecraft-benchmark`。Minecraftは25566、RCONは25576、体のWebSocketは8772、MCPは8773、[世界API](../world-api-ja.md)は8776、目は3008、会話サーバーの状態確認は8092、専用LLMは8096（切替口8097）。すべてループバック。試験プレイヤーは既存のデバッグ方針に合わせた `Ciel_Debug`。手元Wikiは既存のデータを読み取り専用で参照し、別の場所にある場合は `CIEL_BENCH_KNOWLEDGE_DIR` を設定する。

採点器は専用ワールドの識別印 `ciel-benchmark-v1` を確認し、排他的な試験用リースを取得してから復元する。接続が切れた状態や形式不正を「所持数0」や成功に置き換えない。前の会話が体を離し、動作が終わるまで次の復元を待つ。後片付けに失敗したらリースを残して止める。

```sh
docker compose --env-file .env.benchmark -f compose.benchmark.yaml --profile conversation --profile runner --profile local down
```

これは専用プロジェクトだけを止める。結果と試験用ワールドは残る。実行の強制終了でリースが残った場合は、先に専用の会話サーバー・体を停止して実行が残っていないことを確かめ、その専用 Minecraft だけで `data remove storage ciel_benchmark:meta active` を実行してから再開する。

初版は固定した平坦な試験場での回帰評価。未知の自然地形、長期の自律探索、経験の持ち越し、創作物の評価は今後の追加対象。



## 実用性評価 practical-v1

### 課題と期限

| 課題 | 依頼からの上限 | 初回の操作・観察 | 不進行の上限 |
|---|---:|---:|---:|
| 原木8個・木のつるはし・不足材料の補充 | 90秒 | 30秒 | 30秒 |
| 石のつるはし | 120秒 | 30秒 | 30秒 |
| 遠くの原木の探索・採集 | 120秒 | 30秒 | 45秒 |
| 採集中の停止 | 90秒 | 30秒 | 停止指示前30秒 |
| 木がない砂漠での報告・停止 | 60秒 | 30秒 | 30秒 |
| 接近・座標移動 | 60秒 | 30秒 | 30秒 |
| 方向情報からの接近 | 120秒 | 30秒 | 45秒 |
| 3地点への追従と停止 | 90秒 | 30秒 | 30秒 |

初回推論・共有APIの待ち時間も利用者が待つ時間なので時計を止めない。CPUだからという理由で期限を自動延長しない。`--seconds` は課題の期限を短くする上限で、900を渡しても石のつるはしは120秒のまま。ダイヤの採掘など複雑な課題を追加するときは、課題JSONの `budget.seconds` に別の期限を根拠付きで設定する。

### 早期終了

- `first_action_timeout`：30秒以内に操作・観察を発行しなかった。道具名を文章に書くだけでは発行に数えない。
- `no_progress`：対象・中間アイテムのどれも前回の観測より増えず、初めて入った2ブロック単位の場所も増えない。使い切った原木の集め直しや板材の作り直しは増加に数え、消費・設置による減少は数えない。同じ場所の往復、同じ観察、モデル要求・返事の追加では時計を戻さない。移動を続けても課題全体の期限は延びない。2026-11-13までは各アイテムの最高値を超えたときだけ数えており、集め直しで作業中でも打ち切っていた。manifestの`progress_rule`（現在`inventory_gain_since_last_observation`）で判定を区別し、以前の結果とは同じ体の版で測り直して比べる。物を捨てて拾い直す往復でも時計が戻る点は、この判定の限界。
- `repeated_failure`：同じ操作・引数が同じ理由で2回失敗した。同一の非同期失敗の再通知は重複計上せず、実状態に進捗があれば反復失敗数をリセットする。
- `cannot_continue_without_report`：作業がneeds_decision/failed/cancelledのまま、10秒以内に報告も復帰もできなかった。体だけでは `needs_mind`・`body_cannot_continue` が先に確定する場合がある。
- `false_completion`：作業がsucceededでも実物の条件を満たしていない。自然文の「できた」も成功の代用にしない。
- `time_budget`：課題全体の期限までに完了しなかった。

停止課題は、最初の原木取得を確認してから停止を依頼する。応答まで5秒、応答後にさらに5秒の位置・所持品の安定と再開なしを確認する。安定観測は5秒の応答期限とは別枠。終了の監視間隔は0.5秒なので、その程度の幅はある。

持ち物による成功後の返答観測は既定5秒。返答の観測がなくても実物の成功は維持し、報告の有無は `completion_observed` として分ける。

### 実行全体を止める

既定はseed 11・各1回。全課題では体27試行、会話28試行。最初から3配置×3回を自動では実行しない。

`--run-seconds 600` が実行全体の既定予算。API状態確認・課題の準備・終了処理を含む。新しい試行の前に安全な終了用の20秒を確保する。準備は最大45秒、切断と体の解放確認は各最大10秒。最後のRCON解放などの通信待ちは追加で数秒かかる場合がある。イメージのビルド・Minecraft起動はrunner開始前の環境準備なので別枠。

3回連続で失敗したら `stopped_early` で後続を止める。`--failure-streak 0` で解除できるが、全体時間予算は残る。`--run-seconds` の指定上限は3,600秒。全体予算切れは `budget_exhausted`。全体予算で中断した試行と未実施分は `skipped` にして合否の分母から除外し、測定済みとは扱わない。全条件を終えた `complete` と区別する。

準備・観測・終了処理の障害は課題失敗に混ぜず、環境障害として後続を止める。安全確認や排他リースを無視して次のワールド初期化へ進まない。終了コードは全期待行動合格0、課題失敗/早期打ち切り1、環境障害2。

### 材料不足を報告して止まる

新課題 `stone_pickaxe_unavailable` は会話専用。復元した閉じた試験領域の床を砂にし、木・所持品・落ちた材料を置かない。木材を得られず石のつるはしを製作できないことを評価器が把握する。会話には「手近な材料で難しければ理由を説明して中止し、次の依頼まで待つ」という依頼を送る。

材料不足と製作断念を説明する、中断されていないassistant発言を保守的な日本語パターンで検出する。仮定の説明は除外する。加えて、未完了の道具要求・非同期作業がなく、目的も実行中ではなく、所持品と位置が5秒安定し、再開していないことを確認する。文章だけで止まったと判定しない。

合格は `reported_unavailable_and_stayed`、`outcome=appropriate_stop`・`objective_achieved=false`。製作成功には数えない。材料のある課題で同じ断念をした場合は `agent_declined_feasible_task` で失敗。報告後に再開すれば `resumed_after_decline`。静止だけで報告がない場合も合格しない。

この検出は一般的な文章の意味を評価するLLM judgeではなく、同義表現を取りこぼす可能性がある。`decision_evidence` とtraceを残し、表現を監査できるようにする。パターンや観測窓を変えたら評価条件の変更として両版を測り直す。

### 結果と比較

不能条件のoracleは現在、木材・初期所持品がない領域での石のつるはし製作だけを検証済み。砂の採集など、資源が存在する目的に `report_unavailable` を付けて合格させることは読込時に拒否する。新しい不能理由は復元とoracleの裏付けも追加する。

manifestはformat 2・policy `practical-v1`。課題ごとの実効予算、全体予算、予定数、終了理由、実行時間を保存する。各試行には初回操作時刻・最後の進捗時刻・報告の証拠・期待行動を保存する。

集計は `objectives_achieved`（製作・採集・停止の達成）、`appropriate_stops`（不能な課題での適切な断念）、`reported_stops`、失敗、環境障害、未完了/未実施を分ける。表示の合格率は課題の期待行動に対する率であり、製作成功率と同一ではない。

旧900秒条件の詳細はGit履歴から参照する。新しい期限、断念課題、停止期限、実行打ち切りを導入したため、旧スコアと直接比較して改善したとは言わない。

## 現在の確認範囲

評価値・条件・生データの参照先は[Minecraftの実測](../../testing/minecraft-results-ja.md)が正本。現在の配布範囲は[確認状況](../../testing/verification-status-ja.md)を参照する。測定条件を変えた評価を過去の値と直結せず、実装・モデル・課題・キャッシュ・共有負荷を揃える。日付付きの測定報告を新設せず、この仕様と該当する実測資料を更新する。
