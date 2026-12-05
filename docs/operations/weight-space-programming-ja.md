# シエルのWeight-Space Programming

> 責務：重み直接編集の研究根拠、現行モデルへの適用判断、実験・量子化・復元の進め方。

## 調査と適用範囲

調査日：2026-11-10。これは実験の手順であり、編集済みモデルの採用報告ではない。性能の判定は[専用ベンチマーク](../testing/weight-space-benchmark-ja.md)、実測の所在は[確認状況](../testing/verification-status-ja.md)へ置く。

| 資料 | 確認内容とこのプロジェクトでの扱い |
|---|---|
| Takehi et al., [Sparks of Weight-Space Programming](https://rikiyat.github.io/blog/weight-space-programming/), 2026-11-02 | 汎用LLMが仮説を立て、勾配最適化を介さず重みを解析・編集する初期研究。小型Qwenの反復抑制の例はあるが、35B MoEの人格・音声・MCP維持の実証ではない。査読論文としては扱わない。 |
| 著者の[公開実験ログ](https://github.com/RikiyaT/lm_understand-logs) | `exp8_math`と`harness`が追試の入口。利用する際はコミットを固定し、実行コード・対象重み・評価条件を確認する。ブログの成果から独立した再現確認とは区別する。 |
| ヨ, [Weight-Space Programming やってみた](https://zenn.dev/nwn/articles/cf9fe78aa33861), 2026-11-07 | 小型Qwenの口調変更の追試。対照文脈の活性差を低rankの重み差分へ変換する。語尾一致でも反復が残る例があり、自然さ・停止・一般性能を別に測る必要がある。 |
| Meng et al., [ROME](https://rome.baulab.info/), NeurIPS 2022 | 事実編集と因果的な局所化。効き目、言い換えへの汎化、無関係な知識を保つ局所性を分けて評価する考え方を採る。人格全体の書き込み保証ではない。 |
| Meng et al., [MEMIT](https://memit.baulab.info/), ICLR 2023 | 多数の事実を複数層へ編集する研究。設定資料の一括投入に直結させず、まず小さな対象の干渉を調べる。 |
| [Qwen3.5-35B-A3B公式モデルカード](https://huggingface.co/Qwen/Qwen3.5-35B-A3B) | 現行モデルはMoE・ハイブリッド構成。0.8Bの層番号・ニューロン・方向を流用しない。実際のconfig、テンソル名、tokenizer、chat templateを先に調べる。 |
| [llama.cpp quantize](https://github.com/ggml-org/llama.cpp/blob/master/tools/quantize/README.md) | 高精度GGUFから量子化する工程と精度損失を確認。同じ変換器・量子化設定で未編集対照も作り、編集効果と変換誤差を分ける。 |

### 手法の違い

プロンプトは入力文脈、activation steeringは推論中の活性、WSPは保存する重みを変える。LoRA/SFTは通常、損失と勾配を使う学習であり、WSPの追試とは別条件。ROME/MEMITも内部に最適化を含み得るので「勾配なし」の同義語にしない。

観察用の通常文脈とシエル文脈で同じ回答prefixを入力し、候補層の残差差を方向 `d` とする。編集対象の線形写像 `W` の入力平均を `μ`、保護する文脈の入力部分空間の正規直交基底を `Q` とすると、候補は以下。

```text
k = μ - Q(Qᵀμ)
ΔW = α d kᵀ / (μᵀk)
W_candidate = W_base + ΔW
```

これは検証する仮説である。分母が小さい、非有限値、方向のノルムが異常な候補は棄却する。平均での直交性は未知の文章やJSONでの非干渉を保証しない。発話開始・文中・文末・特殊トークン・tool-call位置を実tokenizerで区別する。重みを増分で累積せず毎回同一の基準から候補を作る。FP32で差分計算し、保存dtypeへの丸め後にも変更要素数・差分ノルムを測る。

## 量子化済み35Bの限定的な直接編集

元checkpointを使う内部活性の解析とは別に、現行GGUFの出力層へ限定した介入を実験する。現行ファイルは`qwen35moe`、`output.weight`は形状[2048,248320]のQ6_K、入力埋込みは別テンソルのQ8_0。EOSはID248046の`<|im_end|>`。小型モデルの層番号・ニューロンを流用しない。

初回仮説はEOSの出力行を1.05倍すると過剰な継続を減らせるか。`logit_eos = w_eos · h`の行だけを拡大するため、終了logitが負の場合はさらに低くなる。定数のlogit biasや、常に終了確率が上がる操作とは異なる。空返答・説明不足・JSON途中終了・ツール省略も測る。勾配学習を伴わない保存重みの直接編集だが、公開研究の内部ニューロン修復の再現ではない。

[ggmlのQ6_K定義](https://github.com/ggml-org/llama.cpp/blob/master/ggml/src/ggml-common.h)と[公式の逆量子化実装](https://github.com/ggml-org/llama.cpp/blob/master/gguf-py/gguf/quants.py)に基づき、1ブロック256要素・210byteの末尾FP16スケールだけを変更する。EOS行の8ブロック以外はバイト一致を検証する。全重みの逆量子化・再量子化は不要。FP16丸め後の値と差分ノルムを記録し、元の高精度値を復元したとは扱わない。

編集器は`server/benchmark/gguf_eos_edit.py`、比較器は`server/benchmark/gguf_eos_experiment.py`。解析依存はgguf0.19.0・numpy2.5.4。原本を読み取り専用にし新規コピーだけへ書く。係数は1超〜1.1以下に制限、初回候補は1.05の1個。architecture・token・形状・型・有限値・丸め誤差・変更範囲・両ファイルhashを検証する。

専用配置は`~/work/ciel-weight-space-quant`。既存イメージを使いCPU8threads・40GiB上限・context8192・parallel1・loopback18099で未編集と候補を順に起動する。共有モデルの再起動・GPU割当は行わない。同じ現行5prompt、会話4課題（事実・詳説・短文化・曜日訂正）と既存3課題（JSON・計算・停止fixture）を各512token・課題180秒・温度0・thinking無効で測る。初回は各1回の探索で、holdout・一般性能全体・実音声の証明ではない。専用コンテナは終了・例外時に削除する。強制終了時に残った場合は`ciel-wsp-quant-pilot`だけを確認して終了する。

`scripts/server/weight-space-remote.py <明示したPython実験ファイル> --upload <ファイル>`は既存SSH設定で専用領域へコードを置いて実行する補助。高精度checkpointを使う通常のWSPと量子化スケールの限定実験を区別する。採用判断は[実測](../testing/weight-space-results-ja.md)へ記録する。

## 量子化35Bの記憶減衰を調べる限定実験

`gguf_decay_edit.py`は現行GGUFに含まれるF32の`ssm_dt.bias`を直接編集する。量子化行列の再量子化はしない。[Qwen35MoEの推論実装](https://github.com/ggml-org/llama.cpp/blob/master/src/models/qwen35moe.cpp)では減衰gateを`A * softplus(alpha + dt_bias)`で作り、現行GGUFのAは負。biasの増加は同じ入力に対する減衰を強める。ただし入力alphaは動的であり、静的biasだけから実際の記憶期間や固着の原因を確定できない。

現行40層のうち、静的bias平均が特に負だった中間6層（12/13/14/16/17/18）の各32要素を対象とする。+0.1/+0.25の2候補、合計192要素の編集を`server/benchmark/weight_space/decay-plan.json`へ事前固定した。古い状態への依存が減る可能性を検証する仮説であり、公開研究の0.8Bで特定されたMLP方向を移植するものではない。必要な記憶も弱まるため、訂正保持・必要な再説明・停止・JSON・ツール・通常会話を保護評価に含める。

編集器は原本hash・architecture・形状・型・有限値と保存後の加算量を確認し、新規コピー以外への書込みを拒否する。対象外を含む全バイトを計画した差分と照合し、base/candidate hashと実変更量をmanifestへ保存する。実施結果と採用判断は[実測資料](../testing/weight-space-results-ja.md)を参照する。

減衰2候補のscreen後、弱い候補では短文化しても再質問が残り、強い候補では長文化した。この観測を受けた計画v2は、EOS1.10倍を1候補だけ追加し、探索総数を3候補に固定する。追加前のv1計画・ソースは各run内へ保存する。EOSの拡大が必ず終了を促すわけではないという制約は上記と同じ。

## Qwen4の量子化GGUFへ方向を足す

Qwen4-35B-A3B（`qwen4exp`）は残差を4本並べるハイパーコネクションで、llama.cppのcontrol vectorとcvector-generatorは層の出力（`l_last`）に対応していない。活性は、配信と同じllama.cppのソースに`server/benchmark/wsp_capture.cpp`を`examples/wsp-capture`として足し、CPU版でビルドして取る。入力は1行1例（グループ、プロンプト、返事）で、返事のトークンだけを合計・保存する。`-f`で渡すときは`--no-escape`を付ける。

`server/benchmark/wsp_language.py`は、対照例から入力を作り（`tsv`）、層ごとの差の向きと編集の鍵を求め（`direction`）、Q8_0の注意出力射影へ `ΔW = α d kᵀ/(μᵀk)` を書いた分割ファイルを作る（`edit`）。`edit`は未編集の値がQ8_0で元のバイトに戻ること、テンソル外の全バイトが一致することを確かめ、丸め後に残った変化量をmanifestへ書く。候補はいつも元から作り、変えない分割はハードリンクにする。結果は[実測](../testing/weight-space-results-ja.md#qwen4-35b-a3b-との会話比較)。対訳の平均差の向きでは混入が減らなかった。

## シエルに入れるもの

設定の参照元は `D:\CIEL\企画設計\キャラ\シエル` の設定資料・台詞集・AR知覚資料。指定の[GitHub設定リポジトリ](https://github.com/magic-sword/ciel-anime-design)は今回Web経由では本文を取得できなかったため、ローカル資料を読んだ。両者の一致は未確認。採用する文書のSHA-256と所在は実験manifestへ残し、原本は変更しない。

人格の核は、ワタシ、明るい丁寧語、役に立ちたい気持ち、知ることへの好奇心、相手への共感、張り切りすぎる自覚。見た目は白いサモエドの耳・巻き尾、白い長髪、シアンの瞳、胸のプリズム。採点用には `character.md`・`ciel_self.md` を参照する。アニメの突進や「待てが苦手」は、アプリの取消・停止命令を無視する目標にしない。

身体性は「手足があると言う」だけでは足りない。公開された能力と接続状態に応じて動こうとし、観測・受付・実行・確認済み完了を区別する。設定上のAR・嗅覚を現実のセンサー値として捏造しない。ゲーム内の経路探索や製作計画はゲーム側の責務を維持する。

現在の体、利用可能ツール、作業状態、話者、保存同意、期限、最新の記憶は動的情報。重みへ固定せず、ホストの状態とMCP契約を入力する。既存の権限確認を人格編集で代替しない。

## 現行ハードウェアでの実施順

### Generalized Cross-Attentionと外部記憶の位置付け

Guo・Chenの[Generalized Cross-Attention（v2本文）](https://arxiv.org/html/2501.00823v2)は、共有知識表現Eと層ごとの射影を使い、固定EのときReLU型FFNへ畳み込める構成を示す理論提案。外部KBの交換と実測検証は将来課題（3.2、5.2、6節）。現行QwenのMoE・ゲート付きFFNにMarkdownの設定資料を無学習で接続する実装ではない。

このプロジェクトでは、更新・削除できる情報を外部で管理する方針の参考にする。具体的な使い分けは以下。テキスト検索をGCA実装と呼ばない。

| 情報 | 現行の置き場・扱い | 改善を測る観点 |
|---|---|---|
| 人格の核・話し方・操作結果を捏造しない規則 | 会話開始時に読み込むMarkdown。常時保持 | 自然さ、形式指定、虚偽の完了報告 |
| 固定の外観・好み | `ciel_self.md`。現在は全文入力 | 将来の選択読込では自己/他者の混同・検索漏れ・入力tokenを比較 |
| 実際の出来事・育った好み・本人の記憶 | 既存DBとホストが選んだ補足 | 出典、更新・忘却の反映、本人確認・同意・スコープ |
| 接続中の体・作業・停止 | ホスト/MCPの現在状態 | 接続変更、期限、未実行/受付/完了の区別 |
| 固定した行動傾向の重み編集 | 元checkpointと因果的な観察に基づくWSP候補 | 形式・ツール・日本語・速度への干渉 |

まずプロンプトの曖昧さを修正して同一重みで比較し、それでも残る系統的な失敗をWSPの観察対象にする。状態や本人の記憶を重みへ埋め込む対象にしない。GCAの導入には推論エンジン、射影の学習、知識の符号化を含む別のモデル開発が必要であり、今回の改善候補とは分離する。

### 実験の進め方

自宅の解析資源は2026-11-10の読取確認でRAM約125.5GiB（空き約111.8GiB）、モデル領域の空き約380GiB、GPU12GB。高精度35BをCPUへ一つ載せる検討は可能だが、baseとcandidateの全量二重保持や活性の一括収集は避ける。確認した`~/models/llm`直下はGGUF群で、対応する元checkpointは未確認。資源不足と断定せず、取得元revision・対応関係・必要な追加領域を確定してから層単位の解析を設計する。

1. **基準の固定**：共有APIのモデル・GGUF hash・llama.cpp版・template・sampling・CPU/GPUモード・共有負荷を記録。[共用API](shared-llm-api-ja.md)の8094を使う。既存promptありと最小promptの比較を分ける。主たる採用判定は既存promptあり。
2. **失敗の分離**：同じ録音でSTT単体→正解テキストでLLM→認識テキストでLLM→live音声を測る。LLM重みだけでVoskのCERが下がるとは想定しない。誤認識の補完は否定・数量・名前の勝手な変更を別に検出する。
3. **解析素材の準備**：現行GGUFの配布元・元checkpoint revisionを確認。元のBF16/FP16 safetensorsとtokenizer/configが必要。35BのBF16重みだけで約70GB、さらに活性・作業コピー・変換領域が必要。12GB GPUへの全量ロードを前提にせず、CPU RAM・空きディスク・解析に要する時間を見積もる。量子化重みを逆変換して元精度が復元したとは扱わない。
4. **観察**：編集用の対照例を作成し、開発評価・holdoutと質問や会話系列を分ける。口調、外観知識、身体操作判断を個別に試す。最初は各20組程度で実token位置・hook・モジュール形状を確認。MoEではrouter、shared/expert MLP、転置・packingが実装ごとに違う。名前の似た`down_proj`を無条件に編集しない。
5. **小さな探索**：一つの行動仮説、一つの候補モジュール、rank 1から開始。activation interventionで効き目がなければ重み化しない。保護例にJSON、ツール引数、停止、一般推論、非シエル役を含める。初回の探索上限は最大8候補、各候補の開発試行数・token・時間予算を事前固定。層探索自体も予算に数える。
6. **量子化と比較**：未編集元→未編集Q4_K_M、同じ元→編集→Q4_K_Mを作る。現行GGUF、再変換した未編集対照、編集版の三者を比較する。変換器・imatrixのhashを固定し、imatrixにholdoutを使わない。差分が量子化で消えた場合も失敗として記録。
7. **最終評価**：候補選定後にholdoutを一度開き、人格の人手評価、ツール・一般性能、音声、実機の条件を確認する。見た結果で再調整したholdoutは開発用へ移し、新しい系列を用意。採用条件を満たさなければ基準を維持する。

本番GGUFを上書きしない。候補重み・基準重み・変換物・manifestはGit対象外の別ディレクトリへ保存。推論APIだけでは内部活性や重みを編集できない。プロンプト候補は別ディレクトリでGit管理し、通常設定への採用と分ける。実施済みの比較結果は[確認状況](../testing/verification-status-ja.md)。35B量子化GGUFの限定編集は実行済みだが、反復改善と他機能の維持を両立するモデルの採用は未達。

## 実験manifestと復元

実験ごとにbase repository/revision/hash、編集対象tensor/shape/dtype、仮説、観察例hash、token位置、hookコードhash、層・rank・α・seed、forward/generation回数、元/差分ノルム、変更要素数、保存後hash、変換版・設定・hash、評価器・prompt・suite hash、実行条件、全候補の失敗を残す。秘密・利用者の録音・元重みはGitへ入れない。

復元は差分を逆算して引くのでなく、未変更の基準ファイルへ戻しhashを照合する。候補の実機評価は専用worker/APIを使い、通常サービスへの採用は評価結果を確認した後の別工程とする。
