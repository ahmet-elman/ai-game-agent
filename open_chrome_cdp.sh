#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="/sgoinfre/ahelman/ai-game-agent"
PROFILE_DIR="${BASE_DIR}/chrome-cdp-profile"
CACHE_DIR="${BASE_DIR}/tmp/chrome-cache"

mkdir -p "${PROFILE_DIR}" "${CACHE_DIR}"

CHROME_BIN=""
for candidate in /opt/google/chrome/chrome /usr/bin/google-chrome-stable /usr/bin/google-chrome; do
    if [[ -x "${candidate}" ]]; then
        CHROME_BIN="${candidate}"
        break
    fi
done

if [[ -z "${CHROME_BIN}" ]]; then
    echo "Google Chrome çalıştırılabilir dosyası bulunamadı." >&2
    exit 1
fi

exec "${CHROME_BIN}" \
    --remote-debugging-port=9222 \
    --user-data-dir="${PROFILE_DIR}" \
    --disk-cache-dir="${CACHE_DIR}" \
    --no-first-run \
    "${1:-about:blank}"
