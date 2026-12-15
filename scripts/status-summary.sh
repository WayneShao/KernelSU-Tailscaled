#!/system/bin/sh

MODDIR=${MODDIR:-/data/adb/modules/kernelsu-tailscaled}
TS_DIR=${TS_DIR:-/data/adb/kernelsu-tailscaled}
KST_STAGED_DIR=${KST_STAGED_DIR:-/data/adb/modules_update/kernelsu-tailscaled}
BUNDLE_DIR=$(cd "${BUNDLE_DIR:-$TS_DIR/current}" && pwd -P) || exit 0
. "$BUNDLE_DIR/scripts/bundle-lib.sh"
live=$MODDIR/module.prop
canonical=$BUNDLE_DIR/module.prop
manifest=$BUNDLE_DIR/bundle.sha256

regular() { [ -f "$1" ] && [ ! -L "$1" ]; }

# Read the identity in one pass. A truncated file can still contain a valid
# description, so it must never be the template for the next refresh.
identity() {
  kst_awk -F= '
    /^(id|name|author|version|versionCode)=/ {
      value=substr($0, length($1)+2)
      if (++seen[$1] > 1 || value == "" || value ~ /^[[:space:]]|[[:space:]]$/ || tolower(value) == "unknown") bad=1
      field[$1]=value
    }
    END {
      if (bad || field["id"] != "kernelsu-tailscaled" || !seen["name"] || !seen["author"] ||
          !seen["version"] || field["versionCode"] !~ /^[1-9][0-9]*$/) exit 1
      print field["versionCode"], field["version"]
    }
  ' "$1"
}

# The immutable generation was verified at install time. Check just its
# manifest and module.prop here, without hashing both engines on each refresh.
[ "$BUNDLE_DIR" = "$(kst_current)" ] || exit 0
regular "$canonical" && regular "$manifest" || exit 0
release=$(identity "$canonical") || exit 0
digest=$(sha256sum "$manifest") || exit 0
[ "${BUNDLE_DIR##*/}" = "${release%% *}-${digest%% *}" ] || exit 0
digest=$(sha256sum "$canonical") || exit 0
grep -Fqx "${digest%% *}  module.prop" "$manifest" || exit 0

matching_hooks() {
  for hook in control.sh action.sh service.sh uninstall.sh; do
    regular "$MODDIR/$hook" && cmp -s "$MODDIR/$hook" "$BUNDLE_DIR/$hook" || return 1
  done
}

publication_mode() {
  [ -d "$MODDIR" ] && [ ! -L "$MODDIR" ] && [ ! -L "$live" ] && [ ! -e "$MODDIR/remove" ] || return 1
  [ ! -L "$MODDIR/bundle.sha256" ] && [ ! -L "$MODDIR/update" ] && [ ! -L "$KST_STAGED_DIR" ] || return 1
  mode=dynamic
  if [ -e "$MODDIR/bundle.sha256" ]; then
    # A full manager bundle covers module.prop with its own checksum.
    regular "$MODDIR/bundle.sha256" && cmp -s "$manifest" "$MODDIR/bundle.sha256" || return 1
    mode=static
  fi
  if [ -e "$MODDIR/update" ] || [ -e "$KST_STAGED_DIR" ]; then
    # hot-finalize needs the active versionCode. Only repair a broken copy
    # after the staged release and manager hooks agree with the running one.
    [ -z "$active" ] && regular "$KST_STAGED_DIR/bundle.sha256" && regular "$KST_STAGED_DIR/module.prop" || return 1
    cmp -s "$manifest" "$KST_STAGED_DIR/bundle.sha256" && cmp -s "$canonical" "$KST_STAGED_DIR/module.prop" || return 1
    matching_hooks || return 1
    mode=static
  fi
  printf '%s\n' "$mode"
}

live_digest() {
  if [ -e "$live" ]; then regular "$live" && sha256sum "$live"
  else matching_hooks && printf 'missing\n'; fi
}

before=$(live_digest) || exit 0
active=''
if [ "$before" != missing ]; then active=$(identity "$live") || active=''; fi
[ -z "$active" ] || [ "$active" = "$release" ] || exit 0
mode=$(publication_mode) || exit 0

sanitize() {
  printf '%s' "$1" | tr '\r\n|' '   ' | cut -c 1-48
}

query_ip() (
  exec 9>&- 8>&-
  unset KST_LOCK_HELD
  set -- -s KILL "${KST_CLI_TIMEOUT:-3}" "$cli" --socket="$TS_DIR/run/tailscaled.sock" ip -4
  if [ -x "${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}" ]; then
    exec "${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}" timeout "$@"
  fi
  exec timeout "$@"
)

summary() {
  ENGINE_DIR=$BUNDLE_DIR
  if [ -f "$BUNDLE_DIR/tailscale/scripts/engine-lib.sh" ]; then
    . "$BUNDLE_DIR/tailscale/scripts/engine-lib.sh"
    engine_select || return 1
  fi
  version=$(sed -n '1p' "$ENGINE_DIR/engine-version" 2>/dev/null)
  lifecycle=$(sed -n '1p' "$TS_DIR/run/lifecycle" 2>/dev/null)
  case "$lifecycle" in
    running) state='service is running' ;;
    stopped|disabled) state='service is stopped' ;;
    degraded) state='service degraded' ;;
    failed) state='service failed' ;;
    *) state="service ${lifecycle:-unknown}" ;;
  esac
  ip='not ready'
  cli="$ENGINE_DIR/bin/tailscale"
  if [ -x "$cli" ] && [ -S "$TS_DIR/run/tailscaled.sock" ] && candidate=$(query_ip 2>/dev/null); then
    candidate=${candidate%%'
'*}
    case "$candidate" in *[!0-9.]*) ;; [0-9]*.[0-9]*.[0-9]*.[0-9]*) ip=$candidate ;; esac
  fi
  ui='UI unavailable'
  [ -S "$TS_DIR/run/tailscaled.sock" ] && ui='UI ready'
  description=" | $(sanitize "$state")] Tailscale($(sanitize "$version")) | $(sanitize "$ip") | $ui"
  stamp=$(date '+%H:%M') || return 1
  # Only reuse the clock when the payload matches. The entire file is still
  # rendered from the verified release and compared, including its identity.
  set -- "$canonical"
  if [ -n "$active" ]; then set -- "$live" "$canonical"; fi
  export description stamp
  kst_awk '
    BEGIN { stamp=ENVIRON["stamp"]; body=ENVIRON["description"] }
    FILENAME != ARGV[ARGC-1] {
      if (/^description=\[[0-2][0-9]:[0-5][0-9] / && substr($0,19)==body) stamp=substr($0,14,5)
      next
    }
    /^description=/ { print "description=[" stamp body; next }
    { print }
  ' "$@"
}

if [ "$mode" = static ] || ! content=$(summary); then
  # A broken engine selection must not prevent repairing a missing identity.
  [ "$mode" = static ] || [ -z "$active" ] || exit 0
  content=$(cat "$canonical") || exit 0
fi
if [ "$before" != missing ] && printf '%s\n' "$content" | cmp -s - "$live"; then exit 0; fi
temporary=$(mktemp "$MODDIR/.module.prop.XXXXXX") || exit 0
trap 'rm -f "$temporary"' EXIT
trap 'exit 0' HUP INT TERM
printf '%s\n' "$content" > "$temporary" || exit 0
[ "$(identity "$temporary")" = "$release" ] || exit 0
chmod 0644 "$temporary" || exit 0
# An upgrade may have run while we were querying the daemon.
[ "$(publication_mode)" = "$mode" ] && [ "$(live_digest)" = "$before" ] && [ "$(kst_current)" = "$BUNDLE_DIR" ] || exit 0
mv -f "$temporary" "$live" || exit 0
trap - EXIT HUP INT TERM
