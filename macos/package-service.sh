#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
BUILD="$PWD/.runtime/macbuild"
mkdir -p "$BUILD"
PYTHON="${PYTHON:-python}"
TARGET="${1:-$BUILD/Service}"
if [[ -e "$TARGET" ]]; then
  echo "需要新的构建目录。$TARGET 已存在" >&2
  exit 1
fi
"$PYTHON" macos/package.py "$TARGET"
