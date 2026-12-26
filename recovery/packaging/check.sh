#!/bin/bash
# Mount the synthetic controller separately. No host network, token or signer.
set -euo pipefail
image=${1:?local immutable image ID}
shift
test "$(sha256sum ../.cache/bin/livekit-server | cut -d' ' -f1)" = 41e4d0b55ea05c7503874fc3c81cebe31083a5f6d42760362bc428c18fc7de14
tmp=$(mktemp -d)
trap 'if [[ -n ${cid:-} ]]; then podman rm -f -t 0 "$cid" >/dev/null; fi; rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/{tests,bin}
cp tests/{__init__,worker_room,native_media}.py "$tmp/tests"
cp adapters/voice.py "$tmp"
cp ../.cache/bin/livekit-server "$tmp/bin/"
chmod -R a+rX "$tmp/tests" "$tmp/bin" "$tmp/voice.py"
extra=()
if [[ ${1:-} == opal-trial || ${1:-} == opal-preview ]]; then
  # The worker uses its immutable HTTPS origin. Only this offline network
  # namespace maps it to the ephemeral TLS peer. No host trust changes.
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=app.deepslate.eu \
    -addext subjectAltName=DNS:app.deepslate.eu -keyout "$tmp/peer.key" -out "$tmp/peer.crt" 2>/dev/null
  chmod 0444 "$tmp/peer.crt"
  chmod 0400 "$tmp/peer.key"
  podman unshare chown 10001:10001 "$tmp/peer.key"
  extra=(--add-host app.deepslate.eu:127.0.0.1 --sysctl net.ipv4.ip_unprivileged_port_start=0
    -v "$tmp/peer.key:/peer.key:ro" -v "$tmp/peer.crt:/peer.crt:ro" -e SSL_CERT_FILE=/peer.crt)
fi
cid=$(podman run -d --network=none --pull=never "${extra[@]}" --cap-drop=ALL --security-opt no-new-privileges \
  --read-only --pids-limit=180 --tmpfs /tmp:rw,mode=1777 --tmpfs /run:rw,mode=1777 \
  -v "$tmp/tests:/app/recovery/tests:ro" -v "$tmp/voice.py:/app/recovery/adapters/voice.py:ro" \
  -v "$tmp/bin:/app/.cache/bin:ro" --entrypoint sleep "$image" 400)
pid=$(podman inspect -f '{{.State.Pid}}' "$cid")
test "$(readlink /proc/self/ns/net)" != "$(podman unshare readlink /proc/$pid/ns/net)"
podman unshare nsenter -t "$pid" -n sh -ec '
  test -z "$(ip route show default)"
  ip link add test0 type dummy
  ip addr add 192.0.2.1/32 dev test0
  ip link set test0 up'
# The preview loads the spoken confirmation desk lazily on opted-in calls.
if [[ ${1:-} == opal-preview ]]; then
    podman exec "$cid" python -c 'from adapters.spoken import SpokenDesk'
fi
podman exec --env "FULL_PREVIEW=${FULL_PREVIEW:-0}" "$cid" python -m tests.worker_room "$@"
