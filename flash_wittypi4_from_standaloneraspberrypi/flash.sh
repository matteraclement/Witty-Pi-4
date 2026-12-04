#!/bin/bash
# Verify a release bundle offline, check which image the board runs, then flash one variant
# through the Raspberry Pi GPIO programmer.
set -euo pipefail
. "$(dirname "$0")/lib.sh"

usage() {
  echo "usage: flash.sh [-y] [--force] <release-dir> <standard|mini|l3v7>" >&2
  echo "  -y       skip the typed confirmation; refused unless the board runs a <variant> image or --force is given" >&2
  echo "  --force  flash although the board runs another variant's image or an unrecognized or blank one;" >&2
  echo "           without -y the variant must still be typed, with -y nothing is asked" >&2
  exit 2
}

assume_yes=0
force=0
while [ "$#" -gt 0 ]; do
  case $1 in
    -y) assume_yes=1 ;;
    --force) force=1 ;;
    -*) usage ;;
    *) break ;;
  esac
  shift
done
[ "$#" -eq 2 ] || usage
release=$1
variant=$2
case $variant in
  standard | mini | l3v7) ;;
  *) usage ;;
esac

load_bundle "$release" "$variant"

select_avrdude
build_conf

echo "release : $name (software $software, firmware revision $revision)"
echo "variant : $variant (product ID $product_id)"
echo "image   : $hex"
echo "sha256  : $(sha256sum "$hex" | cut -d' ' -f1)"

# Name what the board runs now. Only a recognized image of the same variant is trusted.
read_board
identify_board
echo "board   : $board_text"
trusted=0
if [ "$board_kind" = match ]; then
  if [ "$board_variant" = "$variant" ]; then
    trusted=1
  elif [ "$force" -eq 1 ]; then
    echo "warning : --force: replacing the $board_variant image with $variant" >&2
  else
    die "the board runs the $board_variant image, not $variant (a wrong-variant image reports the wrong product ID); nothing was flashed. If this board really is a $variant, for example after a wrong flash, run again with --force"
  fi
fi

echo "Chip erase wipes flash AND EEPROM: settings return to defaults and the RTC offset"
echo "(register 37) is reset. Fuses are not changed."

if [ "$assume_yes" -eq 1 ] && [ "$trusted" -ne 1 ] && [ "$force" -ne 1 ]; then
  die "refusing -y: the board is not confirmed to run a $variant image; add --force to flash anyway, or run again without -y and type '$variant' to confirm"
fi
if [ "$assume_yes" -ne 1 ]; then
  read -r -p "Type '$variant' to flash: " reply || reply=
  [ "$reply" = "$variant" ] || die "aborted; nothing was flashed"
fi

# Writing flash erases the chip first; avrdude reads the flash back and compares it.
run_avrdude -U "flash:w:$hex:i"

printf 'Flashed. With the board back on its host Pi, expect:\n'
printf '  i2cget -y 1 0x08 0     # %s\n' "$product_id"
printf '  i2cget -y 1 0x08 12    # 0x%02x\n' "$revision"
