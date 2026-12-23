#!/bin/bash
# Run from recovery/ with the reviewed wheels already present.
set -euo pipefail
out=${1:?pass artifact directory containing wheelhouse}
rev=$(git rev-parse --verify HEAD)
test -z "$(git status --porcelain -- .)"
ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
python3 packaging/select_wheels.py > "$ctx/worker.lock"
mkdir "$ctx/wheelhouse"
while read -r hash file; do
    [[ "$file" =~ ^[a-zA-Z0-9._+-]+\.whl$ ]]
    cp "$out/wheelhouse/$file" "$ctx/wheelhouse/"
done < packaging/wheels.sha256
(cd "$ctx/wheelhouse" && sha256sum -c - --quiet) < packaging/wheels.sha256
cp --parents worker.py adapters/{__init__,native}.py domains/spreeair/{service,cases}.py "$ctx"
cp packaging/Containerfile "$ctx/"
tag="localhost/spreeair/openai-worker:$rev"
podman build --http-proxy=false --format oci --platform linux/amd64 --pull=never --network=none --timestamp 0 \
    --label "org.opencontainers.image.revision=$rev" --tag "$tag" "$ctx"
podman save --format oci-archive --output "$out/$rev.oci.tar" "$tag"
tar -xOf "$out/$rev.oci.tar" index.json
