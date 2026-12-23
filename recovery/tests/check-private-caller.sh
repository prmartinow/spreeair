#!/bin/bash
# Host project UID only. A disposable subordinate UID tests the package entrypoint.
set -euo pipefail
test "$(id -u)" != 0
test "$(sha256sum ../.cache/bin/livekit-server | cut -d' ' -f1)" = 41e4d0b55ea05c7503874fc3c81cebe31083a5f6d42760362bc428c18fc7de14
export TEST_PACKAGE=${1:?path to unpacked caller}
podman unshare unshare -mpnf --mount-proc bash -ec '
  test "$(id -u)" = 0
  mount -t tmpfs -o mode=755 tmpfs /run
  test ! -e /run/speedair
  cp -r "$TEST_PACKAGE" /run/test-client
  chmod -R a+rX /run/test-client
  ip link set lo up
  ip link add test0 type dummy
  ip addr add 192.0.2.1/32 dev test0
  ip link set test0 up
  test -z "$(ip route show default)"
  timeout 40 ../.venv/bin/python -m tests.private_peer
'
