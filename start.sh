#!/usr/bin/env bash
set -eo pipefail
cd "$(dirname "$0")"
if [[ "${CONDA_DEFAULT_ENV:-}" != "codex-swarm" ]]; then
  command -v conda >/dev/null || { echo "未找到 conda，请参阅 readme.md" >&2; exit 1; }
  source "$(conda info --base)/etc/profile.d/conda.sh"
  conda activate codex-swarm
fi
command -v codex >/dev/null || { echo "请先安装 Codex CLI 并运行 codex login" >&2; exit 1; }
if [[ ! -f frontend/dist/index.html ]] || [[ -n "$(find frontend/src frontend/public frontend/index.html frontend/package*.json frontend/vite.config.ts -type f -newer frontend/dist/index.html -print -quit)" ]]; then
  if [[ ! -d frontend/node_modules || frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]]; then
    npm --prefix frontend ci --no-fund --no-audit
  fi
  npm --prefix frontend run build
fi
echo "GPTBot · http://127.0.0.1:8080/  按 Ctrl+C 停止"
exec python -m uvicorn swarm.api:app --host 127.0.0.1 --port 8080 --no-access-log
