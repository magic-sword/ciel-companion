# 世界API

> 責務：中核がゲームを動かすHTTPの約束（再設計の段1）。窓口・受け持ち・操作・出来事・確かめ・作業場とMinecraftでの実装状況。

この約束は[再設計案](../project/system-redesign-ja.md#世界apiゲームとの約束)の段1で、Minecraftの体に今のMCP（[環境MCP](game-environment-mcp-design-ja.md)）と並べて足した。段2の判断ループ（`server/agent/world_loop.py`）がこれだけで遊ぶ。会話サーバーに`CIEL_WORLD_URL`を設定したときだけ使い、本番・開発は未設定（既定はMCPの経路）。

## 判断ループ（段2）

`world_loop.py`の`WorldLoop`は、1回の推論で「今すること」を一つ（`act`・`check`・`stop`・`wait`・`end`）と、博士へ話す言葉を決める。指示は`config/prompts/world_loop.md`（人格の`character.md`と`reply_frame.md`で挟む）、ゲームの説明書は`/docs`から差し込み、操作名は`/actions`の閉じた選択肢にする。

- 動く操作は世界の側で終わるまで走り、ループは推論せずに出来事を待つ。博士の言葉、操作の終わり、倒れた等で起きる。
- 決定は`do`を先に書き、`say`が後ろに続く。`do`が書けた時点で体を動かし、話す言葉は書き終えてから渡す（推論の中央値で、`do`まで3.5秒、全体4.1秒）。
- `stop`と`end`のあとは、博士の次の言葉まで推論しない。止まった知らせ等は、次の決定にまとめて渡す。
- 声（段3）：会話サーバーに`CIEL_WORLD_URL`（と`CIEL_WORLD_JOIN_KEY`）を設定すると、MCPのゲームの環境を使わず、`world_voice.py`の`WorldVoice`がゲーム中の博士の言葉をこのループへ渡す。最初の決定の`say`をその返事として声にし、操作が終わったあとの`say`は口（`mouth.py`）から決まった文として話す。「止まって」だけの言葉は推論を待たずに`/stop`する。固定の指示は人格・感情の印・好み・遊び方・博士のこと（[中核の記憶](../services/core-memory-ja.md)）・返事の前提。本番・開発は設定しておらず、今のMCPの経路のまま。アプリの作業表示（`goal.state`）はこの経路では出さない。

### 作業場・振り返り・自分から遊ぶ（段4）

- **作業場を読む。** ループは会話の始めと振り返りのあとに、作業場（`world_workspace.py`）を読み、説明書のあとに置く（`world_loop.md`の`{workspace}`）。知っていること（`game/KNOWLEDGE.md`、番号`K1`…付き）、技の名前・使う場面・引数（`game/skills/*.js`の頭の行）、このワールドの場所（`world/places.json`）。場所と出来事の保存先は `world/` でのみ扱い、内部の worlds ディレクトリはゲーム共通の読み書き・一覧から除く。
- **技を書いて使う。** 技はシエルが自分で書くJavaScriptのスクリプト（下の[技のスクリプト](#技のスクリプト)）。決定に`write_skill`（名前・使う場面・引数の名前・コード）が常にあり、作業場に技があれば`skill`（名前の閉じた選択肢と、引数のJSON）と`read_skill`（行番号つきで中身を読む）が加わる。
  - `write_skill`は頭の`// when:`・`// args:`をループが付け直して`PUT`する。名前は英小文字・数字・`_`の3〜40文字で、操作の名前と違うもの。文法の誤りは世界が断り、その理由を次の決定に渡す。書いた技はすぐ`skill`の選択肢に加わる。
  - `skill`は`/run`へ送り、`skill_done`まで推論せずに待つ。技の中の操作の終わりは次の決定に渡さず、`skill_done`の結果（戻り値・誤りの行・ログ・操作の数）をまとめて渡す。同じ技を同じ引数で3回続けて選んだら動かさずに知らせる。
  - Minecraftの skill_done には技の開始時と終了時の持ち物を inventory_before・inventory_after として添える。観測できなければ null。同じ接続で終了した技のうち、両時点を観測できた実行例を直近12件までメモリ内に保持する。中止分を除く。read_skill を選ぶと同名・同じ本文の版に一致する直近3件までをコードに添える。持ち物は各16品まで、操作名は末尾6件、文字列の戻り値またはエラーは240文字まで。技の自己申告と所持数は区別する。区切りで会話履歴を消しても使え、再接続で消える。作業場のファイルや長期記憶への自動転記は行わない。
  - 失敗したら`read_skill`で読み、同じ名前で直す。部分修正は通常は無効。比較課題で有効にした場合は直近に読んだ技に限り`edit_skill`を選べる。`edits`の各要素は元の1始まりの行番号`start`〜`end`（両端を含む）と置換後の`code`（空なら削除）。重複・範囲外・用途や引数の変更・無変更を拒み、全体を`write_skill`と同じ文法検査・版照合を通して保存する。保存後と版競合後は再読する。全体の書き直しには`write_skill`を使う（`world_loop.md`）。何を書き・直し・直ったかは、ベンチマークの`benchmark/skill_stats.py`が記録から数える。
  - 技は場所を`place(名前)`で受け取り、座標を書かない。別のワールドでは`null`になる。
- **振り返る。** 区切り（頼みが済んだ・止めた・遊びの一回が終わった）で、同じ文脈に`world_reflect.md`を足して1回推論し、知っていることの追加・直し、場所、出来事（`world/EPISODES.jsonl`）、博士と話したくなる思い出を決めさせる。技は途中で書くので、振り返りでは書かない。書いたら会話の履歴を捨て、作業場から始め直す。
  - `verified`は、その区切りで世界の`/check`が`true`と答えた`check_id`があるときだけ書く。無ければ`hypothesis`に下げ、下げた数を記録する。誤りは`refuted`にして残す。
  - 件数の上限：1回で知っていること6件・場所4件、作業場全体で知っていること80件・場所30件、技は読むのを30件まで。
  - 思い出は、声の経路では中核の記憶の日記（`game_event`）へ書く。
- **遊び中の再判断（試験設定）。** 世界APIの声経路では `CIEL_PLAY_STYLE`、専用実験では `--play-style` で切り替える。既定の `baseline` は従来通り。ほかの条件は `world_autonomy.md` の段落を順に加える。博士の依頼に移ると通常の判断形式に戻す。
  - `timed` は1回の推論で `do` の操作・技と `next_think_after`（1〜60秒）を選ぶ。操作や技の終了、博士の入力、危険を知らせる既存のイベントが先なら待ちを切る。時刻が来ても操作は取り消さず、進行中の表示を見て `wait` で継続、`stop` で停止などを選ぶ。照会は即時に戻る。
  - `optional` では `reflect` を選んだときだけ追加推論で振り返る。通常の区切りでは履歴の整理と作業場の再読込だけを行う。
  - `inline` は同じ決定の `say` の後に `remember` を加える。空文字は記録なし。作業場が使える場合だけ、1件160文字までを仮説として区切りで保存する。振り返りの追加分を優先して計6件以内。中核の日記には送らない。
  - 比較試験の `--carry-history` は inline の判断数上限で区切るときだけ、通常の履歴上限40メッセージのうち、次の12判断用に24件を空け、直近16件まで観測と応答を維持する。作業場を読み直し、前の区切りの証明・確認IDは破棄する。博士の発話・自分で選んだ終了や振り返りには適用しない。
  - `context` はさらに直近12決定の名前と種類数を次の遊びの開始時に渡す。行動は指定しない。
- **自分から遊ぶ。** `play()`は`world_play.md`を合図に、自分で選んだことを1回（12決定まで）進める。声の経路（`WorldVoice`）は`CIEL_WORLD_PLAY=1`のとき、博士の言葉が`CIEL_PLAY_IDLE_SECONDS`（既定60秒）無い間に遊ぶ。1日（日本時間）の決定は`CIEL_PLAY_DAILY_DECISIONS`まで。0は上限なしで、判断ループのモデルがローカルのときだけ遊ぶ（料金がかからない）。数は会話サーバーの中だけで持ち、再起動で0に戻る。博士の言葉が来たら、振り返りの途中でもやめて博士を先にする（履歴は次の区切りまで残る）。本番・開発は設定しておらず遊ばない。

## 構成

- 実装は`server/minecraft/src/world/`（`server.js`・`docs.js`・`events.js`・`checks.js`・`workspace.js`・`skills.js`・`skill-worker.js`）。
- `WORLD_PORT`を設定したときだけ、`BODY_HOST`（既定`127.0.0.1`）で開く。本番・開発の体は設定しておらず、開かない。ベンチマークの体（`compose.benchmark.yaml`の`body-bench`）は`8776`。ベンチマークの体は拠点を持ち越さないので、ワールドIDだけを`CIEL_WORLD_ID_DIR`に置く。
- 体を動かせるのは1つだけ。世界API・MCP・WebSocketの会話の誰かが受け持っていれば、`/join`は`409 busy`。
- 世界APIが受け持つ間、体のLLM（Mindcraftの会話ループ）は使わない（`runner.direct`）。操作は[体の命令](body-command-lifecycle-ja.md)の1件として走り、所有権・置換・停止確認は今の`BodyCommands`のまま。モードが操作を中断して体のLLMへ問い直す所は、`body_message`の出来事として呼ぶ側へ渡す。

## 接続先の機能と切替

`GET /actions` の `capabilities` は文字列の配列。Minecraftの体は使えるときだけ `workspace` と `skills` を返し、確認可能な述語を `checks` に列挙する。新しいゲームの最小例は次の形。

```json
{"actions":[{"name":"pass","query":false,"params":[]}],"capabilities":[],"checks":[]}
```

- 空配列なら作業場ファイルの読み書き・技・振り返り用の推論を行わない。`workspace` だけなら知識と場所を使い、技を読み込まない。`skills` は `workspace` を必要とする。現行の技はJavaScript形式に限る。
- `capabilities` を省略した旧接続先では従来通り作業場を探す。旧形式で作業場が404なら接続中は再照会せず、技を外す。確認項目を省略した場合にMinecraftの既定一覧を使うのは、作業場が404でない旧形式だけ。
- `world_loop.md` と `world_play.md` の行頭の `[world:skills]`、`[world:workspace]`、`[world:checks]`、`[world:full]` は対応する機能があるときに使う行。full は3つすべて、先頭の ! は逆の条件。説明書を挿入する前に行を選び、印を外す。
- `WorldVoice.switch_world(url, join_key=...)` は信頼するホストから明示的に呼ぶ。会話モデルに接続先を指定させない。処理中・博士への確認待ちは切り替えを保留する。手が空いている場合も旧世界の `/stop` で停止と非閉塞を、`/leave` で退出成功（HTTP 200で `{"ok":true}` または旧形式の `{}`）を確認してから新しいクライアントと判断ループを作る。失敗時に2つの世界を同時に操作しない。旧世界から退出後に新世界へ参加できなければゲームなしの会話に戻る。
- 会話側の人格と遊びの1日上限を引き継ぎ、接続鍵・説明書・語彙・作業場の内容・操作ID・イベントの読取位置は接続先ごとに分ける。アプリからの動的な切替は未接続。起動時の接続先は従来通り `CIEL_WORLD_URL` で選ぶ。

## 窓口

トークンは`/join`が返す。`/health`・`/docs`以外は`Authorization: Bearer <token>`が要る。`WORLD_JOIN_KEY`を設定すると、`/join`にもその鍵が要る。

世界ごとの観測と出来事は `server/agent/world_facts.py` が判断用の文に変換する。接続中の `/observe` に空白以外の文字列 `summary` があればそれを使い、省略時はMinecraftの観測項目を読む。明示的に `connected: false` の場合は切断を優先する。出来事にも空白以外の `summary` があれば説明文に使う。完了の判定には引き続き種類とIDが必要。ワタリテの `turn_started`、`log`、`signal`、`battle_ended` を扱い、勝敗は `Won` と `Lost` だけを確定とする。

`/actions` の任意項目 `checks` は、その世界で使える確認操作名の配列。空配列の場合は判断の選択肢から `check` を外す。重複は最初の順でまとめ、配列以外や空の名前は接続時にエラーにする。

| 窓口 | 内容 |
|---|---|
| `GET /health` | 受け持ちの有無、ゲームに入っているか |
| `GET /docs`（`/api.md`） | ゲームが書く説明書（Markdown）。進め方、操作の一覧と引数、出来事、確かめられる述語、作業場 |
| `GET /actions` | 操作の一覧のデータ（名前・調べる操作か・引数の名前と型）。呼ぶ側が決定の形を、操作名の閉じた選択肢にするため。任意の `speech_vocabulary`（`version: 1`・`language: ja`・`terms`）を添えると、接続中にWhisperの認識候補へ加える |
| `POST /join`・`POST /leave` | 受け持つ・返す。`/join`の本文`{"exclude": ["obtainItem"]}`で、その受け持ちで使わない操作を外せる（`/actions`・`/docs`・技の中の操作も外れる）。`WORLD_IDLE_MS`（既定120秒）呼ばれなければ返したことにする。返すと体の操作を止め、その場で待つ |
| `GET /observe` | 今の様子（今の`game://state`と同じ要約、体の命令の状態、ワールドID、博士の居場所`owner_seen`、博士が指した物、直前の操作の結果、出来事の番号）。近くの人の一覧は16ブロックで切るので、博士の居場所は見えていれば距離によらず別に出す |
| `POST /act` | 操作を1つ。`{"action": "collectBlocks", "args": ["oak_log", 8]}`か`{"command": "!collectBlocks(\"oak_log\", 8)"}`。`wait_ms`（120秒まで）で終わりを待てる |
| `POST /run` | 作業場の技を動かす。`{"skill": "get_logs", "args": {...}}`。すぐ`run_id`を返し、終わりは`skill_done` |
| `POST /stop` | 動いている技と操作を止め、止まったか（`stopped`）と、止まらず塞がったか（`blocked`）を返す |
| `GET /events?after=&wait_ms=&limit=` | 番号付きの出来事。`after`より後を返し、無ければ`wait_ms`（30秒まで）待つ。古い物は1000件で捨て、捨てた範囲を読もうとしたら`dropped` |
| `POST /check` | 述語を世界の観測だけで判定する。`check_id`・`result`（`true`・`false`・`unknown`）・`observed` |
| `GET /workspace`・`GET/PUT/POST /workspace/<path>` | 作業場の一覧・読む・版付きで書く・`.jsonl`へ追記する |

## 操作

Minecraftの `/join` で `exclude_direct` を指定すると、直接の操作一覧・説明書・呼び出しからだけ指定した命令を外す。技の内部にも適用する制限は引き続き `exclude` を使う。遊び試験の `--single-wait` は `exclude_direct: ["wait"]` で判断の待機だけを提示する。指定しない場合は従来通り。外からの照会・引数検査エラーでは実行中の技を取り消さない。

Minecraftでは、固定版Mindcraftの命令をそのまま操作として出す（説明書は命令の定義から作る）。調べる命令（`inventory`・`nearbyBlocks`など）はすぐ答えを返し、体の命令にしない。動く命令は体の命令1件になり、`action_id`を返す。

- 動く操作の途中で次の動く操作を送ると、原則として前の操作を`replaced`で止めて置き換える。
- `/join` の応答で継続可能な操作名を任意の配列 `reusable_actions` で知らせる。再判断のある自由遊びで実行中と同じ操作を選び直したときだけ、判断ループが `/act` に `reuse_action_id` を添える。博士の依頼、技の内部、未対応の世界には付けない。
- Minecraftの `collectBlocks` は採集中に継続できる。同じセッションで対象IDの直接操作が実行中であり、解析した対象と個数が一致し、停止・置換・技の実行中でなければ、直ちに202と元の `action_id`、`status: "running"`、`reused: true` を返す。開始通知や採集の計測を重ねず、次の判断までの時間は今回の選択に従う。採集が推論中に完了していれば通常どおり新規に開始する。
- `craftRecipe` と `smeltItem` は自由遊びで直前と同じ実行IDと命令文を指定した場合、実行中は継続する。判断中に正常終了した場合は元のIDと結果を `status: "done"`、`reused: true` で返し、判断ループは元の完了通知を受け取る。停止・別の操作・技の開始後には使わない。通知を受け取った後の新しい判断では同じ品を再び作れる。
- 世界APIの `smeltItem` は手持ちのかまどを新設する前に、投入物とMindcraftが選ぶ燃料の量を確認する。不足時はかまどを持ったまま理由を返す。半径16に既設のかまどがある場合や、手持ちにかまどがなく拠点を探す場合は、設備内の燃料も使えるため通常の精錬処理に任せる。複数種類の燃料の合算や自動補給は行わない。
- 引数は数・真偽・二重引用符を含まない文字だけ。名前・引数の数・範囲・ブロックや持ち物の名前は、体へ渡す前にMindcraftの解析で確かめる。
- 出さない命令：会話の制御（`newAction`・`stop`・`stfu`・`restart`・`clearChat`・`goal`・`endGoal`・`startConversation`・`endConversation`・`help`）と、作業場と重なる場所の記憶（`rememberHere`・`goToRememberedPlace`・`savedPlaces`）、`/stop`と重なる終わりのない待機（`stay`。止まった体はその場で待つ）、体で止めてある命令（`CIEL_MINDCRAFT_BLOCKED_ACTIONS`と既定の止める命令）。体のLLMにコードを書かせる`newAction`は動かさない（コードは下の技のスクリプトとしてだけ動く）。

## 出来事

`action_accepted`・`action_started`・`action_done`（`ok`・`reason`・`output`。技の中の操作は`in_skill`付き）・`action_error`、`skill_started`・`skill_done`（`ok`・`result`・`error`・`line`・`logs`・`acts`・`seconds`・止めたときは`cancelled`）と、今の体の出来事（`hurt`・`died`・`owner_died`・`chat`・`night`・`day`・`weather`・`player_joined`・`player_left`・`base_set`・`built`・`spawned`・`disconnected`）、`body_message`。

### Minecraftの採集報告

`placeBlockAt` と `placeHere` では設置処理の開始時に対象を特定し、命令終了時に同じマスを観測する。足元は開始時の位置を各軸とも切り下げる。action_done と待ち合わせた結果、技の act の戻り値・trail に `placement`（item、target の [x,y,z]、before・after のブロック名、status）を添える。ok は命令の終了を示す。

- 前後とも観測でき、指定名に変われば placed、元から指定名のままなら already_present。別名のまま変化がなければ not_placed。対象と一致する支え不足の報告は reason に no_support を付ける。観測欠落や別名への変化は unknown とする。
- 観測はボットが読み取った時点のブロック名に限る。向きや状態、操作と変化の因果関係は判定しない。設置処理に入らない中断などでは placement がない場合がある。元の出力は output に残す。最終的な建築の合否はサーバー側で確認する。

Minecraft の技内の実動作は、前の技内動作の発行から50ミリ秒を目安に間隔を空ける。設置済みなどの即時終了が連続しても、Mindcraft の高速ループ検知を維持する。待機中に停止・接続変更があれば発行しない。照会には適用せず、技・課題の期限は延長しない。

技の終了時は、最後の12操作の trail とは別に、その実行中に受け取った全設置報告を `skill_done.placement_review` にまとめる。attempts は設置報告数。同じ品名と座標の直近の報告で未設置（missing）・未確認（unknown）を区別し、後から placed・already_present を確認できた回数を resolved とする。座標不明の試行は個別に数える。pending は未解消の先頭6件。設置報告がなければこの集計は付かない。

未解消の報告があれば世界側が `observation_note` を付ける。シエルは直後の判断と同じ版の実行例で、技自身の戻り値や例外より先にこの観測を読む。以前の試行位置が現在の目的に必要か、設置後に壊されたか、建築全体が完成したかは判定しない。ok や復元条件は変えない。

`collectBlocks` が通常終了した場合、`action_done` と待ち合わせた `/act` の result に次の情報を添える。`ok` は従来通り命令の終了を示す。拒否・中断・置換を採集数0と数えない。

- `collection` は対象 block、要求数 requested、Mindcraftが報告したブロック数 reported。status は報告数が要求通りなら complete、一部なら partial、0なら none。報告数を読めない場合は reported を null にし、道具不足や対象枯渇が明示されていれば blocked、それ以外は unknown。固定版の出力行に対応し、認識できた reason と必要な tool も添える。
- `changed` は命令実行直前と直後の持ち物の個数差。空の辞書は変化なし、null は未確認。鉱石と原石など名前が異なる場合も変換せず、全品目の純増減を返す。同時に拾った物や消費も含み、遅れて拾った物は含まない。所持目標の達成には `/check` で対象の現在数を確認する。
- 判断ループはゲーム側の `summary` で採集報告と持ち物の差、元の出力を同時に読む。技の `act` と履歴 trail にも collection を添える。技の changed は従来の観測差を予備に使う。

`POST /join` で `craft_items: true` を指定し同じ値が返ったセッションでは、直接の製作操作だけを `craftItems(item, quantity)` に切り替える。quantity は追加で欲しい正の整数個。実行開始時にMindcraftと同じ順で利用できるレシピを調べ、1回分の産出数で割って切り上げた回数を `craftRecipe` に渡す。手持ち分は引かず、採集や中間品製作は行わない。完成数は changed で確認する。材料不足で利用可能なレシピがない場合は先頭例の産出数で見積もる。レシピ自体がない場合は per_run を null とし、1回の試行で理由を返す。craft の quantity は依頼個数、per_run は換算時の産出数、requested・reported は従来通り製作回数。再送は元の個数指定と操作IDで照合。技の内部では個数指定と既存の回数指定の両方を受け付ける。製作自体を除外した場合はどちらも使えない。直接のレシピ照会例はセッションの単位に合わせる。既定は回数指定。

`getCraftingPlan(item, quantity)` は追加で欲しい個数を指定する読み取り専用の照会。手持ちの材料と所持中または16ブロック以内の作業台を使う例を、Mindcraftのレシピから最大3段・候補128件で探す。直接必要な材料を先に取り分け、余りを次の計算に回す。見つかった例は製作回数、材料総数、産出総数と1回分の産出数を返す。材料の混在、作業台までの経路、実行時のレシピ選択によっては例通りに作れる保証はない。見つからない場合はMindcraftの標準見積もりに戻す。対象が既にある場合も追加個数を使う。材料を消費するのは別に発行する製作操作。

`craftRecipe` の正常終了時は `action_done`、待ち合わせた結果、技の act の戻り値に `craft` と `changed` を添える。craft の item は対象、requested と reported は依頼回数とMindcraftが報告した製作回数。status は complete・partial・blocked・unknown。材料不足（missing_materials）、作業台不足（missing_table）、レシピなし（no_recipe）は reason に入る。判別不能・報告の重複は unknown で reported は null。changed は持ち物の増減で、1回で複数個できる場合もある。操作の終了を示す ok と分け、シエルには summary を通して回数・理由・増減と元の出力を渡す。

材料不足で製作が0回だった場合、先頭レシピと産出数が同じ候補から直接材料の不足個数の合計が最小の例を選ぶ。`craft.materials` は依頼回数分の材料ごとの品名 item・必要数 required・操作開始時の所持数 held・不足数 missing。材料例があるときは summary と技の履歴 trail にこの数量を表示し、先頭レシピの出力は操作結果の output に保持する。選んだ例の材料のうち、依頼回数に足りず、操作開始時の持ち物で1回分の材料が揃い、1回で複数個できるものは `craft.batches` に品名 item・材料 inputs・産出数 output を添える。ゲームのレシピに基づく1回分の例で、作業台への到達や複数レシピの同時実行は保証しない。操作の引数や製作回数は変更しない。

世界APIの `craftRecipe` の移動時、作れる先頭レシピの材料が足場候補と重なる場合は、指定した製作回数に必要な分を残し、余った分だけ足場に使える経路を最大150ミリ秒探索する。既存の制限に加え掘削対象を石・土・草ブロックに絞る。経路を確定できない場合は退路を優先して通常の移動を使う。製作成功は所持品で確認する。

世界APIの `collectBlocks` で、手の届く対象を直接掘る場合は、掘削完了から最大350ミリ秒、対象ブロック中心の半径1以内で対応する品の落下通知を待ってから既存の拾得処理へ戻す。落下候補が1種類で命令の対象がブロック名または品名のときに限る。採集プラグインに目標があり独自に待つ経路は除く。停止・切断で待機を解除する。`collection.drop_sync` は出現・時間切れ・中止の回数と待機合計ミリ秒。出現は取得を意味しない。直掘りで確認した同じ落下物を追うとき、足元と同じ高さで、下に足場があり足元と頭上が空気のマスに限り、最初の追跡の到着範囲を隣接マスから同じマスに絞る。適用回数を drop_sync.closer に残す。

Minecraftの世界APIでは、採集報告が正の数で、ブロックのドロップ候補が1種類かつその品の純増数が報告より1個少ないとき、最後の所持品更新を最大700ミリ秒待つ。目標数への更新、停止、切断で待ちを終える。移動・再採集は行わない。待った場合だけ `collection.pickup` に品名、待機開始時の所持数、目安の個数、終了理由、経過ミリ秒を残す。ドロップ数は常に1対1とは限らないため、タイムアウトでも報告数を所持数に読み替えない。

Minecraftの `GET /observe` には、半径8ブロック内で品名と個数が分かる落下物があれば、任意の文字列 `surroundings` を付ける。近い順に最大6組の品名、個数、体からの座標差（x, y, z）、移動先に使える絶対座標を示す。持ち物と地形ブロックから分け、到達可能性や視線の通りは判定しない。空間観測の文章にそのまま加え、移動や再推論は起動しない。`summary` がある世界では引き続きそちらを優先する。

専用試験で `/join` に `diagnostics: "materials"` を指定し、応答で同じ値を確認できた受け持ちだけ、`/observe` の surroundings に見える建材の種類と座標を加える。足元の整数座標から半径6の球内を区画境界に関係なく近い順に調べ、板材・レンガ・階段などの候補48個までを既存の視線判定に通し、最大16個を返す。周囲にある全ブロックの一覧ではなく、記載がない場所の空気や通行可否は保証しない。探索用の記憶には追加しない。

`diagnostics: "materials-recent"` では、同じ受け持ちで最後に受け付けた動作に設置結果があり、対象が今も上記の候補内で見える場合、16件から漏れた対象と末尾の1件を入れ替える。現在の種類と座標だけを載せる。過去の記録を使って見えないマスを補わない。

専用試験の `/join` で `diagnostics: "pickup"` を指定したときだけ、待機時の自動回収設定を `idle_pickup` で返し、落下物の観測文があるときは提示条件で絞る前の文を `pickup_view` に残す。`playerCollect` 通知を `pickup_notice` として記録する。採集の追跡外では `action_id` は null。`pickup_dig` はクライアントの掘削完了通知、手持ち品、採集プラグインに目標があるか（`plugin`、不明なら null）、`pickup_gone` は追跡中の落下物がクライアントの一覧から外れた位置を記録する。サーバー側の破壊や拾得を保証しない。自分が拾ったエンティティのIDを残し、通知数を取得数とは見なさない。`pickup_sample` は同じ action_id で開始時 start、終了時 finish、正常終了後の初回観測 observe、次の動作の受付直前 before_action に所持品と8ブロック以内に見える落下アイテムを記録する。照会は動作に含めない。観測や次の動作がなければ該当時点の記録はない。追加の待ちや推論は行わない。次の動作が採集以外なら終了時の after_action まで追跡し、位置と次の操作IDも残す。採集中から次の操作まで、半径6以内で空気または洞窟の空気が土・丸石に変わったとき（pickup_place）はブロック名・位置、通知時に経路探索が設置中か（building）、次の操作中ならそのID（during）を残す。他者による設置も含み得るため、所持数の純増と途中の使用を区別する手掛かりに使う。アイテムを追う目標の設定時（pickup_approach）と経路探索上の到着時（pickup_arrive）には品物と体の座標を残す。到着時点での取得は保証されない。落下アイテムの通知 pickup_drop と拾得通知 pickup_notice をエンティティIDで照合する。落下通知は同一IDの更新も含むため単純に合計しない。再採集時は前の追跡を打ち切る。

## 確かめ

`inventory_at_least`・`near_position`・`near_player`（省くと持ち主）・`block_at`・`height_at_least`・`health_at_least`。見えない・読み込まれていない物は`unknown`で、成功にも失敗にも読み替えない。作業場に`verified`と書くときは`check_id`を添える（書き手の決まり。作業場は中身を検査しない）。

## 技のスクリプト

技は作業場の`game/skills/<名前>.js`。1行目`// when: 使う場面`、2行目`// args: 引数の名前, …`、本体に`async function main(args)`を持ち、戻り値が結果になる。全文保存時は `write_skill.args` の名前を優先する。空のときはコード冒頭の `// args:`（任意の `// when:` の直後も可）に識別子がカンマ区切りで並んでいれば採用する。宣言を消すときは両方を空にする。本文中のコメントは引数欄として扱わない。書き方の説明は`/docs`の「技のスクリプト」にあり、シエルはそれを読んで書く。

- **動かす所。** 体のプロセスの中の使い捨てのワーカースレッドで、SESの`Compartment`の中で動かす。使えるのは`act(名前, ...引数)`・`observe()`・`check(述語, 引数)`・`place(名前)`・`sleep(ミリ秒)`・`log(...)`だけで、ファイル・ネットワーク・プロセス・`import`は無い。ワーカーは環境変数を受け取らず、メモリーは64MBまで。
- **操作は同じ検査を通る。** `act`は親のスレッドへの頼みになり、`/act`と同じ解析・外した操作の確かめを通って体の命令1件として走り、終わるまで待つ。
- **上限。** 1回180秒・操作200回・ログ40行。超えたら、または`/stop`・次の操作・次の技・受け持ちの終わりで、ワーカーごと捨てる（止まらない繰り返しも止まる）。
- **書くときの検査。** `PUT`で`.js`は`game/skills/`の下だけ。動かさずに文法を確かめ（`node:vm`の解析だけ）、`main`が無い・`import`/`require`がある・16KBを超えると`400 bad_skill_code`。
- 単体：`server/minecraft/test/world-api.test.js`（書くときの検査、場所・確かめ・ログ、誤りの行、止める、外した操作は技からも使えない）。

## 作業場

`CIEL_WORKSPACE_DIR`の下に置く。無ければ`503 workspace_unavailable`。

```
<CIEL_WORKSPACE_DIR>/minecraft/          game/... （どのワールドでも使う技・事実）
<CIEL_WORKSPACE_DIR>/minecraft/worlds/<world-id>/   world/... （このワールドの場所・出来事）
```

- ワールドIDは今の体の`world-id.js`の値。
- 拡張子は`.md`・`.jsonl`・`.json`と技の`.js`、深さ3段まで、1ファイル256KBまで。`.json`は読める形でなければ断る。
- 技の書き換え前に、旧本文をゲーム別の `.skill-history/<名前>.js/<版>` に保管する。通常の作業場一覧と実行候補には出さない。保管に失敗すれば現行版は置き換えない。同一内容は同じ版を使い、履歴を自動削除しない。書き込みは一つの Workspace 内で直列化する。複数プロセスによる同時更新は対象外。
- `GET /workspace/game/skills/<名前>.js?history=1` は現行の version と旧版の archived を返す。並びはハッシュ順。`?version=<版>` は指定版の内容を照合して返す。未登録は404。復元する場合はその本文と、変更したい現行版の base_version を通常の PUT に渡す。通常の文法検査と競合検査を通り、置き換え前の版も残る。
- 技の実行中にスクリプトが例外を投げると、Minecraft は skill_done に `ok=false` と `error_kind=exception` を返す。判断ループは自分が書き換えた既存の技について、実行ID・技名・版が一致する例外だけを復元対象にする。材料不足などの通常の戻り値、停止、実行制限、種別のない失敗は対象外。
- 同じ区切りの中では失敗した本文を再読して修正できる。連続した修正の前の本文を保持し、正常終了した時点でその版を次の基準にする。例外のまま区切り（reflect）か退出を迎えたら、失敗版を base_version として元の本文を保存し、成否を skill_restored に記録する。競合時は上書きしない。失敗版は履歴に残る。復元対象は技の本文だけで、ゲーム内の操作は取り消さない。未実行の変更、元のない新規作成、接続断やプロセス停止時の復元は保証しない。
- `/run` の受付と skill_started・skill_done は実際に読んだ本文の version を返す。実行中に技を書き換えても同じ版を指す。シエルの書き込みは作業場の読み込み・明示的な再読・前回の書き込み成功で取得した版を使う。
- 版は中身のSHA-256。`PUT`は読んだ版を`base_version`に添え（新しく作るときは`null`）、違えば`409 conflict`。追記（`POST`、100件まで）は版を見ない。

## 確認

- 段4：`server/agent/tests/test_world_workspace.py`（`verified`の確かめ、技を書く・動かす・読んで直す・同じ技の繰り返し、振り返りと始め直し、読むだけの作業場、遊びと博士の割り込み）、`test_world_voice.py`（静かな間の遊びと1日の上限）、`server/benchmark/tests/test_play.py`（作業場の写し、技の数え方）。
- 単体：`server/minecraft/test/world-api.test.js`（受け持ち・認証・操作と出来事・置換と停止・操作の検査・出来事の列・確かめ・作業場）。
- 判断ループ：`server/agent/tests/test_world_loop.py`（操作の待ち・博士の割り込み・停止後の待ち・先に動く決定・決定の形）、`server/benchmark/tests/test_loop_driver.py`。
- 専用環境：採点器の`--mode world`（`scripts/server/benchmark-home.py world`）と`--mode loop`（`loop`）。LLMを使わず、課題ごとに決めた操作だけを世界APIへ送り、今の採点器で測る。操作が足りるかを見る試験で、判断の良さは測らない。結果は[Minecraftの実測](../testing/minecraft-results-ja.md#世界apiだけでの実行段1)と[判断ループ](../testing/minecraft-results-ja.md#新しい判断ループ段2)。
