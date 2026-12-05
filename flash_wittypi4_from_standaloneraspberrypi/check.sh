#!/bin/bash
# Read-only link test: reads the MCU signature and fuses, then names the image the board runs
# (variant and firmware revision, if it is a released one). Never writes to the chip, and never
# touches the fuses (avrdude's safemode is off).
# The reads are trusted only if the chip still answered at the end of the session and two reads
# of the flash agree; a link that drops mid-session is an error (status 1), never a verdict.
# With --standard/--mini/--l3v7 it also compares the chip's flash with that variant's HEX;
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
# fuse bytes, then the cross-check reads (second flash read, signature) of require_link_held.
# avrdude prints its own fuse readout only in a session that writes, so this read-only session
# reads the fuses itself. The comparison with the HEX is done here, on the first read, so that
# no avrdude operation can fail on a board that is merely different.
ops=(-U "flash:r:$BOARD_FLASH:r")
for fuse in lfuse hfuse efuse; do ops+=(-U "$fuse:r:$WORK_DIR/$fuse:r"); done
ops+=("${CROSS_CHECK_OPS[@]}")
run_avrdude "${ops[@]}" || {
  diagnose_link
  die "avrdude failed (see above); nothing was changed"
}
require_link_held
echo "fuses   : E:$(hex_byte "$WORK_DIR/efuse") H:$(hex_byte "$WORK_DIR/hfuse") L:$(hex_byte "$WORK_DIR/lfuse")"
identify_board
echo "board   : $board_text"
[ -n "$variant" ] || exit 0
same=$("${PYTHON:-python3}" "$IMAGE_ID" matches "$BOARD_FLASH" "$hex") || die "cannot compare the board's flash with $hex"
if [ "$same" = yes ]; then
  echo "verify  : the flash holds this image"
else
  echo "verify  : the flash differs from this image"
  exit 3
fi
