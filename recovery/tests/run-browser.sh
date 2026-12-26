#!/bin/bash
set -euo pipefail
export PYTHONPATH="$PWD/.."
export REHEARSAL_PASSWORD=$(python -c 'import secrets;print(secrets.token_hex(24))')
export NODE_PATH="$PWD/../.cache/.browser/node_modules"
export PLAYWRIGHT_BROWSERS_PATH="$PWD/../.cache/.browser/pw"
server=app.server
test=tests/browser.cjs
if [[ ${1:-} == opal ]]; then
  server=tests.opal_browser
  test=tests/opal_browser.cjs
fi
TEST_RUNTIME=$(mktemp -d)
export TEST_RUNTIME
python -m "$server" >../.cache/app.log 2>&1 &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true; rm -rf -- "$TEST_RUNTIME"' EXIT
for n in {1..100}; do
  kill -0 "$pid" || exit 1
  if curl --silent --fail http://127.0.0.1:8797/ >/dev/null; then break; fi
  sleep .1
done
node "$test"
