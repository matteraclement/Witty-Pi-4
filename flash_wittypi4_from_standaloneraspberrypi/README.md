# Flash a Witty Pi 4 from a standalone Raspberry Pi

Programs the Witty Pi 4 MCU (ATtiny841) over ISP, using a spare Raspberry Pi whose
GPIO header bit-bangs the programming lines through avrdude's `linuxgpio`
programmer. It flashes the HEX images of a bundle from [`../release/`](../release/)
after verifying that bundle offline and checking which image the board runs now. This is
the manual, authorized ISP maintenance step described in the top-level README; it is not
part of the release tooling and proves nothing about hardware qualification.

| Script | Does |
| --- | --- |
| `check.sh [--standard\|--mini\|--l3v7 [release-dir]]` | Read-only link test: prints MCU signature (`0x1e9315`) and fuses, then names the image the board runs (`board   : mini image, firmware revision 12 (…)`, `flash is blank` or `image not recognized`). Writes nothing, and never touches the fuses (avrdude's safemode is off). The flash is read twice and the signature last; a link that drops mid-session is an error (exit status 1, see [If the link drops](#if-the-link-drops)), never a verdict. With a variant flag it also compares the chip's flash with that variant's HEX in the bundle (newest in `../release` unless given); exit status 3 then means the board was read fine but does not hold that HEX. |
| `flash.sh [-y] [--force] <release-dir> <standard\|mini\|l3v7>` | Runs `tools/release.py verify` on the bundle, reads and names the board's current image with the same cross-checked read (see [Variant detection](#variant-detection)), shows release/variant/SHA256, asks for confirmation, then flashes the variant's HEX. |
| `updatefirmware.sh [-y] [--force] --standard\|--mini\|--l3v7 [release-dir]` | Short form of `flash.sh`. The variant is required, there is no default; without `release-dir` it takes the newest `wp4-*` bundle in `../release`. Same verification, detection and confirmation. |
| `check_and_update_firmware.sh [--force] --standard\|--mini\|--l3v7 [release-dir]` | One click, no prompts: `check.sh --<variant>`, then `flash.sh -y`, then `check.sh --<variant>` again. See [One click](#one-click). |
| `raspi-gpio.conf` | The `RasPi` programmer (pins below), appended at run time to a temporary copy of `/etc/avrdude.conf`. |
| `image_id.py`, `known-images.tsv`, `vendor-images.tsv` | Fingerprints of every standard/Mini/L3V7 image of the release bundles and of every one UUGear published before them, and the tool that matches a raw flash read against them. |

The variant → HEX file and product ID mapping comes from the bundle's
`release-manifest.json`; nothing is hardcoded per file name.

## Requirements (on the programmer Pi)

- Raspberry Pi OS **Bullseye or older**. The vendor notes that kernel 6.5+ (Bookworm)
  removed the sysfs GPIO that avrdude's `linuxgpio` programmer uses.
- `avrdude` 6.3 (Bullseye package), `python3`, `sudo` for the `pi` user.
- This folder, `tools/` and the bundle to flash copied side by side, from the repository
  root. Older bundles are not needed on the programmer Pi: previous images are recognized
  from `known-images.tsv` and `vendor-images.tsv`. The tests and `__pycache__` are not needed either.

```sh
rsync -aR --delete --delete-excluded --exclude __pycache__ --exclude tests \
  flash_wittypi4_from_standaloneraspberrypi tools pi@<programmer-host>:wp4/
rsync -aR release/wp4-4.27-fw13-affd6fdcbcfb pi@<programmer-host>:wp4/
```

## Wiring

Six DuPont wires from the programmer Pi to the Witty Pi 4 ICSP footprint (top side on
the full-size board; underneath the MCU on Mini and L3V7). Signal pins, BCM numbering:

| Signal | BCM GPIO | Header pin |
| --- | --- | --- |
| RESET | 12 | 32 |
| SCK | 24 | 18 |
| MOSI | 23 | 16 |
| MISO | 18 | 12 |

The other two wires are power and ground; follow the wiring plan on the
[vendor page](https://www.uugear.com/portfolio/compile-flash-firmware-for-witty-pi-4/).
To change the signal pins, edit `raspi-gpio.conf`.

## Procedure

Before touching the board, on the host Pi it is mounted on, record firmware revision,
RTC offset and settings (the erase below destroys them):

```sh
i2cget -y 1 0x08 12     # firmware revision
i2cget -y 1 0x08 37     # RTC offset
for r in $(seq 16 49); do printf "%d " $r; i2cget -y 1 0x08 $r; done > wp4_conf_backup.txt
```

Then on the programmer Pi, with the board wired, either [one click](#one-click) or the
steps one by one:

```sh
cd ~/wp4/flash_wittypi4_from_standaloneraspberrypi
./check.sh                          # link test; names the image the board runs now
./updatefirmware.sh --mini          # the variant is required: --standard, --mini or --l3v7
# same as: ./flash.sh ../release/wp4-4.27-fw13-affd6fdcbcfb mini
./check.sh --mini                   # also confirms the flash holds the Mini image
```

`flash.sh` stops before touching the MCU if the bundle fails verification, if the
board's image cannot be read, if the board runs another variant's image, or if the
confirmation (typing the variant name) is not given. Success is
`… bytes of flash written` followed by `… bytes of flash verified`: avrdude reads the
flash back and compares it with the HEX. Use the HEX of the board's own variant: a
Mini flashed with the standard image reports product ID `0x26` instead of `0x36`.

Afterwards, on the host Pi, confirm identity (`flash.sh` prints the expected values),
restore the RTC offset recorded above and recheck settings:

```sh
i2cset -y 1 0x08 37 0x77   # replace 0x77 with the value read before flashing
```

A revision-13 board needs software **4.27** on its host (the top-level README lists the
older pairs). Also recheck clock synchronization, clean shutdown and a real wake, as the
top-level README requires.

### One click

```sh
./check_and_update_firmware.sh --standard      # or --mini / --l3v7; newest bundle unless a release-dir is given
```

It asks nothing, so record the RTC offset and settings on the host Pi first: the chip
erase resets them without a question. It runs three steps and stops at the first failure:

1. `check.sh --<variant>`: link test, fuses, the image the board runs, and a verify
   against the bundle's HEX. If the board already holds that image it says `Up to date`
   and stops, so a repeated run never erases settings for nothing.
2. `flash.sh -y`: verifies the bundle offline, then writes and verifies the HEX.
3. `check.sh --<variant>` again: the board must now hold the bundle's HEX; only then does
   it print `Done:`.

Where `flash.sh` would ask a question the script refuses instead: it flashes only a board
that holds a released or UUGear image of the variant you name (any revision; a board never
flashed here holds a UUGear image). A board holding another variant's image, an
unrecognized one or a blank one is refused with a message that names `--force`, which
skips the check and the question together. Use it only when you are sure of the variant,
for example a fresh chip or a board flashed with the wrong image.

### Variant detection

Before it erases anything, `flash.sh` reads the chip's flash (read-only) and compares its
SHA-256 with `known-images.tsv` (the release bundles) and `vendor-images.tsv` (the images
UUGear published in this repository's history, revisions 1 to 7, which is what a board
that was never flashed here carries: one such standard board read as `standard image, UUGear firmware revision 5`).
The standard and Mini images of a release differ by a single byte, the product ID, so the
match names both variant and firmware revision.

| The board's flash holds | `flash.sh` does |
| --- | --- |
| a released or UUGear image of the requested variant | continues; `-y` may skip the typed confirmation |
| a released or UUGear image of another variant | aborts. `--force` continues, but the variant name must still be typed unless `-y` is given too |
| blank flash, or an image in neither table (an unreleased build) | the variant name must be typed; `-y` is refused unless `--force` is given too |

This names the *image*, not the hardware: the ISP link carries no board ID, and a Mini
that was once flashed with the standard image reads as `standard`. That is what `--force`
is for. To see what a running board reports, read register 0 on its host Pi
(`i2cget -y 1 0x08 0`: `0x26` standard, `0x36` Mini, `0x37` L3V7).

After publishing a release, regenerate `known-images.tsv` from the repository root (the tests
fail until it matches every bundle in `release/`). `vendor-images.tsv` does not change: the
tests check each row against the HEX its UUGear commit holds.

```sh
python3 flash_wittypi4_from_standaloneraspberrypi/image_id.py table release/wp4-*/ \
  > flash_wittypi4_from_standaloneraspberrypi/known-images.tsv
```

### If the link drops

avrdude 6.3 does not fail when the chip stops answering in the middle of a session: it reads
`0x00` or `0xFF` instead. `check.sh` and `flash.sh` therefore read the flash twice and the
signature last, and accept the session only if the chip still answered (`1E9315`) and both
reads agree. Otherwise they stop before writing anything, with `the chip stopped answering
during the session` or `two reads of the flash disagree`. That points at the wiring or the
board's power, not at the image: re-seat RESET, SCK, MISO, MOSI, VCC and GND (on the Mini the
pads are underneath the MCU), keep the wires short, power the board steadily and run again.
A flash written over a dropping link can leave pages erased or wrong; the final check of the
one-click script reports it, and running the script again rewrites the chip.

### After a killed run

A killed avrdude (Ctrl-C, a dropped ssh session, `kill`) never closes the programmer: its
GPIOs stay exported and driven, so every later run stops at `Can't export GPIO 12, already
exported/busy?` until the Pi is rebooted, and RESET stays low, which holds the board in
reset (it does not answer on I2C). `check.sh` and `flash.sh` release the ISP pins named in
`raspi-gpio.conf` (inputs, unexported) when they start and again on every way out, Ctrl-C
included, and print `note    : released GPIO …` when they had to. They leave the pins alone
while an avrdude is running. By hand:

```sh
for p in 12 18 23 24; do
  echo in | sudo tee /sys/class/gpio/gpio$p/direction
  echo $p | sudo tee /sys/class/gpio/unexport
done
```

### Device not responding

`avrdude: AVR device not responding` means nothing answered the programming-enable command.
`check.sh` and `flash.sh` then probe the RESET pin with `raspi-gpio` and print a `hint`. A
powered board pulls RESET high through its own pull-up, so with the Pi's pull-down on that pin
it reads 1: when it reads 0, no powered board is on that wire (the board is unpowered or the
RESET wire is loose), and when it reads 1 the board is there and the SCK, MISO or MOSI wire
is the suspect. The hint needs `raspi-gpio` (Raspberry Pi OS has it); without it nothing is
printed.

## What is and is not changed

- Flash is rewritten; EEPROM is erased as a side effect of the chip erase (the
  EEPROM-save fuse is not set on the board this was written against). Registers 16–49
  return to firmware defaults.
- **Fuses are not touched.** The vendor command additionally writes `E:F5 H:DD L:E2`
  (brown-out detection at 2.7 V). `check.sh` prints the board's fuses
  (`fuses   : E:.. H:.. L:..`); compare them with those values. Setting
  them is a deliberate step from the vendor page, not done by these scripts. avrdude runs
  with `-u` (safemode off), so it never reads the fuses back and offers to rewrite them.

## Overrides and tests

| Variable | Default | Purpose |
| --- | --- | --- |
| `AVRDUDE_CMD` | `sudo avrdude` (`avrdude` as root) | Replace the avrdude command. |
| `AVRDUDE_BASE_CONF` | `/etc/avrdude.conf` | System config that `raspi-gpio.conf` is appended to. |
| `PYTHON` | `python3` | Interpreter for the bundle verifier and `image_id.py`. |
| `RELEASE_TOOL` | `../tools/release.py` | Bundle verifier. |

The tests use a fake avrdude and need no GPIO, root or hardware:

```sh
python3 -m unittest discover -s flash_wittypi4_from_standaloneraspberrypi/tests -v
```
