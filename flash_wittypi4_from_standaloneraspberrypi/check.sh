#!/bin/bash
# Read-only link test: reads the MCU signature and fuses, then names the image the board runs
# (variant and firmware revision, if it is a released one). Never writes to the chip.
# With --standard/--mini/--l3v7 it also verifies the chip's flash against that variant's HEX.
set -euo pipefail
. "$(dirname "$0")/lib.sh"

usage() {
  echo "usage: check.sh [--standard|--mini|--l3v7 [release-dir]]" >&2
  echo "  no flag = link test and image name; a flag also compares the flash with the newest bundle's HEX" >&2
  exit 2
}

variant=
release=
for arg in "$@"; do
  case $arg in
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
[ -z "$release" ] || [ -n "$variant" ] || usage

if [ -n "$variant" ]; then
  [ -n "$release" ] || release=$(newest_bundle)
  load_bundle "$release" "$variant"
  echo "release : $name (software $software, firmware revision $revision)"
  echo "variant : $variant (product ID $product_id)"
  echo "image   : $hex"
fi

select_avrdude
build_conf
# One avrdude session: link test, a raw flash read to name the image, optionally the verify.
ops=(-U "flash:r:$BOARD_FLASH:r")
[ -z "$variant" ] || ops+=(-U "flash:v:$hex:i")
status=0
run_avrdude "${ops[@]}" || status=$?
# Name the image even when the verify failed: that is when it says what the board runs instead.
if [ "$status" -eq 0 ] || [ -s "$BOARD_FLASH" ]; then
  identify_board
  echo "board   : $board_text"
fi
exit "$status"
