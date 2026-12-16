#!/usr/bin/env bash
# First launch downloads Python packages and two models. Later runs use local files.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-voice}
if [[ "$mode" != voice && "$mode" != --text ]]; then
    echo "Usage: bash scripts/start.sh [--text]" >&2
    exit 2
fi
python=.venv/bin/python
if [[ ! -x "$python" ]]; then
    if command -v uv >/dev/null; then
        uv venv --python 3.12 .venv
    else
        python3 -m venv .venv
    fi
fi
install() {
    if command -v uv >/dev/null; then
        uv pip install --python "$python" -r "$1"
    else
        "$python" -m pip install -r "$1"
    fi
}
if ! "$python" -c 'import fastapi, statemachine, uvicorn' 2>/dev/null; then
    install requirements.txt
fi
if [[ "$mode" == voice ]]; then
    if ! "$python" -c 'import vosk' 2>/dev/null; then install requirements-speech.txt; fi
    "$python" scripts/setup-speech.py
    if ! "$python" -c 'import piper_tts' 2>/dev/null; then install requirements-playback.txt; fi
    "$python" scripts/setup-playback.py
fi
echo "Open http://127.0.0.1:${PORT:-8796}/ in a local browser."
exec "$python" -m uvicorn spreeair.app:app --host 127.0.0.1 --port "${PORT:-8796}" --no-access-log --no-proxy-headers
