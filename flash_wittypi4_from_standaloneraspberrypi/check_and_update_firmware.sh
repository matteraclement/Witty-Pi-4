#!/bin/bash
# One-click update of the connected board: check it, flash the variant's HEX from a release
# bundle, verify the result. Nothing is asked. A board that already holds the bundle's image is
# left alone, and the guards of flash.sh become refusals: the board must hold a released image
# of the variant you name, unless --force. The chip erase resets the board's settings and its
# RTC offset (register 37): record them first (see README.md).
set -euo pipefail
. "$(dirname "$0")/lib.sh"

usage() {
  echo "usage: check_and_update_firmware.sh [--force] --standard|--mini|--l3v7 [release-dir]" >&2
  echo "  no prompts: check the board, flash the newest bundle in ../release (or release-dir), verify" >&2
  echo "  skipped if the board already holds that image; refused if it holds another variant's image," >&2
  echo "  or an unrecognized or blank one, unless --force" >&2
  echo "  the chip erase resets the settings and the RTC offset (register 37): record them first" >&2
  exit 2
}

force=()
variant=
release=
for arg in "$@"; do
  case $arg in
    --force) force=(--force) ;;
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

# Verifies the bundle offline, before the board is touched; sets name, revision, software, product_id.
load_bundle "$release" "$variant"

step() {
  printf '\n==> %s\n' "$*"
}

step "check: $variant board against $name"
status=0
"$FLASH_DIR/check.sh" "--$variant" "$release" || status=$?
case $status in
  0)
    printf '\nUp to date: the board already holds %s (firmware revision %s, software %s). Nothing was flashed.\n' \
      "$name" "$revision" "$software"
    exit 0
    ;;
  3) ;; # read fine, but it does not hold this image: flash it
  *) die "cannot check the board (see above); nothing was changed" ;;
esac

step "flash: $variant from $name"
"$FLASH_DIR/flash.sh" -y "${force[@]}" "$release" "$variant" ||
  die "flashing stopped (see above). If avrdude had already printed 'erasing chip', the board may be blank or partly written: run this script again"

step "verify: flash against the bundle's HEX"
"$FLASH_DIR/check.sh" "--$variant" "$release" ||
  die "the board does not hold $name after flashing (see above); do not use it until this passes"

printf '\nDone: the %s board now runs %s (firmware revision %s, software %s), verified against the bundle HEX.\n' \
  "$variant" "$name" "$revision" "$software"
printf 'The chip erase reset its settings and the RTC offset (register 37): restore them on the host Pi.\n'
printf 'The host Pi needs Witty Pi software %s; then expect i2cget -y 1 0x08 0 = %s.\n' "$software" "$product_id"
