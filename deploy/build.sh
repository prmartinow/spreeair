#!/usr/bin/env bash
# Usage: bash deploy/build.sh [git-revision] after running both model setup scripts.
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C
revision=$(git rev-parse --verify --end-of-options "${1:-HEAD}^{commit}")
image="localhost/spreeair:$revision"
context=$(mktemp -d)
trap 'rm -rf -- "$context"' EXIT

# Keep local configuration, tests and other untracked files out of the build.
git archive "$revision" deploy/Containerfile deploy/requirements.lock \
    spreeair web | tar -xf - -C "$context"
test -f "$context/spreeair/access.py" && test -f "$context/spreeair/login.html" || {
    echo "Missing gated entry point or login page" >&2
    exit 1
}

# The combined digest covers file names and contents of both extracted models.
# It was computed from clean downloads verified by the two setup scripts.
mkdir "$context/.models"
cp -R .models/{en_US-ljspeech-medium,vosk-model-small-en-us-0.15} "$context/.models/"
(
    cd "$context/.models"
    test -z "$(find . ! -type d ! -type f -print -quit)" || exit 1
    digest=$(find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum)
    if [[ ${digest%% *} != 9bc0b9ca8c8d30d6e5e877c55f538df42dea27bf2ac4ca568eb884af600b858d ]]; then
        echo "Speech model checksum mismatch" >&2
        exit 1
    fi
    chmod -R a+rX .
)

podman build --pull=missing --timestamp "$(git show -s --format=%ct "$revision")" \
    --label "org.opencontainers.image.revision=$revision" --tag "$image" \
    --file "$context/deploy/Containerfile" "$context"
echo "$image"
