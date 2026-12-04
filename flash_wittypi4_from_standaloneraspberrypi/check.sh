#!/bin/bash
# Read-only link test: reads the MCU signature and fuses, then names the image the board runs
# (variant and firmware revision, if it is a released one). Never writes to the chip.
# With --standard/--mini/--l3v7 it also verifies the chip's flash against that variant's HEX;
# exit status 3 then means the board was read fine but does not hold that HEX (it needs flashing).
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
# One avrdude session: link test, raw reads of the flash (to name the image) and of the three
# fuse bytes, optionally the verify. avrdude prints its own fuse readout only in a session that
# writes, so this read-only session reads the fuses itself.
ops=(-U "flash:r:$BOARD_FLASH:r")
for fuse in lfuse hfuse efuse; do ops+=(-U "$fuse:r:$WORK_DIR/$fuse:r"); done
[ -z "$variant" ] || ops+=(-U "flash:v:$hex:i")
status=0
run_avrdude "${ops[@]}" || status=$?
fuses_read=0
if [ -s "$WORK_DIR/lfuse" ] && [ -s "$WORK_DIR/hfuse" ] && [ -s "$WORK_DIR/efuse" ]; then
  echo "fuses   : E:$(hex_byte "$WORK_DIR/efuse") H:$(hex_byte "$WORK_DIR/hfuse") L:$(hex_byte "$WORK_DIR/lfuse")"
  fuses_read=1
fi
# Name the image even when the verify failed: that is when it says what the board runs instead.
if [ "$status" -eq 0 ] || [ -f "$BOARD_FLASH" ]; then
  identify_board
  echo "board   : $board_text"
fi
# Flash and fuses were read, so only the verify failed: tell that apart from a dead link (status 1).
if [ "$status" -ne 0 ] && [ -n "$variant" ] && [ "$fuses_read" -eq 1 ] && [ -f "$BOARD_FLASH" ]; then
  exit 3
fi
exit "$status"
