#!/usr/bin/env bash
# Default: verify native daemon auth and local Taildrop pickup.
# Optional LAN harness (KST_TEST_LAN=1): add a simulated wlan0 with an
# overlapping peer-advertised subnet and verify the local-route engine.
#   KST_TEST_LAN_MODE=auto|local|tailscale|off  (default auto)
#   KST_TEST_LAN_EXIT=1  advertise exit defaults and also verify strict and
#                        allow-LAN exit-node configurations
set -euo pipefail
if [[ ${1:-} != --inside ]]; then
 [[ $# == 5 ]] || { echo "usage: $0 DAEMON CLI TESTCONTROL SECCOMP OUTPUT_DIR"; exit 2; }
 exec unshare --user --map-root-user --net --mount "$0" --inside "$(realpath "$1")" "$(realpath "$2")" "$(realpath "$3")" "$(realpath "$4")" "$(realpath "$5")"
fi
daemon=$2; cli=$3; control=$4; reject=$5; output=$6
lan=${KST_TEST_LAN:-0}
lan_mode=${KST_TEST_LAN_MODE:-auto}
work=$(mktemp -d "$output/daemon-case.XXXXXX")
echo "DAEMON_EVIDENCE=$work"
holder=; control_pid=; dns_pid=; daemon_pid=; up_pid=
cleanup(){
 for pid in "$up_pid" "$daemon_pid" "$dns_pid" "$control_pid" "$holder"; do [[ -z $pid ]] || kill "$pid" 2>/dev/null || :; done
}
trap cleanup EXIT
mount --make-rprivate /
# The daemon reads TUN queues from sysfs in this private network namespace.
mount -t sysfs -o ro,nosuid,nodev,noexec sysfs /sys
: > "$work/resolv.conf"; mount --bind "$work/resolv.conf" /etc/resolv.conf
: > "$work/tun"; mount --bind /dev/net/tun "$work/tun"
ip link set lo up
unshare --net sleep 180 & holder=$!
for _ in {1..50}; do [[ $(readlink /proc/"$holder"/ns/net) != $(readlink /proc/self/ns/net) ]] && break; sleep .02; done
ip link add wan0 type veth peer name peer0
ip link set peer0 netns "$holder"
ip addr add 192.0.2.1/24 dev wan0; ip link set wan0 up
nsenter -t "$holder" -n ip addr add 192.0.2.2/24 dev peer0
nsenter -t "$holder" -n ip link set peer0 up
nsenter -t "$holder" -n ip link set lo up
ip route add default via 192.0.2.2 dev wan0 table 100
ip rule add pref 10000 lookup 100
ip rule add pref 5210 fwmark 0x80000/0xff0000 lookup main
ip rule add pref 5230 fwmark 0x80000/0xff0000 lookup default
ip rule add pref 5250 fwmark 0x80000/0xff0000 unreachable
if [[ $lan == 1 ]]; then
 ip link add wlan0 type veth peer name lanpeer0
 ip link set lanpeer0 netns "$holder"
 ip addr add 10.23.40.110/24 dev wlan0; ip link set wlan0 up
 nsenter -t "$holder" -n ip addr add 10.23.40.21/24 dev lanpeer0
 nsenter -t "$holder" -n ip addr add 10.23.40.1/24 dev lanpeer0
 nsenter -t "$holder" -n ip link set lanpeer0 up
 # Non-main (and not table 52) default route supplies the LAN gateway hint.
 ip route add default via 10.23.40.1 dev wlan0 table 200
 # Once table 52 has no LAN route, normal fallback reaches the main-table
 # connected LAN route before the fixture's control default-route table.
 ip rule add pref 9000 to 10.23.40.0/24 lookup main
fi
unset ALL_PROXY all_proxy HTTP_PROXY HTTPS_PROXY http_proxy https_proxy
mount -t tmpfs tmpfs /dev
mkdir -p /dev/socket /dev/__properties__ /dev/net
: > /dev/null; : > /dev/net/tun; mount --bind "$work/tun" /dev/net/tun
python3 "$(dirname "$0")/dnsproxyd.py" > "$work/dns.log" 2>&1 & dns_pid=$!
nsenter -t "$holder" -n "$control" > "$work/control.log" 2>&1 & control_pid=$!
for _ in {1..100}; do [[ -S /dev/socket/dnsproxyd ]] && curl -fsS --max-time 1 http://192.0.2.2:18081/health >/dev/null && break; sleep .05; done
export TS_FORCE_LINUX_BIND_TO_DEVICE=true TS_NO_LOGS_NO_SUPPORT=true
if [[ $lan == 1 ]]; then
 case $lan_mode in
  auto|local)
   export KST_LOCAL_LAN_TUN=tailscale0
   export KST_LAN_MODE=$lan_mode
   ;;
  tailscale|off)
   unset KST_LOCAL_LAN_TUN KST_LAN_MODE
   ;;
  *)
   echo "FAIL: invalid KST_TEST_LAN_MODE=$lan_mode (expected auto, local, tailscale, or off)"
   exit 2
   ;;
 esac
fi
"$reject" "$daemon" --state="$work/tailscaled.state" --statedir="$work" --socket="$work/tailscaled.sock" --tun=tailscale0 --port=0 > "$work/daemon.log" 2>&1 & daemon_pid=$!
for _ in {1..100}; do [[ -S "$work/tailscaled.sock" ]] && break; kill -0 "$daemon_pid"; sleep .05; done
up_args=(up --login-server=http://kst-issue1.invalid:18081 --netfilter-mode=off --accept-dns=false --timeout=20s)
[[ $lan == 1 ]] && up_args+=(--accept-routes)
timeout 25 "$cli" --socket="$work/tailscaled.sock" "${up_args[@]}" > "$work/up.log" 2>&1 & up_pid=$!
auth=
for _ in {1..200}; do
 auth=$(grep -o 'http://kst-issue1.invalid:18081/auth/[a-f0-9]*' "$work/up.log" | head -1 || :)
 [[ -n $auth ]] && break
 kill -0 "$up_pid" 2>/dev/null || break
 sleep .05
done
if [[ -z $auth ]]; then echo 'FAIL: no fresh-login auth URL'; cat "$work/up.log"; tail -12 "$work/daemon.log"; exit 1; fi
curl -fsS --max-time 3 --resolve kst-issue1.invalid:18081:192.0.2.2 "$auth"
wait "$up_pid"; up_pid=
"$cli" --socket="$work/tailscaled.sock" status --json > "$work/status.json"
python3 - "$work/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]));assert s['BackendState']=='Running',s['BackendState'];assert s['TailscaleIPs'];print('PASS: fresh native daemon authorized against isolated control, BackendState=Running')
PY
ip link show tailscale0
# Exercise local pickup, not peer transport. Only the daemon creates this inbox.
inboxes=("$work"/files/*-uid-*)
[[ ${#inboxes[@]} == 1 && -d ${inboxes[0]} ]] || { echo 'FAIL: missing unique Taildrop inbox'; exit 1; }
mkdir "$work/pickup"
printf 'isolated Taildrop test\n' > "$work/expected"
cp "$work/expected" "${inboxes[0]}/fixture.txt"
timeout 10 "$cli" --socket="$work/tailscaled.sock" file get "$work/pickup"
cmp "$work/expected" "$work/pickup/fixture.txt"
echo 'PASS: private Taildrop inbox created and local file pickup verified'

if [[ $lan == 1 ]]; then
 table52_has_prefix(){
  ip route show table 52 | awk '{print $1}' | grep -Fxq "$1"
 }
 table52_has_default_route(){
  ip route show table 52 | grep -Eq '^(default|0\.0\.0\.0/0) '
 }
 wait_table52_prefix(){
  local prefix=$1 want=$2 timeout=${3:-30}
  local deadline=$((SECONDS+timeout))
  while (( SECONDS < deadline )); do
   if table52_has_prefix "$prefix"; then
    [[ $want == present ]] && return 0
   else
    [[ $want == absent ]] && return 0
   fi
   sleep .2
  done
  echo "FAIL: table 52 did not make $prefix $want"; ip route show table 52 || :; return 1
 }
 wait_table52_default(){
  local want=$1 timeout=${2:-30}
  local deadline=$((SECONDS+timeout))
  while (( SECONDS < deadline )); do
   if table52_has_default_route; then
    [[ $want == present ]] && return 0
   else
    [[ $want == absent ]] && return 0
   fi
   sleep .2
  done
  echo "FAIL: table 52 default route did not become $want"; ip route show table 52 || :; return 1
 }
 wait_route_dev(){
  local dst=$1 dev=$2 timeout=${3:-30}
  local deadline=$((SECONDS+timeout)) out
  while (( SECONDS < deadline )); do
   out=$(ip route get "$dst" 2>/dev/null || :)
   if grep -Eq " dev ${dev}( |\$)" <<<"$out"; then printf '%s\n' "$out"; return 0; fi
   sleep .2
  done
  echo "FAIL: route to $dst did not use dev $dev"; ip route get "$dst" || :; ip route show table 52 || :; return 1
 }
 wait_lan_counter(){
  local field=$1 min=$2 timeout=${3:-30}
  local deadline=$((SECONDS+timeout)) val
  while (( SECONDS < deadline )); do
   curl -fsS --max-time 1 http://192.0.2.2:18081/lan/status > "$work/lan-status.json" 2>/dev/null || :
   val=$(python3 - "$work/lan-status.json" "$field" <<'PY' 2>/dev/null || echo 0
import json,sys
try: print(json.load(open(sys.argv[1])).get(sys.argv[2],0))
except Exception: print(0)
PY
)
   if (( val >= min )); then return 0; fi
   sleep .1
  done
  echo "FAIL: LAN counter $field did not reach $min"; cat "$work/lan-status.json" 2>/dev/null || :; return 1
 }
 set_disco_key(){
  curl -fsS --max-time 3 "http://192.0.2.2:18081/lan/disco-key?key=$1" > "$work/lan-key-$1.json"
 }
 check_peer_visibility(){
  curl -fsS --max-time 2 http://192.0.2.2:18081/lan/status > "$work/lan-status-initial.json"
  "$cli" --socket="$work/tailscaled.sock" status --json > "$work/status.json"
  "$cli" --socket="$work/tailscaled.sock" debug netmap > "$work/netmap.json"
  python3 - "$work/status.json" "$work/netmap.json" "$work/lan-status-initial.json" <<'PY'
import json,sys
status=json.load(open(sys.argv[1])); nm=json.load(open(sys.argv[2])); lan=json.load(open(sys.argv[3]))
peer_node=lan['peer_node']; peer_disco=lan['peer_disco']
assert lan['key']=='wrong' and lan['active_disco']==lan['wrong_disco'] and lan['active_disco']!=lan['good_disco'], lan
assert lan['good_disco']==peer_disco, (lan['good_disco'], peer_disco)
peers=status.get('Peer') or {}
p=peers.get(peer_node)
if p is None:
    for cand in peers.values():
        if '100.64.99.21' in (cand.get('TailscaleIPs') or []): p=cand; break
assert p is not None, ('fake peer missing from status', list(peers))
assert '100.64.99.21' in (p.get('TailscaleIPs') or []), p
assert p.get('Online') is True, p.get('Online')
routes=set(('10.23.40.0/24','192.168.8.0/24'))
assert routes <= set(p.get('PrimaryRoutes') or []), p.get('PrimaryRoutes')
assert routes <= set(p.get('AllowedIPs') or []), p.get('AllowedIPs')
nm_peers=nm.get('Peers') or []
np=next((x for x in nm_peers if x.get('Key')==peer_node), None)
if np is None:
    print('NETMAP_PEER_KEYS', [x.get('Key') for x in nm_peers], file=sys.stderr)
    raise AssertionError('fake peer missing from netmap')
assert np.get('DiscoKey')==peer_disco, (np.get('DiscoKey'), peer_disco)
assert np.get('StableID'), np
assert '10.23.40.21:41641' in (np.get('Endpoints') or []), np.get('Endpoints')
assert routes <= set(np.get('PrimaryRoutes') or []), np.get('PrimaryRoutes')
assert routes <= set(np.get('AllowedIPs') or []), np.get('AllowedIPs')
assert np.get('Online') is True, np.get('Online')
print('PASS: fake LAN peer visible in status and netmap with advertised routes and endpoint')
PY
 }
 check_peer_visibility
 echo '=== LAN topology and rules ==='
 ip -br addr show wlan0
 ip route show table main
 ip route show table 200
 ip rule
 ip route show table all | grep -E '10\.23\.40|default' || :
 if [[ $lan_mode == auto ]]; then
  # Wrong key: a probe is rejected and both remote and overlapping routes stay in table 52.
  wait_lan_counter bad_opens 1 25
  curl -fsS --max-time 2 http://192.0.2.2:18081/lan/status > "$work/lan-status-wrong.json"
  python3 - "$work/lan-status-wrong.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s['key']=='wrong' and s['active_disco']==s['wrong_disco'] and s['active_disco']!=s['good_disco'], s
assert s['bad_opens']>=1 and s['pings']==0 and s['pongs']==0, s
print('PASS: wrong disco key rejects probe with no pong')
PY
  wait_table52_prefix 192.168.8.0/24 present 25
  wait_table52_prefix 10.23.40.0/24 present 25
  ip route show table 52 > "$work/table52-wrong.txt"
  wait_route_dev 10.23.40.21 tailscale0 15
  set_disco_key good
  # Correct key: overlapping LAN route becomes local; remote subnet stays in table 52.
  wait_table52_prefix 10.23.40.0/24 absent 45
  wait_table52_prefix 192.168.8.0/24 present 10
  wait_lan_counter pongs 1 20
  ip route show table 52 > "$work/table52-good.txt"
  wait_route_dev 10.23.40.21 wlan0 15
  wait_route_dev 192.168.8.5 tailscale0 15
  curl -fsS --max-time 2 http://192.0.2.2:18081/lan/status > "$work/lan-status-good.json"
  python3 - "$work/lan-status-good.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s['key']=='good' and s['active_disco']==s['good_disco'], s
assert s['pings']>=1 and s['pongs']>=1 and s['bad_opens']>=1, s
print('PASS: LAN auto mode probes with wrong then good key; local route wins and remote stays tunneled')
PY
 elif [[ $lan_mode == local ]]; then
  # Local mode never probes; the private LAN prefix is always excluded.
  wait_table52_prefix 192.168.8.0/24 present 25
  wait_table52_prefix 10.23.40.0/24 absent 25
  ip route show table 52 > "$work/table52-local.txt"
  wait_route_dev 10.23.40.21 wlan0 15
  wait_route_dev 192.168.8.5 tailscale0 15
  set_disco_key good
  wait_table52_prefix 10.23.40.0/24 absent 10
  sleep 1
  curl -fsS --max-time 2 http://192.0.2.2:18081/lan/status > "$work/lan-status-local.json"
  python3 - "$work/lan-status-local.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s['pings']==0 and s['pongs']==0 and s['bad_opens']==0, s
print('PASS: LAN local mode excludes private LAN without dispatching probes')
PY
 else
  # Engine disabled: table 52 retains the overlapping route and traffic uses tailscale0.
  wait_table52_prefix 192.168.8.0/24 present 25
  wait_table52_prefix 10.23.40.0/24 present 25
  ip route show table 52 > "$work/table52-tailscale.txt"
  wait_route_dev 10.23.40.21 tailscale0 15
  set_disco_key good
  sleep 1
  wait_table52_prefix 10.23.40.0/24 present 10
  wait_route_dev 10.23.40.21 tailscale0 10
  curl -fsS --max-time 2 http://192.0.2.2:18081/lan/status > "$work/lan-status-tailscale.json"
  python3 - "$work/lan-status-tailscale.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s['pings']==0 and s['pongs']==0, s
print('PASS: LAN engine disabled mode keeps overlapping route on tailscale0')
PY
 fi
 if [[ ${KST_TEST_LAN_EXIT:-0} == 1 && $lan_mode != tailscale && $lan_mode != off ]]; then
  echo '=== LAN exit-node strict / allow-LAN ==='
  "$cli" --socket="$work/tailscaled.sock" set --exit-node=100.64.99.21 --exit-node-allow-lan-access=false > "$work/exit-strict.log" 2>&1
  wait_table52_default present 20
  wait_table52_prefix 10.23.40.0/24 present 20
  ip route show table 52 > "$work/table52-exit-strict.txt"
  wait_route_dev 10.23.40.21 tailscale0 15
  wait_route_dev 192.168.8.5 tailscale0 15
  "$cli" --socket="$work/tailscaled.sock" set --exit-node=100.64.99.21 --exit-node-allow-lan-access=true > "$work/exit-allow.log" 2>&1
  wait_route_dev 10.23.40.21 wlan0 45
  wait_table52_prefix 10.23.40.0/24 absent 10
  wait_route_dev 192.168.8.5 tailscale0 20
  wait_table52_default present 10
  ip route show table 52 > "$work/table52-exit-allow.txt"
  "$cli" --socket="$work/tailscaled.sock" set --exit-node= --exit-node-allow-lan-access=false > "$work/exit-clear.log" 2>&1
  wait_table52_default absent 20
  wait_table52_prefix 10.23.40.0/24 absent 20
  wait_route_dev 10.23.40.21 wlan0 20
  wait_route_dev 192.168.8.5 tailscale0 15
  echo 'PASS: strict exit keeps LAN on tailscale0; allow-LAN restores local LAN after re-probe'
 fi
 # Removing the LAN link must restore the overlapping route to table 52.
 ip link del wlan0
 wait_table52_prefix 10.23.40.0/24 present 25
 wait_table52_prefix 192.168.8.0/24 present 10
 ip route show table 52 > "$work/table52-fallback.txt"
 wait_route_dev 10.23.40.21 tailscale0 20
 wait_route_dev 192.168.8.5 tailscale0 15
 echo 'PASS: removing wlan0 falls back to tailscale0/table 52'
fi
