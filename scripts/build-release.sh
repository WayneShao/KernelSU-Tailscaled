#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
for argument in "$@"; do
  case "$argument" in
    -h|--help) exec python3 "$SCRIPT_DIR/build_release.py" "$@" ;;
  esac
done
python3 "$SCRIPT_DIR/binary_dependencies.py" "$@"
exec python3 "$SCRIPT_DIR/build_release.py" "$@"
