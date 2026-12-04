#!/bin/bash
# Short form of flash.sh: flash the newest bundle in ../release to the board variant you name.
set -euo pipefail
. "$(dirname "$0")/lib.sh"

usage() {
  echo "usage: updatefirmware.sh [-y] [--force] --standard|--mini|--l3v7 [release-dir]" >&2
  echo "  the board variant is required (there is no default); no release-dir = newest bundle in ../release" >&2
  echo "  -y / --force: see flash.sh" >&2
  exit 2
}

flags=()
variant=
release=
for arg in "$@"; do
  case $arg in
    -y) flags+=(-y) ;;
    --force) flags+=(--force) ;;
    --standard | --mini | --l3v7)
      [ -z "$variant" ] || usage
      variant=${arg#--}
      ;;
    -*) usage ;;
    *)
      [ -z "$release" ] || usage
      release=$arg
      ;;
  esac
done
[ -n "$variant" ] || usage

[ -n "$release" ] || release=$(newest_bundle)

exec "$FLASH_DIR/flash.sh" "${flags[@]}" "$release" "$variant"
