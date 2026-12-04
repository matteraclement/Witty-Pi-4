"""Flash scripts against a fake avrdude: no GPIO, no hardware, no root."""

import os
from pathlib import Path
import re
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

# Logs every call (arguments, then a separator line). A raw flash read copies $FAKE_BOARD_IMAGE
# (nothing is written when it is unset, like a failed read); a verify fails when $FAKE_VERIFY_FAILS is set.
FAKE_AVRDUDE = """#!/bin/bash
{ printf '%s\\n' "$@"; echo =====; } >> "$FAKE_AVRDUDE_LOG"
status=0
while [ "$#" -gt 0 ]; do
  case $1 in
    -C) cp "$2" "$FAKE_AVRDUDE_LOG.conf" ;;
    -U)
      case $2 in
        flash:r:*) spec=${2#flash:r:}; [ -z "${FAKE_BOARD_IMAGE:-}" ] || cp "$FAKE_BOARD_IMAGE" "${spec%:*}" ;;
        lfuse:r:*) spec=${2#lfuse:r:}; printf '\\xe2' > "${spec%:*}" ;;
        hfuse:r:*) spec=${2#hfuse:r:}; printf '\\xdf' > "${spec%:*}" ;;
        efuse:r:*) spec=${2#efuse:r:}; printf '\\xff' > "${spec%:*}" ;;
        flash:v:*) [ -z "${FAKE_VERIFY_FAILS:-}" ] || status=1 ;;
      esac
      ;;
  esac
  shift
done
exit $status
"""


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
        self.env = dict(
            os.environ,
            AVRDUDE_CMD=str(fake),
            AVRDUDE_BASE_CONF=str(base),
            FAKE_AVRDUDE_LOG=str(self.log),
        )
        self.env.pop("FAKE_BOARD_IMAGE", None)

    def board_runs(self, bundle, variant):
        """The board's flash holds that release's image of that variant."""
        image, _ = image_id.hex_image((bundle / ARTIFACTS[variant]).read_bytes())
        self.board_flash(image)

    def board_flash(self, image):
        # avrdude 6.3 drops trailing 0xFF bytes from a flash read (seen on a real board: an
        # 8190-byte image read back as 8190 bytes), so a blank chip reads as an empty file.
        path = self.root / "board.bin"
        path.write_bytes(image.rstrip(b"\xff"))
        self.env["FAKE_BOARD_IMAGE"] = str(path)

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

    def test_names_the_image_with_one_read_only_session(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("check.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        (args,) = self.calls()
        self.assertEqual(args[args.index("-p") + 1], "attiny841")
        self.assertEqual(args[args.index("-c") + 1], "RasPi")
        operations = [args[i + 1] for i, a in enumerate(args) if a == "-U"]
        self.assertEqual([op.split(":")[:2] for op in operations],
                         [["flash", "r"], ["lfuse", "r"], ["hfuse", "r"], ["efuse", "r"]])
        self.assertRegex(operations[0], r"^flash:r:.*board\.bin:r$")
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
        self.assertIn("did not read the board's flash", result.stderr)

    def test_variant_flag_reads_and_verifies_in_one_session(self):
        for variant in ("standard", "mini", "l3v7"):
            with self.subTest(variant=variant):
                self.log.unlink(missing_ok=True)
                self.board_runs(BUNDLE, variant)
                result = self.run_script("check.sh", f"--{variant}", str(BUNDLE))
                self.assertEqual(result.returncode, 0, result.stderr)
                (args,) = self.calls()
                operations = [args[i + 1] for i, a in enumerate(args) if a == "-U"]
                self.assertEqual([op.split(":")[:2] for op in operations],
                                 [["flash", "r"], ["lfuse", "r"], ["hfuse", "r"], ["efuse", "r"], ["flash", "v"]])
                self.assertRegex(operations[0], r"^flash:r:.*board\.bin:r$")
                self.assertEqual(operations[-1], f"flash:v:{BUNDLE / ARTIFACTS[variant]}:i")
                self.assertNotIn("-e", args)
                self.assertIn(f"board   : {variant} image, firmware revision", result.stdout)

    def test_failed_verify_still_says_what_the_board_runs(self):
        self.board_runs(BUNDLE, "standard")
        self.env["FAKE_VERIFY_FAILS"] = "1"
        result = self.run_script("check.sh", "--mini", str(BUNDLE))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("board   : standard image", result.stdout)

    def test_default_bundle_is_newest(self):
        tree = self.staged_tree()
        self.board_runs(OLDER, "mini")
        result = self.run_staged(tree, "check.sh", "--mini")
        self.assertEqual(result.returncode, 0, result.stderr)
        (args,) = self.calls()
        self.assertIn(f"flash:v:{tree / 'release' / BUNDLE.name / 'WittyPi4_Mini.ino.hex'}:i", args)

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
                self.assertEqual(write[write.index("-p") + 1], "attiny841")
                self.assertEqual(write[write.index("-c") + 1], "RasPi")
                config = Path(str(self.log) + ".conf").read_text()
                self.assertIn("# base avrdude.conf", config)
                self.assertIn('id = "RasPi";', config)
                self.assertIn("reset = 12;", config)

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

    def test_force_flashes_other_variant_only_after_typed_confirmation(self):
        self.board_runs(OLDER, "mini")
        result = self.run_script("flash.sh", "-y", "--force", str(BUNDLE), "standard")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing -y", result.stderr)
        self.assert_nothing_flashed()
        result = self.run_script("flash.sh", "--force", str(BUNDLE), "standard", stdin="standard\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("replacing the mini image with standard", result.stderr)
        self.assertEqual(self.writes(), [f"flash:w:{BUNDLE / 'WittyPi4.ino.hex'}:i"])

    def test_unrecognized_or_blank_board_cannot_skip_the_confirmation(self):
        for label, image in (("unknown", b"\x01" * image_id.FLASH_BYTES), ("blank", b"\xff" * image_id.FLASH_BYTES)):
            with self.subTest(board=label):
                self.log.unlink(missing_ok=True)
                self.board_flash(image)
                result = self.run_script("flash.sh", "-y", str(BUNDLE), "mini")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refusing -y", result.stderr)
                self.assert_nothing_flashed()
                result = self.run_script("flash.sh", str(BUNDLE), "mini", stdin="mini\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.writes(), [f"flash:w:{BUNDLE / 'WittyPi4_Mini.ino.hex'}:i"])

    def test_unreadable_board_is_never_flashed(self):
        result = self.run_script("flash.sh", "-y", str(BUNDLE), "standard")
        self.assertNotEqual(result.returncode, 0)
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


if __name__ == "__main__":
    unittest.main()
