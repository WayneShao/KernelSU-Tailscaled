#!/bin/sh
# Run inside a fresh network namespace, with a private writable working dir.
set -eu
bb=${KST_TEST_BUSYBOX:-}
host=$(readlink /proc/1/ns/net)
ours=$(readlink /proc/self/ns/net)
[ "$host" != "$ours" ] || exit 2
[ ! -e ready ] && [ ! -e done ] || exit 2
testbin=$1
$bb unshare -n sleep 35 &
holder=$!
trap 'kill "$holder" 2>/dev/null || :; wait "$holder" 2>/dev/null || :' EXIT
tries=0
while [ "$(readlink "/proc/$holder/ns/net")" = "$ours" ]; do
    tries=$((tries + 1))
    [ "$tries" -lt 100 ] || exit 2
    $bb sleep 0.02
done
peer() { $bb nsenter -t "$holder" -n "$@"; }
peer_ns=$(peer readlink /proc/self/ns/net)
[ -n "$peer_ns" ] && [ "$peer_ns" != "$ours" ] && [ "$peer_ns" != "$host" ] || exit 2
echo 'PASS isolated namespaces'
ip link add wlan0 type veth peer name peer0
ip link set dev peer0 netns "$holder"
ip link set lo up
ip addr add 10.23.40.110/24 dev wlan0
ip link set wlan0 up
peer ip link set lo up
peer ip addr add 10.23.40.21/24 dev peer0
peer ip link set peer0 up
KST_ISOLATED_ROLE=receiver $bb nsenter -t "$holder" -n "$testbin" -test.run '^TestKSTIsolated$' -test.timeout 20s -test.v >receiver.log 2>&1 &
receiver=$!
rc=0
KST_ISOLATED_ROLE=sender "$testbin" -test.run '^TestKST(Isolated|Pong)$' -test.v -test.timeout 20s || rc=1
wait "$receiver" || rc=1
cat receiver.log
exit "$rc"
