# 作業・会話の表示契約

> 責務：goal.state/control v2、鮮度、表示対象を固定した操作と共通表示。

更新：2026-11-10。送信元、Unityの操作画面・配信映像・独立状態カード、ベンチマークを同じ契約へ移行済み。旧段一覧、pausedへの状態集約、作業を指定しない停止・再開は撤去した。ソースとオフライン検証の記録であり、本番配布の記録ではない。

## 表示する事実

継続中は発話だけでなく無言の判断も含むため、会話グラフと配信カードは「続きの判断中」と表示する。活動通知はactivity.state v3のままで、思考内容やmemoは表示しない。心が考えた話したいことだけは、別の通知[mind.ideas v1](#心の考えmindideas-v1)で会話グラフの窓の下の欄に表示する。確認範囲と配布済み版は[確認状況](../testing/verification-status-ja.md)で区別する。

Mindcraftの自然文依頼でもgoal.state/control v2を維持する。workのmessageに判断中・実行中を反映する。上流Agentの応答終了は目的達成を保証しないため、succeededの見出しは「処理終了」とし、本文へ「成果は未検証」とMindcraftの応答を表示する。evidenceのnative_finished=true・objective_verified=falseを、所持数や帰還の検証成功へ読み替えない。Unity側の文言変更も必要であり、旧アプリの「できた！」表示で検証済みと判断しない。

作業の正本はサービスのwork 1。シエルは計画・レシピ・修復手順を複製せず、依頼名、状態、サービスの説明、判断待ちの内容、残り実行予算を表示する。空の段一覧から0/0や進捗率を作らない。予算は完了予測ではない。サービスの状態を確認できない間は予算を表示しない。

| work.state | 表示 | 操作 |
|---|---|---|
| accepted | 受付済み・開始待ち | 止める |
| running | 実行中 | 止める |
| needs_decision | 判断待ち。サービスからの説明。体がオーナーに尋ねているとき（reason=owner_question）は、`decision_message`がその質問 | 止める／確認済みの判断に再試行する。質問への答えは会話で伝え、再試行は表示しない（`can_retry=false`） |
| cancelling | 停止確認中 | 再開・再試行を表示しない |
| succeeded | 処理終了。目的達成の確認範囲はサービスの説明に従う | なし |
| failed | 完了できませんでした | なし |
| cancelled | 停止を確認しました | なし |

終端は8秒間表示する。新しい作業を受け付けたら新しい作業を表示する。最後に確認した終端の事実は通信の鮮度が落ちても実行中へ戻さない。表示の形式不一致は終端の成功表示にも優先して状態不明にする。

作業と会話・リアクションは並行して示す。例：「石のツルハシ／実行中」と「会話：コメントへの返事を考えています」。発話中だから作業完了とは判断しない。独立配信カードには会話専用行を設け、依頼者の個人名・記憶内容・内部ログを載せない。長時間作業を伴わない機能選択・応答待ちも別に示す。`load_capabilities`等は利用者向けの機能名で表示する。直接の追従など、work以外の体の作業も会話とは別に表示する。

## 会話・継続の観測（activity.state v3）

通常会話が待機へ移った後の発声では、終了済みの判断を中断表示へ変更しない。ゲーム専用の判断経路へ新しい入力を渡す際は、通常会話の古い生成を失効させ、decision=idle・continuation=waitingへ戻す。ゲーム側の実行・成功はbody/workで表示し、通常会話の節として代用しない。

通常会話の単一say/actループを、生成・道具・音声の実状態から表示する。旧initiativeコントローラーとactivity.state v2の受信は撤去し、送信・受信・操作画面・配信カード・会話グラフをv3へ統一する。activity.stateには内面の文章や記憶を載せない。心の考えはmind.ideasに分ける。

| 行 | 表示する事実 |
|---|---|
| 会話の進行 | 初回応答、続きの判断、道具の結果から再判断、外部入力待ち、中断、エラー |
| 判断と実行 | 判断、機能ロード、操作・結果待ち、結果確認、出力確定と判断回数 |
| 会話の継続 | 有効・無効。開始前と会話モード変更時も更新する |
| 音声 | SDKから届いた発話・入力受付状態。生成の待機とは別に表示する |
| 体・作業 | body / goal.stateの確認済み状態。会話の終了を作業成功へ読み替えない |

グラフは「待機→判断→出力を確定」から待機と継続へ分岐する。出力には無言を含み、発話を必須の段として描かない。機能ロード・操作は結果確認を経て判断へ戻る。中断・エラーは通常の終了と分け、継続の停止通知は古い判断中表示に優先する。発話または無言の判断の継続中は続きの判断を強調し、生成を止めて音声だけ再生中なら待機と「話しています」を併記する。現在位置の投影であり、進捗率や通過履歴ではない。短時間の遷移は通知の集約により省略される。ゲーム専用の判断経路を通常ループの節へ推測で重ねない。

配信カードは音声側が入力受付中でも、continuationから無言の継続判断を表示する。発話と判断が同時なら会話行へ両方を示し、無言判断に音声状態の経過秒を流用しない。待機は確認済みのdecision.outcomeから質問への返答待ち・受付済み依頼の結果待ち・実行条件の確認待ちを区別し、それ以外は次の発言・出来事待ちとする。目的名は確認済みの新しいworkを受けた時点で更新し、切り替え前に新目的の実行を推測で表示しない。

`ciel.event`の`activity.state`は`v=3`、`stream_id`、送信ごとの`revision`、`valid_for_s=6`を持つ。変更は250msでまとめ、2秒ごとにハートビートする。既存のmind・thinking_origin・calls・body・logと次の構造を送る。

```json
{
  "continuation": {"enabled": true, "phase": "waiting"},
  "decision": {"phase": "finished", "step": 2, "outcome": "none"}
}
```

continuation.phaseはwaiting / responding / continuing / tool_result / cancelled / failed。enabledは追加の発話継続の有効性であり、無効でも初回応答と道具結果の確認は動く。ひかえめ等への設定変更で有効性が変わった場合は、進行中の継続を取り消して設定を更新する。decision.phaseはidle / deciding / loading / calling / reviewing / finished / cancelled / failed。finishedは判断結果の提出であり、音声再生完了ではない。outcomeのacceptedは受付であり成功ではない。

未対応版・必須コントローラー欠落・不正なphaseは未確認にし、旧形式へフォールバックしない。古いrevisionと退役streamは無視する。通知停止から6秒を超えたら現在位置・体の現在状態・経過秒数の強調を解除する。goal.stateの鮮度と終端保持は独立して扱う。

配信版Windowsの「設定 → 配信 → シエルの会話グラフを開く」で独立出力 `CIEL Broadcast 会話グラフ` を開く。モデル・接続・音声を追加起動しない。右側のシエルとゲーム小窓の領域は維持する。[配信画面の配置](../../../ciel-crafters-live/docs/streams/minecraft/shared/layout-ja.md#状態と計画の表示を再設計する)は別の正本。通知の版変更は会話サーバーとUnityを一組で配布し、起動済みアプリは再起動・再接続する。反映範囲は[確認状況](../testing/verification-status-ja.md)を参照する。

## 心の考え（mind.ideas v1）

シエルの心（システム2、`recall.MindRecall`）が相手の発言ごとに考えた話したいこと、その点と理由、自分から話したか落としたかを表示する。[話し出す動機](../conversation/speaking-motivation-ja.md)の段階1以降（`CIEL_MIND_IDEAS`が1〜3）で送る。送信は`server/agent/mind_view.py`、受信は`CielConversation.Mind.cs`、表示は会話グラフの窓（`CielProcessWindow.cs`）の下の帯。中身は会話ログの`mind_ideas`・`speak_up`と同じにし、ログと画面を食い違わせない。

`ciel.event`の`mind.ideas`は`v=1`、`stream_id`、送信ごとの`revision`、`presence`、`speak`（自分から話すのが動いているか）、`threshold`（自分から話す基準。無ければ-1）、`cards`を持つ。cardsは相手の発言ごとに1枚、新しい順に3枚まで。記録なので鮮度は数えず、変わったときだけ送る。

```json
{"v": 1, "type": "mind.ideas", "presence": "solo", "speak": true, "threshold": 3.5,
 "cards": [{"id": 3, "turn": 9, "heard": "夜になる前に何を準備したらいい？", "phase": "spoken", "reason": "",
            "ms": 6200.0, "chosen": 0, "ago": 4.2,
            "ideas": [{"kind": "suggest", "text": "丸石で小さな家を作ろう", "pro": "役に立つ", "con": "話がそれる",
                       "score": 4, "weighted": 4.12, "level": 4.12}]}]}
```

phaseはwaiting_reply（シエルの返事を読むのを待つ）/ thinking / thought / none（話したいことなし）/ scheduled（話す言葉を作っている）/ spoken / dropped / aborted（相手が話し始めた）。droppedのreasonはlow / mode（おしゃべり度がひかえめ）/ no_reply / user_speaking / repeat。weightedは1〜5の書き出し確率で重みを付けた点で、取れないときは-1。levelは比べるのに使う点（weightedがあればweighted）。chosenは最も高い考えの位置。

- 送るのは考えだけ。記憶の候補・選んだ記憶・思ったこと（thought）は送らない。heardは相手の発言の先頭40字。
- presenceがsolo以外のときは、アプリが相手の発言・考えの文・理由を隠して、種類と点だけを表示する。考えに記憶から誰かの話が入ることがあるため。配信者は設定の「心の考えの文を隠す」で、ひとりのときも文を隠せる。
- 考えの文は、シエルがそれを話す数秒前に表示される。
- 窓は1552×1293。上の1552×873は今までの会話グラフで、下の420が心の欄。OBSでは同じウィンドウキャプチャを複製し、切り抜きでグラフ（下を420切る）と心の欄（上を873切る）を別々に置く。前の大きさ（1552×873）を覚えていた窓は、新しい大きさで開き直す。

## 判断ループの様子（world.state v1）

世界API（`CIEL_WORLD_URL`）で遊ぶ経路では、ゲームの作業は[判断ループ](../games/world-api-ja.md)が1回ずつ決めて動かすので、goal.stateもactivity.stateの体も届かない。代わりに会話サーバーの`server/agent/world_view.py`が、判断ループの記録から今の段をまとめて`ciel.event`の`world.state`で送る。受信は`CielConversation.World.cs`、文言は同じファイルの`CielWorldPresentation`で、操作画面の「ゲーム」の札・いまのシエルのパネルの体の欄・配信カードが使う。

```json
{"v": 1, "type": "world.state", "stream_id": "会話ごとのUUID", "revision": 7, "valid_for_s": 6,
 "world": "hakase-world", "phase": "acting", "purpose": "owner", "kind": "skill", "action": "gather_wood",
 "step": 2, "phase_ms": 3400}
```

| phase | 表示 |
|---|---|
| joining | 入っています |
| idle | 待っています（博士の言葉を待つ。遊びの途中なら次の遊びを選んでいる） |
| deciding | 考えています |
| acting | 動いています・技を使っています。操作か技の名前と経過秒数 |
| checking / waiting / writing | 確かめています／様子を見ています／技を書いています |
| reflecting | 振り返っています（作業場を書く） |
| stopped | 止まりました |
| error | 止まっています（判断ループが止まった。会話は続く） |
| left | 札を出さない |

- purposeはowner（博士の言葉から）・play（自分から遊ぶ）・空。札とカードの見出しは「博士の頼み」「自分で遊んでいます」「ゲーム」。
- 送るのは段・操作や技の名前・決定の数・その段の経過だけ。操作の引数（座標など）・話す言葉・推論の中身は送らない。
- 変わったときと、動いている間2秒ごとに送る。`valid_for_s`を過ぎても届かなければ状態不明にする。古いrevisionと退役したstreamは捨てる。未対応の版・知らないphaseは捨てる。
- 進捗率・完了予測は作らない。止める操作はアプリから送らない（声の「止まって」で止まる）。
- 配信カードは、会話が待機・考え中・発話中のときだけ判断ループの段で上書きする。goal.stateが動いていればgoal.stateを優先する。

## ciel.goalの状態通知

名前・topicは維持し、形式を **goal.state v2** に統一する。v1の変換・別名・二重送信は行わない。

```json
{
  "v": 2, "type": "goal.state", "stream_id": "会話内の送信元UUID", "revision": 12,
  "confirmed": true, "confirmed_ago_ms": 0, "valid_for_ms": 10000,
  "has_task": true,
  "task": {
    "session": "サービスのセッション", "task_id": "作業ID", "revision": 3,
    "service": "minecraft", "service_label": "Minecraft", "title": "石のツルハシを用意する",
    "state": "needs_decision", "message": "材料が見つかりません", "reason": "not_found",
    "remaining_known": true, "remaining_ms": 42000,
    "decision_id": "判断ID", "decision_message": "",
    "can_stop": true, "can_retry": true
  }
}
```

作業なしは `has_task=false, task=null`。UnityのJsonUtilityがnullを空オブジェクトとして復元する場合にも、has_taskから区別する。外側revisionは送信ごとの連番、task.revisionはサービスの状態版であり別物。同じ作業版の正常な状態取得も確認時刻を更新して通知し、完了・判断待ちの発話は重複させない。remaining_msだけは同じ作業版でも減る。体の計画が所要時間を示したときは、新しい作業版で増えることがある（作業契約の期限の延長）。

サービスの確認間隔は2秒、RPC期限は6秒、表示の確認有効期間は10秒。通信失敗は即座にconfirmed=falseとし、アプリだけ通信が途絶えた場合も受信時刻とconfirmed_ago_msから有効期間を判定する。状態変更時刻を接続確認の代用にしない。実行予算はサービスの残りとホストの固定期限の小さい方に制限する。判断・再送・復旧で期限を延ばさない。ホストの固定期限は、サービスが計画の見積もりで延ばした残りに合わせて延ばす（30分まで）。

実行中に確認が失効したら「状態不明・停止未確認」を表示し、最後の作業IDは保持する。同じ版の正常応答でも確認を復旧できる。古い外側revision、退役したstreamの通知は適用しない。不正な通知・未対応の版は状態不明にし、待機・成功・停止に置換しない。

### 計画グラフ

ゲームが計画を報告している作業では、`task.plan`に計画グラフ（[plan v1](../games/game-work-contract-ja.md#計画グラフplan-v1)）が付く。`goal.state v2`の任意の項目で、無いアプリは無視する。

- **計画グラフのウィンドウ：** 別ウィンドウ「CIEL Broadcast 計画グラフ」（配信版のWindowsだけ、OBSのウィンドウキャプチャ用）に出す。「計画を現在の作業周辺に絞る」は既定で有効。現在・実行中・選択待ちの節と直接の前提・後続を残し、表示件数を示す。無効にすると全体表示へ戻る。受信した計画自体は変更しない。
  - 列は依存の深さ、行は同じ深さの節。前提から線を引く。
  - 節の下に、その節で進めている段と選択（候補・選ばれた方法）を並べる。
  - 状態は色で区別する：実行中は青、選択待ちは橙、完了は緑、できなかったは赤。
  - 終わった子の段は、多いときは件数に畳む。
- **状態カード：** 計画の「いまの段」（選択待ちならその選択と候補）と、終わった最上位の節の数を、実行中の行として出す。
- **してはいけないこと：** 進捗率を作らない。見積もりは完了予測ではないと書き添える。
- **状態不明のとき：** 状態確認が切れた間は「最新の状態を確認できていません」とし、いまの段として見せない。
- **操作：** 送らない。計画の変更は言葉で頼む。

## 対象を固定した操作

```json
{
  "v": 2, "type": "goal.control", "action": "retry",
  "stream_id": "会話内の送信元UUID", "session": "サービスのセッション",
  "task_id": "作業ID", "revision": 3, "decision_id": "判断ID"
}
```

操作はstopまたはretry。Unityは表示中のスナップショットと最新状態のID・版・判断IDを照合する。ホストもロック取得後に再検証する。古い画面の操作を新しい作業に付け替えない。retryは確認が新鮮なneeds_decisionだけ。状態不明でも最後の作業を指定したstopは可能だが、送信しただけで停止済みと表示しない。cancellingからの再試行や終端への操作は表示しない。

## 実装と検証

判断ループの様子の送信は`server/agent/world_view.py`（テストは`tests/test_world_view.py`）。受信と文言はUnityの`CielConversation.World.cs`、ライセンス不要の確認は`scripts/unity/work-display-check`（受信・古い版・知らない段・鮮度切れ・配信カード）。

心の考えの送信は`server/agent/mind_view.py`（テストは`tests/test_mind_view.py`）、描画の確認はEditorの`CielProcessWindowCheck.Run`（`.local/app-refactor/process-mind.png`と、文を隠した`process-mind-hidden.png`）。

送信と操作検証は`server/agent/goals.py`。Unityの受信と共通表示モデルは`CielConversation.Goal.cs`の`CielWorkPresentation`で、操作パネル・配信映像・独立カードが使用する。ベンチマークもtask.stateを参照し、RCONの実物による採点を維持する。

確認方法は[回帰テスト](../testing/regression-tests-ja.md)、実行済みの件数・描画・未確認範囲は[確認状況](../testing/verification-status-ja.md)に集約する。

## 反映時の単位

会話サーバーとUnityアプリを同じv2対応版として再ビルド・配布する。起動済みアプリも再起動し、会話を再接続する。旧アプリと新サーバーの混在を互換処理で隠さない。ゲーム側のwork 1は変更していないため、この表示変更だけでMinecraft本体・ワールドを再起動する必要はない。本番反映は確認済みGitコミット単位という運用を維持する。
