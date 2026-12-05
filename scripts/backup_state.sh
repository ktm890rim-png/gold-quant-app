#!/usr/bin/env bash
# File-copy snapshot, not a transaction: stop writers for a consistent backup.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
umask 077
mkdir -p -- "$ROOT/backups"
DEST="$(mktemp -d "$ROOT/backups/$(date -u +%Y%m%dT%H%M%SZ).XXXXXX")"
mkdir -p -- "$DEST/backend/data"
shopt -s nullglob
FILES=("$ROOT"/backend/data/*.json)
COUNT=0
for FILE in "${FILES[@]}"; do
  [[ -f "$FILE" ]] || continue
  cp -p -- "$FILE" "$DEST/backend/data/"
  COUNT=$((COUNT + 1))
done
for DIR in reports backend/reports; do
  if [[ -d "$ROOT/$DIR" ]]; then
    cp -Rp -- "$ROOT/$DIR" "$DEST/$DIR"
  fi
done
printf '备份完成：%s\n状态 JSON 文件：%s\n' "$DEST" "$COUNT"
printf '如需一致性快照，请在备份前停止写入服务。\n'
