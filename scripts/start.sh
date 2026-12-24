#!/usr/bin/env bash
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"

# Read plain VEXORA_KEY=value only. Never source a config as shell code.
if [[ -f .env ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    if [[ "$line" =~ ^(VEXORA_[A-Z0-9_]+)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      if [[ ! -v $key ]]; then export "$key=${BASH_REMATCH[2]}"; fi
    fi
  done < .env
fi

mode=core
if [[ "${1-}" == "--telegram" ]]; then mode=telegram; shift; fi
if [[ ! -x .venv/bin/python ]]; then
  python="${PYTHON:-python3}"
  "$python" -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
  "$python" -m venv .venv
fi
python="$repo/.venv/bin/python"
requirements_hash="$("$python" -c 'import hashlib; print(hashlib.sha256(open("requirements.txt","rb").read()).hexdigest())')"
if [[ "$(cat .venv/.vexora-requirements 2>/dev/null || true)" != "$requirements_hash" ]]; then
  "$python" -m pip install -r requirements.txt
  printf '%s\n' "$requirements_hash" > .venv/.vexora-requirements
fi
if [[ "$mode" == telegram ]]; then exec "$python" -m vexora.telegram_bot "$@"; fi
if [[ ! -f ui/dist/index.html ]]; then
  (cd ui && npm ci --no-audit --no-fund && npm run build)
fi
exec "$python" -m vexora "$@"
