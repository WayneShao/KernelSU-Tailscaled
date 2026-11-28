#!/system/bin/sh
# shellcheck disable=SC3043
# Called by a separate launcher shell: $$ must be the process being moved,
# not the unchanged $$ of an asynchronous shell function/subshell.

app_cgroup_path() {
  case "$1" in
    */uid_0|*/uid_0/*) return 1 ;;
    */uid_*|*/pid_*|/apps/*) return 0 ;;
    *) return 1 ;;
  esac
}

cgroup_mounts() {
  # shellcheck disable=SC2016
  awk_command '
    { for (i=7; i<=NF; i++) if ($i == "-") {
        if ($(i+1) == "cgroup" || $(i+1) == "cgroup2")
          print $(i+1) "|" $4 "|" $5 "|" $(i+3)
        break
    }}' "$1"
}

cgroup_write_pid() {
  [ -e "$1" ] || return 1
  # A redirection error must not terminate the launcher shell. Never create
  # missing files or modify permissions/controller configuration.
  (printf '%s\n' "$2" > "$1") 2>/dev/null
}

escape_app_cgroups() {
  local pid="$1" proc_root="${2:-/proc}" memberships mounts
  local hierarchy controllers group kind root mount options controller matches target moved
  memberships=$(cat "$proc_root/$pid/cgroup" 2>/dev/null) || {
    log WARN "Cannot inspect cgroups for PID $pid; continuing startup"
    return 0
  }
  mounts=$(cgroup_mounts "$proc_root/$pid/mountinfo" 2>/dev/null) || {
    log WARN "Cannot inspect cgroup mounts for PID $pid; continuing startup"
    return 0
  }
  while IFS=: read -r hierarchy controllers group; do
    app_cgroup_path "$group" || continue
    moved=0
    while IFS='|' read -r kind root mount options; do
      matches=0
      if [ "$hierarchy" = 0 ] && [ "$kind" = cgroup2 ]; then
        matches=1
      elif [ -n "$controllers" ] && [ "$kind" = cgroup ]; then
        # Both membership and superblock options may list several controllers.
        for controller in $(printf '%s' "$controllers" | tr ',' ' '); do
          case ",$options," in *,"$controller",*) matches=1 ;; esac
        done
      fi
      [ "$matches" = 1 ] || continue
      # A bind mount of an App subtree does not expose a safe destination.
      [ "$root" = / ] || continue
      case "$mount" in *\\*) continue ;; esac # escaped mount paths are not guessed
      target="$mount/cgroup.procs"
      if cgroup_write_pid "$target" "$pid"; then
        moved=1
      elif [ "$kind" = cgroup ] && cgroup_write_pid "$mount/tasks" "$pid"; then
        # The launcher has a single thread; v1 tasks is sufficient before exec.
        target="$mount/tasks"
        moved=1
      elif [ "$kind" = cgroup ] && [ "$controllers" = memory ] &&
        cgroup_write_pid "$mount/apps/cgroup.procs" "$pid"; then
        # Android per-App memcg may only permit joining the shared apps parent.
        target="$mount/apps/cgroup.procs"
        moved=1
      else
        log WARN "Cgroup move failed for PID $pid: $group -> $mount; continuing startup"
      fi
      if [ "$moved" = 1 ]; then
        log INFO "Cgroup move accepted for PID $pid: $group -> $target"
        break
      fi
    done <<EOF
$mounts
EOF
    [ "$moved" = 1 ] || log WARN "No usable system cgroup for PID $pid: $group; continuing startup"
  done <<EOF
$memberships
EOF
  # Successful writes are not enough: inspect membership again after migration.
  memberships=$(cat "$proc_root/$pid/cgroup" 2>/dev/null) || {
    log WARN "Cannot verify cgroups for PID $pid; continuing startup"
    return 0
  }
  while IFS=: read -r hierarchy controllers group; do
    if app_cgroup_path "$group"; then
      log WARN "PID $pid remains in App cgroup: $hierarchy:$controllers:$group"
    fi
  done <<EOF
$memberships
EOF
  return 0
}

log_process_context() {
  local name="$1" pid="$2" groups session
  groups=$(tr '\n' ';' < "/proc/$pid/cgroup" 2>/dev/null)
  # After comm, fields 3 and 4 are process-group ID and session ID.
  # shellcheck disable=SC2016
  session=$(sed 's/^.*) //' "/proc/$pid/stat" 2>/dev/null | awk_command '{print "pgid=" $3 " sid=" $4}')
  log INFO "Launch $name pid=$pid $session cgroups=$groups"
}
