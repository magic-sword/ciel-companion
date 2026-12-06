# システム構成

> 責務：プロセス・配置・接続・共有範囲の地図。

この資料は配置する部品、接続、状態の共有範囲を説明する。設計上の判断は[設計方針](design-policy-ja.md)、設定値と反映は[実行設定](../operations/local-runtime-ja.md)、検証範囲は[確認状況](../testing/verification-status-ja.md)を参照する。

## 全体像

```mermaid
flowchart LR
  U[Unity・Live2D] <--> K[LiveKit]
  K <--> A[会話ホスト]
  A <--> L[OpenAI または共有ローカルLLM]
  A --> T[Irodori-TTS]
  T --> A
  A <--> D[中核の記憶（テキスト）]
  A -.-> P[PostgreSQL・pgvector（選んだときだけ）]
  A <--> M[会話専用MCPサービス]
  A <--> G[ゲームMCP・Minecraftの体]
  A -.-> W[世界API（選んだときだけ）]
  W --> G
  G --> E[サービス入力の検証・反応調停]
  M --> E
  E --> A
```

通常のComposeはpipeline＋Irodori。ローカル音声はCPUのVosk、通常の音声認識はOpenAI。推論方式は本番と開発で独立して選ぶ。旧Realtime・声質変換は比較用の選択肢で、通常経路と混ぜない。

## 部品と正本

| 部品 | 場所 | 担当する状態・詳細 |
|---|---|---|
| Companion / Broadcast | `unity/` | 共通Runtime Prefab、端末の表示・音声・設定。[アプリ構成](../app/app-composition-ja.md) |
| 会話ホスト | `server/agent/` | 部屋ごとの履歴、発話、受付と実行管理。[会話pipeline](../conversation/conversation-pipeline-ja.md) |
| 判断ループ | `server/agent/world_loop.py`・`world_voice.py` | 世界APIで遊ぶときの決定・技・振り返り。`CIEL_WORLD_URL`のときだけ。[世界API](../games/world-api-ja.md) |
| 会話専用サービス | `server/agent/session_mcp.py`・`service_mcp.py` | 記憶・検索・歌・画像などのMCP境界。[サービス境界](../conversation/service-boundaries-ja.md) |
| 共有LLM | `server/local-llm/` | ループバックの推論APIとGPU/CPU切替。[共有API](../operations/shared-llm-api-ja.md) |
| 音声合成 | `server/tts-irodori/` | 会話間で共有するGPU合成・待機と取消 |
| 中核の記憶 | `server/agent/core_memory.py`、`server/agent/data/memory/` | 博士のこと・関係・好み・出来事のテキストと索引。既定。[中核の記憶](../services/core-memory-ja.md) |
| 記憶DB | PostgreSQL・pgvector | 以前の人の記録（同意・人物・声・メモ）。`CIEL_MEMORY_BACKEND=postgres`のときだけ。[共有記憶](../services/shared-memory-ja.md) |
| Minecraft | `server/minecraft/` | 体の所有権、計画、技、観測・修復、MCPと世界APIの窓口。[Minecraft](../games/minecraft/minecraft-design-ja.md) |
| 歌の分析 | `server/singing/` | 歌声のローカル解析。[歌](../services/singing-scoring-ja.md) |
| 正式キャラクター | `assets/ciel/` | 採用素材・編集モデル・SDKパッケージ。[制作仕様](../app/live2d/ciel-live2d-production-spec-ja.md) |

実際に固定する版はUnityのProjectVersion/manifest/lock、各Dockerfile・requirements・package-lockを正本とする。最新製品の版という意味ではない。

## 会話と共有資源の分離

端末が接続するLiveKit部屋ごとに、会話履歴、短期の思考、発話待ち、作業クライアントを分離する。別の会話全文を自動で読む機能はない。中核の記憶は本番・開発で別の置き場を持ち、開発へは`scripts/server/core-memory.sh dev-copy`で写す。PostgreSQLを選んだときは共有DBで同期し、main/devの公開範囲・同意・競合検知を維持する。

Minecraftの体を操作できる会話は一つ。ゲームの所有権を取得したことと、MCP接続・能力を読み込んだことを区別する。共有GPUには同時要求・音声合成の待機があり、接続可能であることは低遅延の保証ではない。

Irodoriは合成を直列実行し、会話間で順番を回す。実行中を含め1会話4件・全体64件まで、待機開始25秒・結果待ち30秒。割り込み時は対象要求を取り消し、実行中のGPU処理は結果を捨てる。本文を合成ログへ出さない。数値を変更する場合は`server/tts-irodori/scheduler.py`等の実装と検証も更新する。

## 接続と公開範囲

サーバー側のTTS 8766、歌8767、DB5433、共有LLM8094/制御8095、Minecraft MCP8771は原則ループバックで利用する。ComposeはLinuxのhost networkを前提とする。端末へOpenAIやDBのキーを埋め込まない。Unityの接続設定と秘密情報はGit対象外。

本番、開発、専用ベンチマークは別の配置・Composeプロジェクト。実行検証のために通常ワールドを初期化しない。[ビルド・配置](../development/build-ja.md)、[ベンチマーク](../games/minecraft/minecraft-benchmark-ja.md)に従う。
