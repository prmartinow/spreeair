#!/bin/bash
# Stage a userspace runtime from the same pinned Python base and wheel subset.
# Run rootless on SpeedAir. Never execute from a project-writable path as service UID.
set -euo pipefail
out=${1:?new output directory}
wheels=${2:?offline Opal wheelhouse}
umask 077
mkdir -m 700 "$out"
base=$(awk 'NR==1 && $1=="FROM" {print $2}' packaging/Containerfile)
[[ "$base" =~ @sha256:[0-9a-f]{64}$ ]]
python3 packaging/select_wheels.py opal | grep -E '^(aiofiles|aiohappyeyeballs|aiohttp|aiosignal|attrs|frozenlist|idna|livekit|multidict|numpy|propcache|protobuf|types-protobuf|typing-extensions|yarl)==' > "$out/caller.lock"
test "$(wc -l < "$out/caller.lock")" -eq 15
podman run --pull=never --network=none --user 10001:10001 --security-opt=no-new-privileges \
  --read-only --cap-drop=ALL --rm "$base" tar -C /usr/local --exclude=lib/python3.12/site-packages -cf - \
  bin/python3.12 lib/libpython3.12.so.1.0 lib/python3.12 | tar -xf - -C "$out"
cp private_caller.py "$out/"
"$out/bin/python3.12" -IB -m ensurepip --default-pip > /dev/null
"$out/bin/python3.12" -IB -m pip --isolated install --disable-pip-version-check --no-index \
  --find-links="$wheels" --no-deps --only-binary=:all: --require-hashes --no-compile \
  --no-cache-dir -r "$out/caller.lock"
"$out/bin/python3.12" -IB -m pip --disable-pip-version-check uninstall -y pip >/dev/null
rm "$out/bin/f2py" "$out/bin/numpy-config" "$out/bin/idna"
"$out/bin/python3.12" -IB -c 'import aiohttp, ssl; from livekit import rtc; print(rtc.Room, aiohttp.__version__)'
