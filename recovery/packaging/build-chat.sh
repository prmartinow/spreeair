#!/bin/bash
# Run from recovery/ with the reviewed wheels already present.
set -euo pipefail
out=${1:?pass artifact directory containing wheelhouse}
umask 077
rev=$(git rev-parse --verify HEAD)
test -z "$(git status --porcelain -- . ../web ../spreeair/strike.py ../spreeair/partner.py ../spreeair/consent.py ../spreeair/__init__.py)"
ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
python3 packaging/select_wheels.py chat > "$ctx/chat.lock"
mkdir -p "$ctx/wheelhouse" "$ctx/src/recovery" "$ctx/src/web"
while read -r hash file; do
    [[ "$file" =~ ^[a-zA-Z0-9._+-]+\.whl$ ]]
    cp "$out/wheelhouse/$file" "$ctx/wheelhouse/"
done < packaging/chat-wheels.sha256
(cd "$ctx/wheelhouse" && sha256sum -c - --quiet) < packaging/chat-wheels.sha256
cp --parents app/{__init__,server,chat,demo,runtime,browser_voice,rebooking,adviser,telemetry}.py adapters/{__init__,graph,journal,metrics,reason,desk,public}.py \
    core/{__init__,goals,playout,session}.py domains/spreeair/{__init__,assistance,cases,options,service,competition,itinerary,receiver}.py \
    web/{index.html,pilot.css,pilot.js,voice.html,voice.js,pcm.js} "$ctx/src/recovery/"
mkdir "$ctx/src/recovery/spreeair"
cp ../spreeair/{__init__,strike,partner,consent}.py "$ctx/src/recovery/spreeair/"
cp ../web/{style.css,live.css,language.js,dm-sans.woff2,mark.svg} "$ctx/src/web/"
chmod -R u=rwX,go=rX "$ctx/src"
cp packaging/Containerfile.chat "$ctx/Containerfile"
tag="localhost/spreeair/chat-demo:$rev"
podman --cgroup-manager=cgroupfs build --http-proxy=false --format oci --platform linux/amd64 --pull=never --network=none --timestamp 0 \
    --label "org.opencontainers.image.revision=$rev" --tag "$tag" "$ctx"
podman --cgroup-manager=cgroupfs save --format oci-archive --output "$out/chat-$rev.oci.tar" "$tag"
tar -xOf "$out/chat-$rev.oci.tar" index.json
