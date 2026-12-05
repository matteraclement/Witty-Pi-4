"""Flash scripts against a fake avrdude: no GPIO, no hardware, no root."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

FLASH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FLASH))
import image_id  # noqa: E402

ARTIFACTS = {"standard": "WittyPi4.ino.hex", "mini": "WittyPi4_Mini.ino.hex", "l3v7": "WittyPi4_L3V7.ino.hex"}
BUNDLES = sorted((FLASH.parent / "release").glob("wp4-*"), key=image_id.natural_key)
BUNDLE = BUNDLES[-1]  # newest release: what the scripts flash by default
OLDER = BUNDLES[-2]  # the image a board being updated runs

# A one-chip model behind the avrdude command line. $FAKE_BOARD_IMAGE is the chip's flash (unset:
# the chip does not answer and avrdude fails at once). Reads drop trailing 0xFF like avrdude 6.3
# (seen on a real board: an 8190-byte image read back as 8190 bytes). A write replaces the image;
# $FAKE_WRITE_CORRUPTS makes it store one wrong byte. $FAKE_LINK_DROPS models a link that drops in
# the middle of a session, which avrdude 6.3 does not report as a failure (a real board then read
# 0x00 where its flash holds code, and 0xFF for every fuse): "dead" = after the first flash read
# every read is garbage, "glitch" = only the second flash read is. $FAKE_EXPORTS lists pins the
# process leaves exported in $GPIO_SYSFS, as an avrdude that was killed does. Every call is logged:
# its arguments, then a separator line.
FAKE_AVRDUDE = """#!@PYTHON@
import os
import shutil
import sys

sys.path.insert(0, "@FLASH@")
import image_id

args = sys.argv[1:]
log = os.environ["FAKE_AVRDUDE_LOG"]
with open(log, "a") as handle:
    handle.write("\\n".join(args) + "\\n=====\\n")
for pin in os.environ.get("FAKE_EXPORTS", "").split():
    os.makedirs(os.path.join(os.environ["GPIO_SYSFS"], "gpio" + pin), exist_ok=True)
board = os.environ.get("FAKE_BOARD_IMAGE")
if not board:
    print("avrdude: AVR device not responding", file=sys.stderr)
    sys.exit(1)
drops = os.environ.get("FAKE_LINK_DROPS")
fuses = {"lfuse": b"\\xe2", "hfuse": b"\\xdf", "efuse": b"\\xff"}


def stored():
    return open(board, "rb").read().ljust(image_id.FLASH_BYTES, b"\\xff")


def hex_file(path):
    return image_id.hex_image(open(path, "rb").read())[0]


flash_reads = 0
position = 0
while position < len(args):
    if args[position] == "-C":
        shutil.copy(args[position + 1], log + ".conf")
    elif args[position] == "-U":
        memory, operation, path = args[position + 1].split(":")[:3]
        dead = drops == "dead" and flash_reads > 0
        if operation == "r" and memory == "flash":
            flash_reads += 1
            garbage = (drops == "dead" and flash_reads > 1) or (drops == "glitch" and flash_reads == 2)
            open(path, "wb").write(b"\\x00" * image_id.FLASH_BYTES if garbage else stored().rstrip(b"\\xff"))
        elif operation == "r" and memory in fuses:
            open(path, "wb").write(b"\\xff" if dead else fuses[memory])
        elif operation == "r" and memory == "signature":
            open(path, "wb").write(b"\\xff" * 3 if dead else b"\\x1e\\x93\\x15")
        elif operation == "w":
            image = bytearray(hex_file(path))
            if os.environ.get("FAKE_WRITE_CORRUPTS"):
                image[0] ^= 1
            open(board, "wb").write(bytes(image).rstrip(b"\\xff"))
    position += 1
""".replace("@PYTHON@", sys.executable).replace("@FLASH@", str(FLASH))


# raspi-gpio as the scripts use it to probe RESET after a failure: only the level it reports matters,
# $FAKE_RESET_LEVEL (default low). Always first on PATH, so a test run on a Raspberry Pi never
# touches the real pins.
FAKE_RASPI_GPIO = """#!/bin/sh
[ "$1" = get ] && echo "GPIO $2: level=${FAKE_RESET_LEVEL:-0} fsel=0 func=INPUT pull=DOWN"
exit 0
"""


def bundle_image(bundle, variant):
    return image_id.hex_image((bundle / ARTIFACTS[variant]).read_bytes())[0]


UUGEAR_HEX = {"standard": "Firmware/WittyPi4/WittyPi4.ino.hex", "mini": "Firmware/WittyPi4/WittyPi4_Mini.ino.hex",
              "l3v7": "Firmware/WittyPi4_L3V7/WittyPi4_L3V7.ino.hex"}


def uugear_image(test, commit, variant):
    """The image UUGear published for that variant at that commit of this repository's history."""
    try:
        data = subprocess.run(["git", "-C", str(FLASH.parent), "show", f"{commit}:{UUGEAR_HEX[variant]}"],
                              capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        test.skipTest("needs the repository's git history (UUGear commits)")
    return image_id.hex_image(data)[0]


class FakeAvrdudeTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        fake = self.root / "avrdude"
        fake.write_text(FAKE_AVRDUDE)
        fake.chmod(0o755)
        base = self.root / "base.conf"
        base.write_text("# base avrdude.conf\n")
        self.log = self.root / "avrdude.args"
        self.board = self.root / "board.bin"
        (self.root / "bin").mkdir()
        (self.root / "bin" / "raspi-gpio").write_text(FAKE_RASPI_GPIO)
        (self.root / "bin" / "raspi-gpio").chmod(0o755)
        # A fake sysfs GPIO directory: the scripts release leftover ISP pin exports here, never in the real /sys.
        self.gpio = self.root / "gpio"
        self.gpio.mkdir()
        (self.gpio / "unexport").touch()
        self.env = dict(
            os.environ,
            AVRDUDE_CMD=str(fake),
            AVRDUDE_BASE_CONF=str(base),
            FAKE_AVRDUDE_LOG=str(self.log),
            GPIO_SYSFS=str(self.gpio),
            PATH=f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        )
        self.env.pop("FAKE_BOARD_IMAGE", None)
        self.env.pop("FAKE_WRITE_CORRUPTS", None)
        self.env.pop("FAKE_LINK_DROPS", None)
        self.env.pop("FAKE_EXPORTS", None)
        self.env.pop("FAKE_RESET_LEVEL", None)

    def export_pins(self, *pins):
        """Leave these pins exported, as an avrdude that was killed does."""
        for pin in pins:
            (self.gpio / f"gpio{pin}").mkdir()
            (self.gpio / f"gpio{pin}" / "direction").touch()

    def unexported(self):
        return (self.gpio / "unexport").read_text().split()

    def board_runs(self, bundle, variant):
        """The board's flash holds that release's image of that variant."""
        self.board_flash(bundle_image(bundle, variant))

    def board_flash(self, image):
        self.board.write_bytes(image.rstrip(b"\xff"))
        self.env["FAKE_BOARD_IMAGE"] = str(self.board)

    def assert_board_holds(self, bundle, variant):
        self.assertEqual(self.board.read_bytes().ljust(image_id.FLASH_BYTES, b"\xff"), bundle_image(bundle, variant))

    def run_script(self, name, *args, stdin=""):
        return subprocess.run(
            [str(FLASH / name), *args],
            input=stdin, env=self.env, capture_output=True, text=True,
        )

    def calls(self):
        if not self.log.exists():
            return []
        return [block.splitlines() for block in self.log.read_text().split("=====\n") if block]

    def writes(self):
        return [arg for call in self.calls() for arg in call if arg.startswith(("flash:w:", "eeprom:w:"))
                or arg == "-e"]

    def assert_no_avrdude(self):
        self.assertEqual(self.calls(), [])

    def assert_nothing_flashed(self):
        self.assertEqual(self.writes(), [])

    def staged_tree(self):
        # Mirror the programmer Pi layout: scripts, tools/ and bundles side by side.
        tree = self.root / "wp4"
        ignore = shutil.ignore_patterns("__pycache__", "tests")
        shutil.copytree(FLASH, tree / FLASH.name, ignore=ignore)
        shutil.copytree(FLASH.parent / "tools", tree / "tools", ignore=ignore)
        for bundle in (OLDER, BUNDLE):
            shutil.copytree(bundle, tree / "release" / bundle.name)
        return tree

    def run_staged(self, tree, name, *args, stdin=""):
        return subprocess.run(
            [str(tree / FLASH.name / name), *args],
            input=stdin, env=self.env, capture_output=True, text=True,
        )


class CheckTests(FakeAvrdudeTestCase):
    """check.sh: link test plus naming the image; it never writes."""

    # Flash twice and the signature last: the cross-check of lib.sh's require_link_held.
    SESSION = [["flash", "r"], ["lfuse", "r"], ["hfuse", "r"], ["efuse", "r"], ["flash", "r"], ["signature", "r"]]

    def test_names_the_image_with_one_read_only_session(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("check.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        (args,) = self.calls()
        self.assertEqual(args[args.index("-p") + 1], "attiny841")
        self.assertEqual(args[args.index("-c") + 1], "RasPi")
        operations = [args[i + 1] for i, a in enumerate(args) if a == "-U"]
        self.assertEqual([op.split(":")[:2] for op in operations], self.SESSION)
        self.assertRegex(operations[0], r"^flash:r:.*board\.bin:r$")
        self.assertRegex(operations[-1], r"^signature:r:.*:r$")
        self.assertNotIn("-e", args)
        self.assertIn("fuses   : E:FF H:DF L:E2", result.stdout)
        self.assertIn("board   : mini image, firmware revision", result.stdout)
        self.assertIn(OLDER.name, result.stdout)

    def test_unrecognized_and_blank_images_are_reported(self):
        self.board_flash(b"\x01" * image_id.FLASH_BYTES)
        result = self.run_script("check.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("board   : image not recognized (sha256 ", result.stdout)
        self.board_flash(b"\xff" * image_id.FLASH_BYTES)
        result = self.run_script("check.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("board   : flash is blank (erased)", result.stdout)

    def test_unreadable_flash_is_an_error(self):
        result = self.run_script("check.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("avrdude failed", result.stderr)

    def test_variant_flag_compares_with_the_hex_in_the_same_read_only_session(self):
        for variant in ("standard", "mini", "l3v7"):
            with self.subTest(variant=variant):
                self.log.unlink(missing_ok=True)
                self.board_runs(BUNDLE, variant)
                result = self.run_script("check.sh", f"--{variant}", str(BUNDLE))
                self.assertEqual(result.returncode, 0, result.stderr)
                (args,) = self.calls()
                operations = [args[i + 1] for i, a in enumerate(args) if a == "-U"]
                self.assertEqual([op.split(":")[:2] for op in operations], self.SESSION)
                self.assertNotIn("-e", args)
                self.assertIn(f"board   : {variant} image, firmware revision", result.stdout)
                self.assertIn("verify  : the flash holds this image", result.stdout)

    def test_readable_board_that_does_not_hold_the_hex_exits_3_and_still_names_its_image(self):
        self.board_runs(BUNDLE, "standard")
        result = self.run_script("check.sh", "--mini", str(BUNDLE))
        self.assertEqual(result.returncode, 3)
        self.assertIn("board   : standard image", result.stdout)
        self.assertIn("verify  : the flash differs from this image", result.stdout)

    def test_unreadable_board_is_not_reported_as_needing_a_flash(self):
        result = self.run_script("check.sh", "--standard", str(BUNDLE))
        self.assertEqual(result.returncode, 1)

    def test_a_link_that_drops_mid_session_is_an_error_not_a_verdict(self):
        # avrdude 6.3 reports no failure here. Exit 3 would mean "flash it": the one-click script would
        # then write to a board whose link is failing.
        self.board_runs(OLDER, "mini")
        for drops, message in (("dead", "stopped answering"), ("glitch", "two reads of the flash disagree")):
            for flags in ((), ("--mini", str(BUNDLE))):
                with self.subTest(drops=drops, flags=flags):
                    self.env["FAKE_LINK_DROPS"] = drops
                    result = self.run_script("check.sh", *flags)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(message, result.stderr)
                    self.assertNotIn("board   :", result.stdout)
                    self.assertNotIn("fuses   :", result.stdout)

    def test_pins_left_exported_by_a_killed_avrdude_are_released_before_the_session(self):
        # A killed avrdude never unexports its pins, and the next run stops at "already exported/busy".
        self.export_pins(12, 24, 5)  # 5 is not an ISP pin
        self.board_runs(OLDER, "mini")
        result = self.run_script("check.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("released GPIO 12 24", result.stderr)
        self.assertEqual(self.unexported()[:2], ["12", "24"])
        self.assertEqual(set(self.unexported()), {"12", "24"})
        self.assertIn("in", (self.gpio / "gpio12" / "direction").read_text().split())
        self.assertEqual((self.gpio / "gpio5" / "direction").read_text(), "")

    def test_pins_a_failed_session_leaves_exported_are_released_on_the_way_out(self):
        self.env["FAKE_EXPORTS"] = "12 24 23 18"
        result = self.run_script("check.sh")  # no board: avrdude fails
        self.assertEqual(result.returncode, 1)
        self.assertIn("released GPIO 12 24 23 18", result.stderr)
        self.assertEqual(self.unexported(), ["12", "24", "23", "18"])

    def test_a_board_that_does_not_answer_is_diagnosed_from_the_reset_pin(self):
        # A powered board pulls RESET up, so the Pi's pull-down on it reads high; low means nothing is there.
        for level, hint in (("0", "no powered board pulls it up"), ("1", "a powered board is on that wire")):
            with self.subTest(reset_level=level):
                self.env["FAKE_RESET_LEVEL"] = level
                result = self.run_script("check.sh")  # no board: avrdude does not answer
                self.assertEqual(result.returncode, 1)
                self.assertIn("RESET (GPIO 12)", result.stderr)
                self.assertIn(hint, result.stderr)

    def test_default_bundle_is_newest(self):
        tree = self.staged_tree()
        self.board_runs(OLDER, "mini")
        result = self.run_staged(tree, "check.sh", "--mini")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(f"image   : {tree / 'release' / BUNDLE.name / 'WittyPi4_Mini.ino.hex'}", result.stdout)

    def test_corrupt_image_is_never_compared(self):
        copy = self.root / BUNDLE.name
        shutil.copytree(BUNDLE, copy)
        hex_path = copy / "WittyPi4_Mini.ino.hex"
        hex_path.write_bytes(hex_path.read_bytes().replace(b":", b";", 1))
        result = self.run_script("check.sh", "--mini", str(copy))
        self.assertNotEqual(result.returncode, 0)
        self.assert_no_avrdude()

    def test_bad_arguments_are_rejected(self):
        for args in ((str(BUNDLE),), ("--mini", "--l3v7"), ("--pico",), ("--mini", str(BUNDLE), str(OLDER))):
            with self.subTest(args=args):
                result = self.run_script("check.sh", *args)
                self.assertEqual(result.returncode, 2)
                self.assert_no_avrdude()


class FlashTests(FakeAvrdudeTestCase):
    def test_flash_writes_selected_variant_with_gpio_programmer(self):
        for variant in ("standard", "mini", "l3v7"):
            with self.subTest(variant=variant):
                self.log.unlink(missing_ok=True)
                self.board_runs(OLDER, variant)
                result = self.run_script("flash.sh", "-y", str(BUNDLE), variant)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"board   : {variant} image, firmware revision", result.stdout)
                read, write = self.calls()
                self.assertRegex(read[read.index("-U") + 1], r"^flash:r:.*board\.bin:r$")
                self.assertEqual(self.writes(), [f"flash:w:{BUNDLE / ARTIFACTS[variant]}:i"])
                self.assert_board_holds(BUNDLE, variant)
                self.assertEqual(write[write.index("-p") + 1], "attiny841")
                self.assertEqual(write[write.index("-c") + 1], "RasPi")
                config = Path(str(self.log) + ".conf").read_text()
                self.assertIn("# base avrdude.conf", config)
                self.assertIn('id = "RasPi";', config)
                self.assertIn("reset = 12;", config)

    def test_no_session_leaves_avrdude_safemode_on(self):
        # Safemode on a terminal offers to rewrite fuses after a flaky read; these scripts never touch fuses.
        self.board_runs(OLDER, "mini")
        self.run_script("check.sh", "--mini", str(BUNDLE))
        self.run_script("flash.sh", "-y", str(BUNDLE), "mini")
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        self.assertTrue(all("-u" in call for call in calls), calls)

    def test_corrupt_image_is_never_flashed(self):
        self.board_runs(OLDER, "standard")
        copy = self.root / BUNDLE.name
        shutil.copytree(BUNDLE, copy)
        hex_path = copy / "WittyPi4.ino.hex"
        hex_path.write_bytes(hex_path.read_bytes().replace(b":", b";", 1))
        result = self.run_script("flash.sh", "-y", str(copy), "standard")
        self.assertNotEqual(result.returncode, 0)
        self.assert_no_avrdude()

    def test_unconfirmed_flash_is_refused(self):
        self.board_runs(OLDER, "standard")
        for reply in ("", "mini\n", "yes\n"):
            with self.subTest(reply=reply):
                result = self.run_script("flash.sh", str(BUNDLE), "standard", stdin=reply)
                self.assertNotEqual(result.returncode, 0)
                self.assert_nothing_flashed()

    def test_typed_variant_confirms(self):
        self.board_runs(OLDER, "standard")
        result = self.run_script("flash.sh", str(BUNDLE), "standard", stdin="standard\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [f"flash:w:{BUNDLE / 'WittyPi4.ino.hex'}:i"])

    def test_bad_arguments_are_rejected(self):
        for args in (("-y", str(BUNDLE), "pico"), ("-y", "--bogus", str(BUNDLE), "mini"), ("-y", str(BUNDLE))):
            with self.subTest(args=args):
                result = self.run_script("flash.sh", *args)
                self.assertEqual(result.returncode, 2)
                self.assert_no_avrdude()

    def test_other_variants_image_aborts_even_when_confirmed(self):
        self.board_runs(OLDER, "mini")
        for args, stdin in (("-y", ""), ("", "standard\n")):
            with self.subTest(args=args):
                result = self.run_script("flash.sh", *filter(None, (args, str(BUNDLE), "standard")), stdin=stdin)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("board runs the mini image, not standard", result.stderr)
                self.assert_nothing_flashed()

    def test_force_overrides_the_mismatch_but_not_the_typed_confirmation(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("flash.sh", "--force", str(BUNDLE), "standard", stdin="")
        self.assertNotEqual(result.returncode, 0)
        self.assert_nothing_flashed()
        result = self.run_script("flash.sh", "--force", str(BUNDLE), "standard", stdin="standard\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("replacing the mini image with standard", result.stderr)
        self.assert_board_holds(BUNDLE, "standard")

    def test_yes_with_force_flashes_without_asking(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("flash.sh", "-y", "--force", str(BUNDLE), "standard")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_board_holds(BUNDLE, "standard")

    def test_yes_alone_refuses_a_board_that_is_not_a_released_image_of_the_variant(self):
        for label, image in (("unknown", b"\x01" * image_id.FLASH_BYTES), ("blank", b"\xff" * image_id.FLASH_BYTES)):
            with self.subTest(board=label):
                self.log.unlink(missing_ok=True)
                self.board_flash(image)
                result = self.run_script("flash.sh", "-y", str(BUNDLE), "mini")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refusing -y", result.stderr)
                self.assertIn("--force", result.stderr)
                self.assert_nothing_flashed()
                result = self.run_script("flash.sh", str(BUNDLE), "mini", stdin="mini\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_board_holds(BUNDLE, "mini")
                self.board_flash(image)
                result = self.run_script("flash.sh", "-y", "--force", str(BUNDLE), "mini")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_board_holds(BUNDLE, "mini")

    def test_unreadable_board_is_never_flashed(self):
        result = self.run_script("flash.sh", "-y", "--force", str(BUNDLE), "standard")
        self.assertNotEqual(result.returncode, 0)
        self.assert_nothing_flashed()
        self.assertIn("RESET (GPIO 12)", result.stderr)

    def test_a_link_that_drops_during_the_read_is_never_flashed(self):
        self.board_runs(OLDER, "mini")
        for drops in ("dead", "glitch"):
            with self.subTest(drops=drops):
                self.log.unlink(missing_ok=True)
                self.env["FAKE_LINK_DROPS"] = drops
                result = self.run_script("flash.sh", "-y", "--force", str(BUNDLE), "mini")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(self.calls()), 1)
                self.assert_nothing_flashed()


class UpdateFirmwareTests(FakeAvrdudeTestCase):
    """updatefirmware.sh resolves bundle and variant, then delegates to flash.sh."""

    def test_variant_is_required(self):
        self.board_runs(OLDER, "standard")
        result = self.run_script("updatefirmware.sh", "-y")
        self.assertEqual(result.returncode, 2)
        self.assertIn("variant is required", result.stderr)
        self.assert_no_avrdude()

    def test_flag_selects_image_from_newest_bundle(self):
        tree = self.staged_tree()
        for variant in ("standard", "mini", "l3v7"):
            with self.subTest(variant=variant):
                self.log.unlink(missing_ok=True)
                self.board_runs(OLDER, variant)
                result = self.run_staged(tree, "updatefirmware.sh", f"--{variant}", "-y")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.writes(), [f"flash:w:{tree / 'release' / BUNDLE.name / ARTIFACTS[variant]}:i"])

    def test_explicit_release_dir_overrides_newest(self):
        self.board_runs(BUNDLE, "l3v7")
        result = self.run_script("updatefirmware.sh", "-y", "--l3v7", str(OLDER))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [f"flash:w:{OLDER / 'WittyPi4_L3V7.ino.hex'}:i"])

    def test_mini_still_needs_typed_confirmation(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("updatefirmware.sh", "--mini", str(BUNDLE), stdin="standard\n")
        self.assertNotEqual(result.returncode, 0)
        self.assert_nothing_flashed()

    def test_standard_flag_on_a_mini_board_is_refused_and_force_is_passed_through(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("updatefirmware.sh", "-y", "--standard", str(BUNDLE))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("board runs the mini image, not standard", result.stderr)
        self.assert_nothing_flashed()
        result = self.run_script("updatefirmware.sh", "--force", "--standard", str(BUNDLE), stdin="standard\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [f"flash:w:{BUNDLE / 'WittyPi4.ino.hex'}:i"])

    def test_conflicting_or_unknown_options_are_rejected(self):
        for args in (("--mini", "--l3v7"), ("--pico",), ("--standard", str(BUNDLE), str(OLDER))):
            with self.subTest(args=args):
                result = self.run_script("updatefirmware.sh", "-y", *args)
                self.assertEqual(result.returncode, 2)
                self.assert_no_avrdude()


class OneClickTests(FakeAvrdudeTestCase):
    """check_and_update_firmware.sh: check, flash, verify, and never ask (stdin is always empty)."""

    SCRIPT = "check_and_update_firmware.sh"

    def test_updates_an_older_board_in_check_flash_verify_order(self):
        for variant in ("standard", "mini", "l3v7"):
            with self.subTest(variant=variant):
                self.log.unlink(missing_ok=True)
                self.board_runs(OLDER, variant)
                result = self.run_script(self.SCRIPT, f"--{variant}", str(BUNDLE))
                self.assertEqual(result.returncode, 0, result.stderr)
                sessions = [any(a.startswith("flash:w:") for a in call) for call in self.calls()]
                self.assertEqual(sessions, [False, False, True, False])  # check, flash.sh's read, write, verify
                self.assertEqual(self.writes(), [f"flash:w:{BUNDLE / ARTIFACTS[variant]}:i"])
                self.assert_board_holds(BUNDLE, variant)
                self.assertLess(result.stdout.index("==> check"), result.stdout.index("==> flash"))
                self.assertLess(result.stdout.index("==> flash"), result.stdout.index("==> verify"))
                self.assertIn(f"Done: the {variant} board now runs {BUNDLE.name}", result.stdout)
                self.assertIn(f"board   : {variant} image, firmware revision", result.stdout)

    def test_board_that_already_holds_the_image_is_left_alone(self):
        for variant in ("standard", "mini"):
            with self.subTest(variant=variant):
                self.log.unlink(missing_ok=True)
                self.board_runs(BUNDLE, variant)
                result = self.run_script(self.SCRIPT, f"--{variant}", str(BUNDLE))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(self.calls()), 1)
                self.assert_nothing_flashed()
                self.assertIn("Up to date", result.stdout)

    def test_default_bundle_is_newest(self):
        tree = self.staged_tree()
        self.board_runs(OLDER, "mini")
        result = self.run_staged(tree, self.SCRIPT, "--mini")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [f"flash:w:{tree / 'release' / BUNDLE.name / 'WittyPi4_Mini.ino.hex'}:i"])

    def test_another_variants_image_is_refused_unless_forced(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script(self.SCRIPT, "--standard", str(BUNDLE))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("board runs the mini image, not standard", result.stderr)
        self.assertNotIn("Done:", result.stdout)
        self.assert_nothing_flashed()
        result = self.run_script(self.SCRIPT, "--force", "--standard", str(BUNDLE))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_board_holds(BUNDLE, "standard")

    def test_unrecognized_or_blank_board_is_refused_unless_forced(self):
        for label, image in (("unknown", b"\x01" * image_id.FLASH_BYTES), ("blank", b"\xff" * image_id.FLASH_BYTES)):
            with self.subTest(board=label):
                self.log.unlink(missing_ok=True)
                self.board_flash(image)
                result = self.run_script(self.SCRIPT, "--mini", str(BUNDLE))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--force", result.stderr)
                self.assert_nothing_flashed()
                result = self.run_script(self.SCRIPT, "--force", "--mini", str(BUNDLE))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_board_holds(BUNDLE, "mini")

    def test_a_board_with_uugear_factory_firmware_is_updated_without_force(self):
        # A new standard board read as UUGear's revision-5 image (vendor commit a8f6bd5) and was refused
        # without --force while that image was missing from the tables.
        self.board_flash(uugear_image(self, "a8f6bd5", "standard"))
        result = self.run_script(self.SCRIPT, "--standard", str(BUNDLE))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("board   : standard image, UUGear firmware revision 5", result.stdout)
        self.assert_board_holds(BUNDLE, "standard")
        self.log.unlink()
        self.board_flash(uugear_image(self, "a8f6bd5", "mini"))
        result = self.run_script(self.SCRIPT, "--standard", str(BUNDLE))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("board runs the mini image, not standard", result.stderr)
        self.assert_nothing_flashed()

    def test_unreadable_board_changes_nothing(self):
        result = self.run_script(self.SCRIPT, "--standard", str(BUNDLE))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot check the board", result.stderr)
        self.assert_nothing_flashed()

    def test_a_link_that_drops_in_the_check_is_not_taken_for_a_board_to_flash(self):
        self.board_runs(OLDER, "mini")
        for drops in ("dead", "glitch"):
            with self.subTest(drops=drops):
                self.log.unlink(missing_ok=True)
                self.env["FAKE_LINK_DROPS"] = drops
                result = self.run_script(self.SCRIPT, "--force", "--mini", str(BUNDLE))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot check the board", result.stderr)
                self.assert_nothing_flashed()

    def test_a_flash_that_does_not_verify_is_never_reported_as_done(self):
        self.board_runs(OLDER, "standard")
        self.env["FAKE_WRITE_CORRUPTS"] = "1"
        result = self.run_script(self.SCRIPT, "--standard", str(BUNDLE))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not hold", result.stderr)
        self.assertNotIn("Done:", result.stdout)

    def test_corrupt_bundle_stops_before_the_board_is_touched(self):
        copy = self.root / BUNDLE.name
        shutil.copytree(BUNDLE, copy)
        hex_path = copy / "WittyPi4.ino.hex"
        hex_path.write_bytes(hex_path.read_bytes().replace(b":", b";", 1))
        self.board_runs(OLDER, "standard")
        result = self.run_script(self.SCRIPT, "--standard", str(copy))
        self.assertNotEqual(result.returncode, 0)
        self.assert_no_avrdude()

    def test_variant_is_required_and_bad_arguments_are_rejected(self):
        for args in ((), ("--force",), ("--mini", "--l3v7"), ("--pico",), ("--standard", str(BUNDLE), str(OLDER)), ("-y", "--standard")):
            with self.subTest(args=args):
                result = self.run_script(self.SCRIPT, *args)
                self.assertEqual(result.returncode, 2)
                self.assert_no_avrdude()


if __name__ == "__main__":
    unittest.main()
