#!/usr/bin/env bash
# 中核の記憶（server/agent/core_memory.py。テキストが正本）を、本番の会話サーバーで書き出す・写す・持ち帰る。
# 使い方（Git Bash、リポジトリのルートで）：
#   scripts/server/core-memory.sh export     … 本番の PostgreSQL から博士の分を data/memory へ書き出す（1 回だけ。既にあれば止まる）
#   scripts/server/core-memory.sh dry-run    … 書き出さずに、移す数だけ見る
#   scripts/server/core-memory.sh dev-copy   … 本番の記憶を、開発用の会話サーバーの置き場所へ写す（開発用は写しで動き、本番へ書き戻さない）
#   scripts/server/core-memory.sh pull       … 本番の記憶を手元の .local/core-memory/ へ持ち帰る（Git の外。読む・控えにする）
# 接続先と SSH の鍵は deploy-server.sh と同じ（scripts/server/.env.local か環境変数）。
# サーバーの server/agent/data/ はコンテナが作ったので root のもの。ファイルの操作は、動いている会話サーバーのコンテナの中で行う。
set -euo pipefail
ACTION="${1:-dry-run}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
source "$ROOT/scripts/server/ssh-target.sh" "${2:-}"
PROD=ciel-agent-1
DEV=ciel-dev-agent-dev-1
DIR=/app/data/memory

case "$ACTION" in
  export)
    "${SSH[@]}" "docker exec -i $PROD python memory_export.py --out $DIR" ;;
  dry-run)
    "${SSH[@]}" "docker exec -i $PROD python memory_export.py --out /tmp/ciel-memory-dry-run --dry-run" ;;
  dev-copy)
    "${SSH[@]}" "docker exec -i $PROD tar -C $DIR -cf - . | docker exec -i $DEV sh -c 'rm -rf $DIR/* && tar -C $DIR -xf -' && echo '開発用へ写した'" ;;
  pull)
    OUT="$ROOT/.local/core-memory"
    mkdir -p "$OUT"
    "${SSH[@]}" "docker exec -i $PROD tar -C $DIR --exclude index.sqlite -cf - ." | tar -C "$OUT" -xf -
    echo "持ち帰った：$OUT" ;;
  *)
    echo "使い方：$0 export|dry-run|dev-copy|pull" >&2; exit 2 ;;
esac
