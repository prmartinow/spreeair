#!/bin/bash
# Run from recovery/ with the reviewed wheels already present.
set -euo pipefail
out=${1:?pass artifact directory containing wheelhouse}
profile=${2:-openai}
case "$profile" in
    openai) settings=worker_profile.py; manifest=packaging/wheels.sha256 ;;
    opal) settings=packaging/opal_profile.py; manifest=packaging/opal-wheels.sha256 ;;
    opal-trial) settings=packaging/opal_trial_profile.py; manifest=packaging/opal-wheels.sha256 ;;
    *) exit 2 ;;
esac
rev=$(git rev-parse --verify HEAD)
test -z "$(git status --porcelain -- . ../spreeair/{strike,partner,consent,__init__}.py)"
ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
python3 packaging/select_wheels.py "$profile" > "$ctx/worker.lock"
mkdir "$ctx/wheelhouse"
while read -r hash file; do
    [[ "$file" =~ ^[a-zA-Z0-9._+-]+\.whl$ ]]
    cp "$out/wheelhouse/$file" "$ctx/wheelhouse/"
done < "$manifest"
(cd "$ctx/wheelhouse" && sha256sum -c - --quiet) < "$manifest"
cp --parents worker.py adapters/{__init__,native,opal,public,desk,spoken}.py core/{__init__,goals}.py domains/spreeair/{assistance,service,cases,competition,itinerary,receiver}.py "$ctx"
mkdir "$ctx/spreeair"
cp ../spreeair/{__init__,strike,partner,consent}.py "$ctx/spreeair/"
cp "$settings" "$ctx/worker_profile.py"
cp packaging/Containerfile "$ctx/"
tag="localhost/spreeair/$profile-worker:$rev"
podman build --http-proxy=false --format oci --platform linux/amd64 --pull=never --network=none --timestamp 0 \
    --label "org.opencontainers.image.revision=$rev" --tag "$tag" "$ctx"
podman save --format oci-archive --output "$out/$rev.oci.tar" "$tag"
tar -xOf "$out/$rev.oci.tar" index.json
