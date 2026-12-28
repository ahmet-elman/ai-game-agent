#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="/sgoinfre/ahelman/ai-game-agent"
export TMPDIR="${BASE_DIR}/tmp"
export XDG_CACHE_HOME="${BASE_DIR}/tmp/xdg-cache"
export PIP_CACHE_DIR="${BASE_DIR}/pip-cache"
export OLLAMA_MODELS="${BASE_DIR}/ollama-models"
export PYTHONDONTWRITEBYTECODE=1

mkdir -p "${TMPDIR}" "${XDG_CACHE_HOME}" "${BASE_DIR}/reports"

PYTHON_BIN="${BASE_DIR}/venv/bin/python3"

if [[ "${1:-}" == "--cli" ]]; then
    shift
    exec "${PYTHON_BIN}" "${BASE_DIR}/cli.py" "$@"
else
    exec "${PYTHON_BIN}" "${BASE_DIR}/gui_panel.py" "$@"
fi
