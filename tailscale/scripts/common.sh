#!/system/bin/sh
# Android mksh, BusyBox ash, and the test shell support function-local variables.
# shellcheck disable=SC3043

SCRIPT_DIR=$(CDPATH='' cd -- "${SCRIPT_DIR:-${0%/*}}" 2>/dev/null && pwd -P)
BUNDLE_DIR=${BUNDLE_DIR:-${SCRIPT_DIR%/tailscale/scripts}}
MODDIR=${MODDIR:-/data/adb/modules/kernelsu-tailscaled}
TS_DIR=${TS_DIR:-/data/adb/kernelsu-tailscaled}
. "$BUNDLE_DIR/tailscale/scripts/engine-lib.sh"
engine_select || { echo 'Invalid engine selection' >&2; exit 1; }
BIN_DIR="$ENGINE_DIR/bin"
CONFIG_DIR="$TS_DIR/config"
LOG_DIR="$TS_DIR/logs"
RUN_DIR="$TS_DIR/run"
STATE_FILE="$TS_DIR/tailscaled.state"
SOCKET_FILE="$RUN_DIR/tailscaled.sock"
TAILSCALE_BIN="$BIN_DIR/tailscale"
TAILSCALED_BIN="$BIN_DIR/tailscaled"
TUNNEL_BIN="$BUNDLE_DIR/bin/hev-socks5-tunnel"
SCRIPT_DIR="$BUNDLE_DIR/tailscale/scripts"
SUPERVISOR_SCRIPT="$SCRIPT_DIR/tailscale-supervisor"
LAUNCH_SCRIPT="$SCRIPT_DIR/tailscale-launch"
DAEMON_SCRIPT="$SCRIPT_DIR/tailscale-daemon"
WEB_SCRIPT="$SCRIPT_DIR/tailscale-web"
TUNNEL_SCRIPT="$SCRIPT_DIR/tailscale-tunnel"
SUPERVISOR_PID="$RUN_DIR/supervisor.pid"
DAEMON_PID="$RUN_DIR/tailscaled.pid"
WEB_PID="$RUN_DIR/web.pid"
TUNNEL_PID="$RUN_DIR/tunnel.pid"
KST_SHELL=${KST_SHELL:-/system/bin/sh}
KST_BUSYBOX=${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}
KST_LOCK_TIMEOUT=${KST_LOCK_TIMEOUT:-15}
KST_CLI_TIMEOUT=${KST_CLI_TIMEOUT:-3}
KST_START_TIMEOUT=${KST_START_TIMEOUT:-15}
KST_STOP_TIMEOUT=${KST_STOP_TIMEOUT:-3}
KST_STAGED_DIR=${KST_STAGED_DIR:-/data/adb/modules_update/kernelsu-tailscaled}
export BUNDLE_DIR MODDIR TS_DIR KST_SHELL KST_BUSYBOX
umask 077

MODE=native
TUN_NAME=tailscale0
LAN_MODE=auto
TAILSCALE_PORT=41641
WEB_LISTEN=127.0.0.1:8088
SOCKS_LISTEN=127.0.0.1:1055
CONTROL_PROXY=
DEVICE_HOSTNAME=
SUPERVISOR_INTERVAL=5
RESTART_BACKOFF_MAX=60
LOADED_CONFIG=
LOADED_CONFIG_TEXT=

ensure_dirs() {
  local dir
  for dir in "$TS_DIR" "$RUN_DIR" "$LOG_DIR" "$CONFIG_DIR"; do
    [ ! -L "$dir" ] || return 1
  done
  mkdir -p "$TS_DIR" "$RUN_DIR" "$LOG_DIR" "$CONFIG_DIR" || return 1
  chmod 0700 "$TS_DIR" "$RUN_DIR" "$LOG_DIR" "$CONFIG_DIR"
}

flock_command() {
  # Android mksh closes exec-created descriptors unless each external call keeps them.
  if [ -x "$KST_BUSYBOX" ]; then
    case "$2" in 8) "$KST_BUSYBOX" flock "$@" 8>&8 ;; 9) "$KST_BUSYBOX" flock "$@" 9>&9 ;; *) return 2 ;; esac
  else
    case "$2" in 8) flock "$@" 8>&8 ;; 9) flock "$@" 9>&9 ;; *) return 2 ;; esac
  fi
}

awk_command() {
  if [ -x "$KST_BUSYBOX" ]; then "$KST_BUSYBOX" awk "$@"; else command awk "$@"; fi
}

with_control_lock() (
  exec 8>&-
  ensure_dirs || exit 1
  local expected actual deadline
  expected=$(stat -Lc '%d:%i' "$RUN_DIR/control.lock" 2>/dev/null)
  actual=$(stat -Lc '%d:%i' /proc/self/fd/9 2>/dev/null 9>&9)
  if [ "${KST_LOCK_HELD:-}" = 1 ] && [ -n "$expected" ] && [ "$actual" = "$expected" ]; then
    "$@" 9>&9
    exit $?
  fi
  unset KST_LOCK_HELD
  exec 9>"$RUN_DIR/control.lock" || exit 1
  deadline=$(($(date +%s) + KST_LOCK_TIMEOUT))
  until flock_command -n 9; do
    if [ "$(date +%s)" -ge "$deadline" ]; then
      echo 'Runtime control lock timed out' >&2
      exit 75
    fi
    sleep 0.1
  done
  KST_LOCK_HELD=1
  export KST_LOCK_HELD
  "$@" 9>&9
)

bounded() (
  local seconds="$1"
  shift
  exec 9>&- 8>&-
  unset KST_LOCK_HELD
  if [ -x "$KST_BUSYBOX" ]; then exec "$KST_BUSYBOX" timeout -s KILL "$seconds" "$@"; fi
  exec timeout -s KILL "$seconds" "$@"
)

valid_number() {
  case "$1" in '' | *[!0-9]* | 0[0-9]*) return 1 ;; esac
  [ "${#1}" -le 6 ] && [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]
}

valid_loopback() {
  case "$1" in 127.0.0.1:*) valid_number "${1##*:}" 1 65535 ;; *) return 1 ;; esac
}

parse_config() {
  # Function-local values keep a failed reload from changing the live settings.
  # Every snapshot starts from defaults, including keys omitted by the file.
  local MODE=native TUN_NAME=tailscale0 TAILSCALE_PORT=41641
  local LAN_MODE=auto
  local WEB_LISTEN=127.0.0.1:8088 SOCKS_LISTEN=127.0.0.1:1055
  local CONTROL_PROXY='' DEVICE_HOSTNAME='' SUPERVISOR_INTERVAL=5 RESTART_BACKOFF_MAX=60
  local line key value
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in '' | \#*) continue ;; *=*) ;; *) CONFIG_ERROR='Malformed configuration line'; return 1 ;; esac
    key=${line%%=*}
    value=${line#*=}
    case "$key" in
      MODE) case "$value" in native | userspace) MODE=$value ;; *) CONFIG_ERROR='Invalid MODE'; return 1 ;; esac ;;
      LAN_MODE) case "$value" in auto | local | tailscale) LAN_MODE=$value ;; *) CONFIG_ERROR='Invalid LAN_MODE'; return 1 ;; esac ;;
      TUN_NAME) case "$value" in '' | *[!a-zA-Z0-9_.-]*) CONFIG_ERROR='Invalid TUN_NAME'; return 1 ;; esac
        [ "${#value}" -le 15 ] || { CONFIG_ERROR='TUN_NAME exceeds interface limit'; return 1; }; TUN_NAME=$value ;;
      TAILSCALE_PORT) valid_number "$value" 1 65535 || { CONFIG_ERROR='Invalid TAILSCALE_PORT'; return 1; }; TAILSCALE_PORT=$value ;;
      WEB_LISTEN) valid_loopback "$value" || { CONFIG_ERROR='Invalid loopback WEB_LISTEN'; return 1; }; WEB_LISTEN=$value ;;
      SOCKS_LISTEN) valid_loopback "$value" || { CONFIG_ERROR='Invalid loopback SOCKS_LISTEN'; return 1; }; SOCKS_LISTEN=$value ;;
      CONTROL_PROXY)
        case "$value" in '') ;; http://127.0.0.1:* | socks5://127.0.0.1:*)
          valid_loopback "${value#*://}" || { CONFIG_ERROR='Invalid loopback CONTROL_PROXY'; return 1; } ;;
          *) CONFIG_ERROR='Invalid loopback CONTROL_PROXY'; return 1 ;; esac
        CONTROL_PROXY=$value ;;
      DEVICE_HOSTNAME) case "$value" in *[!a-zA-Z0-9_.\ -]*) CONFIG_ERROR='Invalid DEVICE_HOSTNAME'; return 1 ;; esac
        [ "${#value}" -le 63 ] || { CONFIG_ERROR='DEVICE_HOSTNAME exceeds DNS label limit'; return 1; }; DEVICE_HOSTNAME=$value ;;
      SUPERVISOR_INTERVAL) valid_number "$value" 1 300 || { CONFIG_ERROR='Invalid SUPERVISOR_INTERVAL'; return 1; }; SUPERVISOR_INTERVAL=$value ;;
      RESTART_BACKOFF_MAX) valid_number "$value" 1 300 || { CONFIG_ERROR='Invalid RESTART_BACKOFF_MAX'; return 1; }; RESTART_BACKOFF_MAX=$value ;;
      *) CONFIG_ERROR='Unknown configuration key'; return 1 ;;
    esac
  done <<EOF
$1
EOF
  CONFIG_VALUES="$MODE
$TUN_NAME
$TAILSCALE_PORT
$WEB_LISTEN
$SOCKS_LISTEN
$CONTROL_PROXY
$DEVICE_HOSTNAME
$SUPERVISOR_INTERVAL
$RESTART_BACKOFF_MAX
$LAN_MODE"
}

load_config() {
  local config="$CONFIG_DIR/module.conf" line content=
  local override="$CONFIG_DIR/lan-mode" override_present=0 override_text='' override_lines=0 cache_text
  CONFIG_ERROR=
  if [ -L "$TS_DIR" ] || [ -L "$CONFIG_DIR" ] || [ -L "$CONFIG_DIR/module.conf" ] || [ -L "$override" ]; then
    LOADED_CONFIG=
    LOADED_CONFIG_TEXT=
    CONFIG_ERROR='Configuration path is a symlink'
    return 1
  fi
  [ -f "$config" ] || config="$BUNDLE_DIR/tailscale/config/module.conf"
  [ ! -L "$config" ] || {
    LOADED_CONFIG=
    LOADED_CONFIG_TEXT=
    CONFIG_ERROR='Configuration path is a symlink'
    return 1
  }
  [ -f "$config" ] || { CONFIG_ERROR='Configuration file is missing'; return 1; }
  # Compare the small files using shell builtins. Unchanged supervisor passes
  # need neither validation subprocesses nor another Android getprop call.
  while IFS= read -r line || [ -n "$line" ]; do
    content="$content$line
"
  done < "$config"
  if [ -e "$override" ]; then
    [ -f "$override" ] || {
      LOADED_CONFIG=
      LOADED_CONFIG_TEXT=
      CONFIG_ERROR='Invalid LAN_MODE override'
      return 1
    }
    override_present=1
    while IFS= read -r line || [ -n "$line" ]; do
      override_lines=$((override_lines + 1))
      [ "$override_lines" -eq 1 ] && override_text=$line
    done < "$override"
    [ "$override_lines" -eq 1 ] || {
      LOADED_CONFIG=
      LOADED_CONFIG_TEXT=
      CONFIG_ERROR='Invalid LAN_MODE override'
      return 1
    }
    case "$override_text" in
      auto | local | tailscale) ;;
      *)
        LOADED_CONFIG=
        LOADED_CONFIG_TEXT=
        CONFIG_ERROR='Invalid LAN_MODE override'
        return 1
        ;;
    esac
  fi
  if [ "$override_present" = 1 ]; then
    cache_text="$content#lan-mode:$override_text
"
  else
    cache_text="$content#lan-mode:
"
  fi
  [ "$LOADED_CONFIG" != "$config" ] || [ "$LOADED_CONFIG_TEXT" != "$cache_text" ] || return 0
  LOADED_CONFIG=
  LOADED_CONFIG_TEXT=
  parse_config "$content" || return 1
  {
    IFS= read -r MODE; IFS= read -r TUN_NAME; IFS= read -r TAILSCALE_PORT
    IFS= read -r WEB_LISTEN; IFS= read -r SOCKS_LISTEN; IFS= read -r CONTROL_PROXY
    IFS= read -r DEVICE_HOSTNAME; IFS= read -r SUPERVISOR_INTERVAL; IFS= read -r RESTART_BACKOFF_MAX
    IFS= read -r LAN_MODE
  } <<EOF
$CONFIG_VALUES
EOF
  unset CONFIG_VALUES
  [ "$override_present" = 0 ] || LAN_MODE=$override_text
  # Official Linux binaries otherwise mark sockets into main, which Android
  # commonly leaves without a default route. Let upstream discover and bind
  # the actual outbound interface rather than copying Android routes.
  if [ "$MODE" = native ] && is_android_runtime; then
    export TS_FORCE_LINUX_BIND_TO_DEVICE=true
  else
    unset TS_FORCE_LINUX_BIND_TO_DEVICE
  fi
  LOADED_CONFIG=$config
  LOADED_CONFIG_TEXT=$cache_text
  return 0
}

redact() { awk_command -f "$SCRIPT_DIR/log-filter.awk"; }

log() {
  local level="$1"
  shift
  mkdir -p "$LOG_DIR"
  printf '%s [%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$level" "$*" |
    awk_command -v destination="$LOG_DIR/supervisor.log" -f "$SCRIPT_DIR/log-filter.awk"
}

read_pid() {
  local pid
  [ -r "$1" ] || return 1
  IFS= read -r pid < "$1" || return 1
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  [ "$pid" -gt 1 ] || return 1
  printf '%s\n' "$pid"
}

read_process_starttime() {
  local stat rest state skip start
  PROCESS_STARTTIME=
  IFS= read -r stat < "/proc/$1/stat" 2>/dev/null || return 1
  # comm may contain spaces or parentheses; strip through the last closing ).
  rest=${stat##*) }
  [ "$rest" != "$stat" ] || return 1
  read -r state skip skip skip skip skip skip skip skip skip skip skip skip skip skip skip skip skip skip start skip <<EOF
$rest
EOF
  case "$state" in Z|X) return 1 ;; esac
  case "$start" in ''|*[!0-9]*) return 1 ;; esac
  PROCESS_STARTTIME=$start
}

process_starttime() { read_process_starttime "$1" && printf '%s\n' "$PROCESS_STARTTIME"; }

process_arguments() (
  # Toybox tr can spin on a read error when the process exits mid-read. Use
  # one bounded reader instead of an unbounded tr/grep pipeline. The reader
  # also drops the controller's locks before inspecting procfs.
  exec 9>&- 8>&-
  unset KST_LOCK_HELD
  KST_PROCESS_IDENTITY=$2
  KST_PROCESS_ARGUMENT=$3
  export KST_PROCESS_IDENTITY KST_PROCESS_ARGUMENT
  if [ -x "$KST_BUSYBOX" ]; then
    bounded 1 "$KST_BUSYBOX" awk -f "$SCRIPT_DIR/process-args.awk" "/proc/$1/cmdline"
  else
    bounded 1 awk -f "$SCRIPT_DIR/process-args.awk" "/proc/$1/cmdline"
  fi
)

pid_matches() {
  local pid="$1" expected="$2" required_arg="${3:-}" start="${4:-}" executable="${5:-}" current arguments
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  [ -r "/proc/$pid/cmdline" ] || return 1
  current=$(process_starttime "$pid") || return 1
  if [ -n "$start" ]; then [ "$current" = "$start" ] || return 1; fi
  if [ -n "$executable" ]; then [ "$(readlink "/proc/$pid/exe")" = "$executable" ] || return 1; fi
  arguments=$(process_arguments "$pid" "$expected" "$required_arg" 2>/dev/null) || return 1
  case "$arguments" in
    '1 1') ;;
    '0 1') [ "$(readlink "/proc/$pid/exe" 2>/dev/null)" = "$(readlink -f "$expected")" ] || return 1 ;;
    *) return 1 ;;
  esac
  # Do not accept a process that vanished or changed identity during the read.
  [ "$(process_starttime "$pid")" = "$current" ]
}

write_pid() {
  local pid_file="$1" pid="$2" expected="$3" required_arg="${4:-}" original_start="${5:-}" start executable count=0
  while ! pid_matches "$pid" "$expected" "$required_arg" "$original_start"; do
    [ "$count" -lt 20 ] || return 1
    sleep 0.05
    count=$((count + 1))
  done
  start=$(process_starttime "$pid")
  executable=$(readlink "/proc/$pid/exe")
  [ -n "$start" ] && [ -n "$executable" ] || return 1
  [ -z "$original_start" ] || [ "$start" = "$original_start" ] || return 1
  printf '%s\n' "$pid" "$start" "$executable" "$expected" "$required_arg" > "$pid_file.new"
  mv -f "$pid_file.new" "$pid_file"
}

owned_alive() {
  local file="$1" expected="$2" required="${3:-}" pid start executable identity recorded_arg
  [ -r "$file" ] || return 1
  {
    IFS= read -r pid && IFS= read -r start && IFS= read -r executable &&
      IFS= read -r identity && IFS= read -r recorded_arg
  } < "$file" || return 1
  case "$start" in '' | *[!0-9]*) return 1 ;; esac
  [ -n "$executable" ] && [ "$identity" = "$expected" ] && [ "$recorded_arg" = "$required" ] || return 1
  pid_matches "$pid" "$expected" "$required" "$start" "$executable"
}

cached_owned_alive() {
  # Read-only supervisor fast path. A changed record needs full validation;
  # unchanged records only need the kernel starttime/state check. Mutation
  # paths continue to call owned_alive/stop_owned, including exe/cmdline checks.
  local file="$1" expected="$2" required="$3" cached="$4" pid start executable identity recorded_arg
  OWNED_SNAPSHOT=
  [ -r "$file" ] || return 1
  {
    IFS= read -r pid && IFS= read -r start && IFS= read -r executable &&
      IFS= read -r identity && IFS= read -r recorded_arg
  } < "$file" || return 1
  case "$pid:$start" in *[!0-9:]*|:*|*:) return 1 ;; esac
  [ "$pid" -gt 1 ] && [ -n "$executable" ] && [ "$identity" = "$expected" ] && [ "$recorded_arg" = "$required" ] || return 1
  read_process_starttime "$pid" || return 1
  [ "$PROCESS_STARTTIME" = "$start" ] || return 1
  OWNED_SNAPSHOT="$pid:$start:$executable:$identity:$recorded_arg"
  if [ "$cached" != "$OWNED_SNAPSHOT" ]; then
    pid_matches "$pid" "$expected" "$required" "$start" "$executable" || { OWNED_SNAPSHOT=; return 1; }
  fi
}

record_process_gone() {
  local file="$1" pid recorded snapshot state current
  [ -e "$file" ] || return 0
  pid=$(read_pid "$file") || return 1
  [ -d "/proc/$pid" ] || return 0
  recorded=$(sed -n '2p' "$file")
  # A failed identity check is not proof of exit. Retain ambiguous live records.
  # shellcheck disable=SC2016
  snapshot=$(sed 's/^.*) //' "/proc/$pid/stat" 2>/dev/null | awk_command '{print $1, $20}')
  state=${snapshot%% *}
  current=${snapshot#* }
  case "$state" in Z | X) return 0 ;; esac
  case "$recorded" in '' | *[!0-9]*) return 1 ;; esac
  case "$current" in '' | *[!0-9]*) return 1 ;; esac
  [ "$current" != "$recorded" ]
}

stop_owned() {
  local file="$1" expected="$2" required="${3:-}" pid deadline count=0 name
  name=${file##*/}
  cancel_pending_background "${name%.pid}" || return 1
  if owned_alive "$file" "$expected" "$required"; then
    pid=$(read_pid "$file")
    kill -TERM "$pid" 2>/dev/null || true
    deadline=$(($(date +%s) + KST_STOP_TIMEOUT))
    while owned_alive "$file" "$expected" "$required" && [ "$(date +%s)" -lt "$deadline" ]; do sleep 0.1; done
    if owned_alive "$file" "$expected" "$required"; then
      kill -KILL "$pid" 2>/dev/null || true
      while owned_alive "$file" "$expected" "$required" && [ "$count" -lt 10 ]; do
        sleep 0.05
        count=$((count + 1))
      done
      if owned_alive "$file" "$expected" "$required"; then
        log ERROR 'Owned process survived bounded stop; ownership record retained'
        return 1
      fi
    fi
  fi
  if ! record_process_gone "$file"; then
    log ERROR "Process identity unresolved; retained ${file##*/} and blocked replacement"
    return 1
  fi
  rm -f "$file"
}

boot_id() {
  local id
  IFS= read -r id 2>/dev/null < /proc/sys/kernel/random/boot_id || return 1
  case "$id" in *[!0-9a-f-]*) return 1 ;; esac
  [ "${#id}" = 36 ] && printf '%s\n' "$id"
}

pending_identity() {
  local handoff="$1" pid="$2" start="$3" name="${1##*/}"
  pid_matches "$pid" "$LAUNCH_SCRIPT" "$handoff" "$start" && return 0
  [ -f "$handoff/accepted" ] || return 1
  # After exec, only accept the specific component and this runtime's argument.
  case "${name%%.launch.*}" in
    supervisor) pid_matches "$pid" "$SUPERVISOR_SCRIPT" "$handoff" "$start" ;;
    tailscaled) pid_matches "$pid" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" "$start" ;;
    web) pid_matches "$pid" "$TAILSCALE_BIN" "--socket=$SOCKET_FILE" "$start" ;;
    tunnel) pid_matches "$pid" "$TUNNEL_BIN" "$RUN_DIR/hev-socks5-tunnel.yaml" "$start" ;;
    tailscaled-log|web-log|tunnel-log)
      pid_matches "$pid" "$SCRIPT_DIR/log-filter.awk" "destination=$LOG_DIR/${name%%-log.launch.*}.log" "$start" ;;
    *) return 1 ;;
  esac
}

cancel_background() {
  local handoff="$1" pid start boot current count=0
  [ -d "$handoff" ] || return 0
  [ ! -L "$handoff" ] || return 1
  # Revocation also covers a setsid wrapper that has not reached the launcher.
  : > "$handoff/cancelled" || return 1
  if ! { IFS= read -r pid && IFS= read -r start && IFS= read -r boot; } 2>/dev/null < "$handoff/owner"; then
    # Once accepted, the child may have entered exec and lost sight of cancelled.
    [ ! -e "$handoff/accepted" ] || return 1
    if [ ! -e "$handoff/owner" ] || record_process_gone "$handoff/owner"; then
      rm -rf "$handoff"; return $?
    fi
    return 1
  fi
  case "$pid:$start" in *[!0-9:]*|:*|*:|*:*:*) return 1 ;; esac
  [ "$pid" -gt 1 ] || return 1
  # Some Android policies hide boot_id. A confirmed exit still permits cleanup,
  # but never signal a live owner unless both boot and process identity match.
  if record_process_gone "$handoff/owner"; then rm -rf "$handoff"; return $?; fi
  # run/ survives a reboot; PID and starttime alone can repeat across boots.
  current=$(boot_id) || current=unavailable
  case "$boot" in *[!0-9a-f-]*) return 1 ;; esac
  [ "${#boot}" = 36 ] && [ "$current" != unavailable ] || return 1
  if [ "$boot" != "$current" ]; then rm -rf "$handoff"; return $?; fi
  while read_process_starttime "$pid" && [ "$PROCESS_STARTTIME" = "$start" ]; do
    pending_identity "$handoff" "$pid" "$start" || break
    if [ "$count" -ge 10 ]; then
      log ERROR 'Cancelled background process is still alive; retained launch ownership'
      return 1
    fi
    kill -KILL "$pid" 2>/dev/null || true
    sleep 0.05
    count=$((count + 1))
  done
  if ! record_process_gone "$handoff/owner"; then
    log ERROR 'Cancelled background identity is unresolved; retained launch ownership'
    return 1
  fi
  rm -rf "$handoff"
}

cancel_pending_background() {
  local handoff
  for handoff in "$RUN_DIR/$1.launch."*; do
    [ -d "$handoff" ] || continue
    cancel_background "$handoff" || return 1
  done
}

spawn_background() {
  local name="$1" mode="$2" stream="$3" handoff deadline pid start
  shift 3
  LAUNCHED_HANDOFF=
  cancel_pending_background "$name" || return 1
  handoff=$(mktemp -d "$RUN_DIR/$name.launch.XXXXXX") || return 1
  (exec 9>&- 8>&-; unset KST_LOCK_HELD; trap '' HUP
    # KernelSU removes its working directory after install. Android mksh
    # still needs a writable TMPDIR for the supervisor's /proc/stat reads.
    cd "$TS_DIR" || exit 1
    export TMPDIR="$RUN_DIR"
    exec "$KST_SHELL" "$LAUNCH_SCRIPT" "$name" "$mode" "$stream" "$handoff" "$@"
  ) </dev/null >/dev/null 2>&1 &
  # setsid may fork when its caller is a process-group leader. The launcher
  # reports its final PID instead of assuming that $! still owns the command.
  deadline=$(($(date +%s) + KST_START_TIMEOUT))
  while [ ! -f "$handoff/ready" ]; do
    if [ "$(date +%s)" -ge "$deadline" ]; then
      cancel_background "$handoff"
      log ERROR "Background launcher timed out: $name"
      return 1
    fi
    sleep 0.05
  done
  if ! { IFS= read -r pid && IFS= read -r start; } < "$handoff/owner" ||
    ! pid_matches "$pid" "$LAUNCH_SCRIPT" "$handoff" "$start"; then
    cancel_background "$handoff"
    return 1
  fi
  # The final PID is now owned even if opening a FIFO or exec later stalls.
  if ! : > "$handoff/accepted"; then
    cancel_background "$handoff"
    return 1
  fi
  LAUNCHED_HANDOFF=$handoff
}

record_background() {
  local handoff="$1" record="$2" identity="$3" required="${4:-}" pid start arguments count=0
  { IFS= read -r pid && IFS= read -r start; } < "$handoff/owner" || return 1
  # The launcher's argv includes the eventual command. Do not record its shell
  # executable as the daemon's identity before exec (or while opening a FIFO).
  while [ "$count" -lt 20 ]; do
    if [ "$record" = "$SUPERVISOR_PID" ] && [ ! -f "$handoff/locked" ]; then
      read_process_starttime "$pid" && [ "$PROCESS_STARTTIME" = "$start" ] || break
      sleep 0.05
      count=$((count + 1))
      continue
    fi
    arguments=$(process_arguments "$pid" "$LAUNCH_SCRIPT" "$handoff" 2>/dev/null) || break
    if [ "$arguments" != '1 1' ]; then
      if write_pid "$record" "$pid" "$identity" "$required" "$start"; then
        rm -rf "$handoff"
        return 0
      fi
      break
    fi
    sleep 0.05
    count=$((count + 1))
  done
  cancel_background "$handoff"
  return 1
}

launch_logged() {
  local name="$1" record="$2" identity="$3" required="$4" fifo logger_handoff child_handoff
  shift 4
  fifo="$RUN_DIR/$name.fifo"
  stop_owned "$record" "$identity" "$required" || return 1
  stop_owned "$RUN_DIR/$name-log.pid" "$SCRIPT_DIR/log-filter.awk" || return 1
  rm -f "$fifo"
  mkfifo -m 0600 "$fifo" || return 1
  if [ -x "$KST_BUSYBOX" ]; then
    spawn_background "$name-log" input "$fifo" "$KST_BUSYBOX" awk -v destination="$LOG_DIR/$name.log" -f "$SCRIPT_DIR/log-filter.awk" || return 1
  else
    spawn_background "$name-log" input "$fifo" awk -v destination="$LOG_DIR/$name.log" -f "$SCRIPT_DIR/log-filter.awk" || return 1
  fi
  logger_handoff=$LAUNCHED_HANDOFF
  if ! spawn_background "$name" output "$fifo" "$@"; then
    cancel_background "$logger_handoff" && rm -f "$fifo"
    return 1
  fi
  child_handoff=$LAUNCHED_HANDOFF
  if ! record_background "$child_handoff" "$record" "$identity" "$required" ||
    ! record_background "$logger_handoff" "$RUN_DIR/$name-log.pid" "$SCRIPT_DIR/log-filter.awk"; then
    cancel_background "$child_handoff"
    cancel_background "$logger_handoff"
    stop_owned "$record" "$identity" "$required"
    stop_logger "$name"
    return 1
  fi
}

stop_logger() {
  stop_owned "$RUN_DIR/$1-log.pid" "$SCRIPT_DIR/log-filter.awk" || return 1
  rm -f "$RUN_DIR/$1.fifo"
}

json_read() { awk_command -v action="$1" -f "$SCRIPT_DIR/json.awk"; }

json_escape() {
  # shellcheck disable=SC2016
  printf '%s' "$1" | awk_command 'BEGIN {ORS=""} {if (NR>1) printf "\\n"; gsub(/\\/,"\\\\"); gsub(/"/,"\\\""); gsub(/\t/,"\\t"); gsub(/\r/,"\\r"); printf "%s",$0}'
}

cli_json() (
  local action="$1" file
  shift
  ensure_dirs || exit 1
  file=$(mktemp "$RUN_DIR/query.XXXXXX") || exit 1
  trap 'rm -f "$file"' EXIT HUP INT TERM
  # Raw replies have a disk cap and timeout. Raw prefs never leave this scope.
  (ulimit -f 1024; bounded "$KST_CLI_TIMEOUT" "$TAILSCALE_BIN" --socket="$SOCKET_FILE" "$@" > "$file" 2>/dev/null) || exit 1
  [ "$(wc -c < "$file")" -le 524288 ] || exit 1
  json_read "$action" < "$file"
)

socket_ready() { [ -S "$SOCKET_FILE" ] && cli_json backend status --json >/dev/null 2>&1; }

tcp_ready() {
  local host="${1%:*}" port="${1##*:}"
  if [ -x "$KST_BUSYBOX" ]; then
    bounded 1 "$KST_BUSYBOX" nc -z -w 1 "$host" "$port" </dev/null >/dev/null 2>&1
  else
    bounded 1 nc -z -w 1 "$host" "$port" </dev/null >/dev/null 2>&1
  fi
}

module_disabled() { [ -f "$MODDIR/disable" ] || [ -f "$MODDIR/remove" ]; }
daemon_running() { owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE"; }
supervisor_health() { owned_alive "$SUPERVISOR_PID" "$SUPERVISOR_SCRIPT"; }
web_running() { owned_alive "$WEB_PID" "$TAILSCALE_BIN" "--socket=$SOCKET_FILE"; }

set_lifecycle() {
  printf '%s\n' "$1" > "$RUN_DIR/lifecycle.new"
  mv -f "$RUN_DIR/lifecycle.new" "$RUN_DIR/lifecycle"
}

diagnostic() {
  [ -z "${DIAGNOSTICS:-}" ] || DIAGNOSTICS="$DIAGNOSTICS,"
  DIAGNOSTICS="$DIAGNOSTICS{\"code\":\"$1\",\"severity\":\"$2\",\"message\":\"$(json_escape "$3")\"}"
}

is_android_runtime() {
  local sdk
  sdk=$(bounded 1 getprop ro.build.version.sdk 2>/dev/null) || return 1
  case "$sdk" in '' | *[!0-9]*) return 1 ;; esac
}

android_login_diagnostics() {
  local status="$1" backend
  [ "$MODE" = native ] || return 0
  is_android_runtime || return 0
  backend=$(printf '%s' "$status" | json_read backend) || return 0
  case "$backend" in NeedsLogin | NeedsMachineAuth) ;; *) return 0 ;; esac

  if [ -f "$LOG_DIR/tailscaled.log" ] && tail -c 32768 "$LOG_DIR/tailscaled.log" 2>/dev/null |
      grep -F 'on [::1]:53' >/dev/null 2>&1; then
    diagnostic android-resolver-unavailable error 'Android DNS resolution is unavailable; verify the bundled engine and dnsproxyd access'
  fi
  # Native Android sockets use SO_BINDTODEVICE, not the bypass mark. Testing
  # the unused marked path here would diagnose a route the daemon never uses.
}

native_health() {
  local status="$1" backend addresses own_ips address peers peer route deadline
  DATA_PLANE=unknown
  backend=$(printf '%s' "$status" | json_read backend) || return 1
  case "$backend" in
    NeedsLogin | NeedsMachineAuth | NoState | Starting | Stopped)
      diagnostic login-required info "Backend state: $backend"; return 1 ;;
    Running) ;;
    *) diagnostic backend-unknown warning 'Backend state is not recognized'; return 1 ;;
  esac
  DATA_PLANE=stopped
  if ! bounded 1 ip link show dev "$TUN_NAME" >/dev/null 2>&1; then
    diagnostic native-interface-missing error 'Native Tailscale interface is missing'; return 1
  fi
  addresses=$(bounded 1 ip -o address show dev "$TUN_NAME" 2>/dev/null) || {
    DATA_PLANE=unknown; diagnostic native-address-query warning 'Native address query failed'; return 1;
  }
  own_ips=$(printf '%s' "$status" | json_read ips)
  [ -n "$own_ips" ] || { diagnostic native-address-missing error 'Backend has no assigned Tailscale address'; return 1; }
  for address in $own_ips; do
    case "$address" in *[!0-9a-fA-F:.]*) return 1 ;; esac
    # shellcheck disable=SC2016
    printf '%s\n' "$addresses" | awk_command -v expected="$address" '{for(i=1;i<=NF;i++) if(index($i,expected "/")==1) found=1} END {exit !found}' || {
      diagnostic native-address-missing error 'An assigned Tailscale address is missing from the native interface'; return 1;
    }
  done
  peers=$(printf '%s' "$status" | json_read peer-ips)
  deadline=$(($(date +%s) + KST_CLI_TIMEOUT))
  for peer in $peers; do
    case "$peer" in *[!0-9a-fA-F:.]* | '') continue ;; esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      DATA_PLANE=unknown; diagnostic native-route-timeout warning 'Peer route inspection exceeded its time budget'; return 1
    fi
    route=$(bounded 1 ip route get "$peer" 2>/dev/null) || route=
    # shellcheck disable=SC2016
    printf '%s\n' "$route" | awk_command -v dev="$TUN_NAME" '{for(i=1;i<NF;i++) if($i=="dev" && $(i+1)==dev) found=1} END {exit !found}' || {
      diagnostic native-route-missing error 'A peer route does not resolve to the native Tailscale interface'; return 1;
    }
  done
  DATA_PLANE=running
}

data_plane_health() {
  if [ "$MODE" = native ]; then native_health "$1"; return $?; fi
  DATA_PLANE=stopped
  if owned_alive "$TUNNEL_PID" "$TUNNEL_BIN" && bounded 1 ip link show dev "$TUN_NAME" >/dev/null 2>&1 && tcp_ready "$SOCKS_LISTEN"; then
    DATA_PLANE=running; return 0
  fi
  diagnostic userspace-not-ready warning 'Explicit userspace helper is not ready'
  return 1
}
