#!/usr/bin/env bash
# Build the isolated competition service from tracked inputs only.
set -euo pipefail
cd "$(dirname "$0")/.."
rev=$(git rev-parse --verify --end-of-options "${1:-HEAD}^{commit}")
image="localhost/spreeair-live:$rev"
context=$(mktemp -d)
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$context"' EXIT
git archive "$rev" deploy/Containerfile.live deploy/live.lock spreeair web | tar -xf - -C "$context"
podman build --pull=missing --timestamp "$(git show -s --format=%ct "$rev")" \
    --label "org.opencontainers.image.revision=$rev" --tag "$image" \
    --file "$context/deploy/Containerfile.live" "$context"
echo "$image"
