# shellcheck shell=bash
# Shared by check.sh and flash.sh: avrdude over the Raspberry Pi GPIO programmer, plus
# naming the image a board runs by fingerprinting a raw flash read (image_id.py, known-images.tsv).

FLASH_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PART=attiny841
PROGRAMMER=RasPi
IMAGE_ID=$FLASH_DIR/image_id.py
KNOWN_IMAGES=$FLASH_DIR/known-images.tsv

die() {
  echo "error: $*" >&2
  exit 1
}

# Newest wp4-* bundle in ../release (version sort), for callers given no release-dir.
newest_bundle() {
  local bundle
  bundle=$(find "$FLASH_DIR/../release" -mindepth 1 -maxdepth 1 -type d -name 'wp4-*' 2>/dev/null | sort -V | tail -n 1)
  [ -n "$bundle" ] || die "no wp4-* bundle in $FLASH_DIR/../release (pass a release-dir)"
  echo "$bundle"
}

# Verify a bundle offline, then set release, hex, product_id, revision, software and name for one variant.
load_bundle() {
  local variant=$2 artifact
  local python=${PYTHON:-python3} tool=${RELEASE_TOOL:-$FLASH_DIR/../tools/release.py}
  [ -f "$tool" ] || die "release tool not found: $tool (copy tools/ next to this folder)"
  [ -d "$1" ] || die "not a directory: $1"
  release=$(cd "$1" && pwd)

  "$python" "$tool" verify "$release" || die "bundle verification failed; avrdude was not run"

  IFS=$'\t' read -r artifact product_id revision software name < <(
    "$python" - "$release/release-manifest.json" "$variant" <<'PY'
import json
import sys

manifest = json.load(open(sys.argv[1]))
for entry in manifest["variants"]:
    if entry["name"] == sys.argv[2]:
        print("\t".join([
            entry["artifact"],
            entry["product_id"],
            str(manifest["compatibility"]["nominal_revision"]),
            manifest["software_version"],
            manifest["release_name"],
        ]))
        break
else:
    sys.exit("release: manifest has no variant " + sys.argv[2])
PY
  ) || die "cannot read variant $variant from $release/release-manifest.json"
  hex=$release/$artifact
  [ -f "$hex" ] || die "missing $hex"
}

# The linuxgpio programmer exports sysfs GPIOs, which needs root.
# AVRDUDE_CMD overrides the whole command (used by the tests).
select_avrdude() {
  if [ -n "${AVRDUDE_CMD:-}" ]; then
    read -r -a AVRDUDE <<<"$AVRDUDE_CMD"
  elif [ "$(id -u)" -eq 0 ]; then
    AVRDUDE=(avrdude)
  else
    AVRDUDE=(sudo avrdude)
  fi
  command -v "${AVRDUDE[@]: -1}" >/dev/null || die "${AVRDUDE[*]: -1} not found; install avrdude"
}

# The linuxgpio programmer exports the ISP pins through sysfs and, when it closes, sets them back to
# inputs and unexports them. An avrdude that is killed (Ctrl-C at a prompt, a dropped ssh session)
# skips that: every later run stops at "Can't export GPIO 12, already exported/busy?" until the Pi
# reboots, and the pins stay driven, RESET low, which holds the board in reset.
# release_gpios does what the missing close would have done for the pins raspi-gpio.conf names,
# unless an avrdude is running. $GPIO_SYSFS is overridden by the tests.
GPIO_SYSFS=${GPIO_SYSFS:-/sys/class/gpio}

isp_pins() {
  sed -n -E 's/^[[:space:]]*(reset|sck|mosi|miso)[[:space:]]*=[[:space:]]*([0-9]+);.*$/\2/p' "$FLASH_DIR/raspi-gpio.conf"
}

# Append $1 to the sysfs file $2, with sudo when the plain write is not allowed.
gpio_write() {
  { printf '%s\n' "$1" >>"$2"; } 2>/dev/null || printf '%s\n' "$1" | sudo tee -a "$2" >/dev/null 2>&1
}

release_gpios() {
  local pin released=()
  if command -v pgrep >/dev/null && pgrep -x avrdude >/dev/null; then
    return 0
  fi
  for pin in $(isp_pins); do
    [ -e "$GPIO_SYSFS/gpio$pin" ] || continue
    if gpio_write in "$GPIO_SYSFS/gpio$pin/direction" && gpio_write "$pin" "$GPIO_SYSFS/unexport"; then
      released+=("$pin")
    else
      echo "warning : cannot release GPIO $pin, left exported by an avrdude that was killed" >&2
    fi
  done
  [ "${#released[@]}" -eq 0 ] || echo "note    : released GPIO ${released[*]}, left exported by an avrdude that was killed" >&2
}

# avrdude -C replaces the system config, so append the RasPi programmer to a copy of it.
# Also arranges for leftover GPIO exports to be released now and on every way out, Ctrl-C included.
build_conf() {
  local base=${AVRDUDE_BASE_CONF:-/etc/avrdude.conf}
  [ -r "$base" ] || die "cannot read $base (set AVRDUDE_BASE_CONF)"
  WORK_DIR=$(mktemp -d)
  trap 'release_gpios; rm -rf "$WORK_DIR"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  release_gpios
  CONF=$WORK_DIR/avrdude_gpio.conf
  BOARD_FLASH=$WORK_DIR/board.bin
  SIGNATURE_FILE=$WORK_DIR/signature
  BOARD_FLASH_2=$WORK_DIR/board2.bin
  # Appended to every session whose reads must be trusted; see require_link_held.
  CROSS_CHECK_OPS=(-U "flash:r:$BOARD_FLASH_2:r" -U "signature:r:$SIGNATURE_FILE:r")
  cat "$base" "$FLASH_DIR/raspi-gpio.conf" >"$CONF"
}

# -u turns avrdude's safemode off. Safemode snapshots the fuses and, on a terminal, offers at exit to
# write them back when they "changed". A link that drops mid-session reads every fuse as 0xFF, so it
# offers to rewrite fuses that never changed. These scripts never touch the fuses.
run_avrdude() {
  "${AVRDUDE[@]}" -p "$PART" -C "$CONF" -c "$PROGRAMMER" -u -v "$@"
}

# avrdude 6.3 does not fail when the chip stops answering in the middle of a session: a dead link
# just reads as 0x00 or 0xFF. So a session that must be trusted reads the flash into $BOARD_FLASH,
# then does its other operations, then runs "${CROSS_CHECK_OPS[@]}" (a second flash read and the
# signature). require_link_held accepts it only if the chip still answered at the end and both
# reads agree.
SIGNATURE_HEX=1E9315 # ATtiny841, bytes 1E 93 15

require_link_held() {
  local signature hint="check the RESET, SCK, MISO, MOSI, VCC and GND contacts and the board's power"
  signature=$(hex_byte "$SIGNATURE_FILE" 2>/dev/null) || signature=
  [ "$signature" = "$SIGNATURE_HEX" ] ||
    die "the chip stopped answering during the session (last signature read: ${signature:-none}, expected $SIGNATURE_HEX); nothing was changed; $hint"
  cmp -s "$BOARD_FLASH" "$BOARD_FLASH_2" ||
    die "two reads of the flash disagree, so the link is unreliable; nothing was changed; $hint"
}

# Read the board's flash into $BOARD_FLASH without printing avrdude's output unless it fails, and
# refuse a read the link did not hold for.
read_board() {
  local log=$WORK_DIR/read.log
  run_avrdude -U "flash:r:$BOARD_FLASH:r" "${CROSS_CHECK_OPS[@]}" >"$log" 2>&1 || {
    cat "$log" >&2
    die "cannot read the board's flash; nothing was changed"
  }
  require_link_held
}

# Fingerprint $BOARD_FLASH against known-images.tsv. Sets board_kind (match|blank|unknown),
# board_variant (standard|mini|l3v7 when match, else -) and board_text (a one-line description).
identify_board() {
  local out
  [ -f "$BOARD_FLASH" ] || die "avrdude did not read the board's flash"
  out=$("${PYTHON:-python3}" "$IMAGE_ID" identify "$BOARD_FLASH" "$KNOWN_IMAGES") || die "cannot identify the board's image"
  IFS=$'\t' read -r board_kind board_variant board_text <<<"$out"
}

# One byte of a raw avrdude read as two upper-case hex digits.
hex_byte() {
  od -An -tx1 "$1" | tr -d ' \n' | tr 'a-f' 'A-F'
}
