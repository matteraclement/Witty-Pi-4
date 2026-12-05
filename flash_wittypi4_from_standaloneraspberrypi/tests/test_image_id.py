"""image_id.py: HEX -> flash image, fingerprint table, and identifying a raw flash read."""

from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

FLASH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FLASH))
sys.path.insert(0, str(FLASH.parent / "tools"))
import image_id  # noqa: E402
import release  # noqa: E402

BUNDLES = sorted((FLASH.parent / "release").glob("wp4-*"), key=image_id.natural_key)
TABLE = FLASH / "known-images.tsv"
VENDOR_TABLE = FLASH / "vendor-images.tsv"
UUGEAR_HEX = {"standard": "Firmware/WittyPi4/WittyPi4.ino.hex", "mini": "Firmware/WittyPi4/WittyPi4_Mini.ino.hex",
              "l3v7": "Firmware/WittyPi4_L3V7/WittyPi4_L3V7.ino.hex"}


def record(address, kind, payload=b""):
    body = bytes([len(payload), address >> 8, address & 255, kind]) + payload
    return (":" + (body + bytes([-sum(body) % 256])).hex().upper()).encode()


def ihex(*records):
    return b"\n".join(records) + b"\n"


class HexImageTests(unittest.TestCase):
    def test_data_lands_at_its_address_and_the_rest_is_erased(self):
        image, covered = image_id.hex_image(ihex(
            record(0, 0, b"\x01\x02"), record(8190, 0, b"\xaa\xbb"), record(0, 1)))
        self.assertEqual(len(image), 8192)
        self.assertEqual((image[:2], image[2], image[8190:]), (b"\x01\x02", 0xFF, b"\xaa\xbb"))
        self.assertEqual(covered, 4)

    def test_malformed_hex_is_rejected(self):
        good = record(0, 0, b"\x01")
        broken = bytearray(good)
        broken[-1] = ord("0") if broken[-1] != ord("0") else ord("1")
        cases = {
            "checksum": ihex(bytes(broken), record(0, 1)),
            "no EOF": ihex(good),
            "data after EOF": ihex(record(0, 1), good),
            "beyond flash": ihex(record(8191, 0, b"\x01\x02"), record(0, 1)),
            "extended address": ihex(record(0, 4, b"\x00\x01"), record(0, 1)),
            "not hex": b":zz\n",
        }
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(image_id.ImageError):
                image_id.hex_image(data)

    def test_every_released_image_covers_exactly_the_manifest_data_bytes(self):
        # release.intel_hex is the release tool's own validator: an independent oracle for the parser.
        for bundle in BUNDLES:
            manifest = json.loads((bundle / "release-manifest.json").read_text())
            for variant in manifest["variants"]:
                with self.subTest(bundle=bundle.name, variant=variant["name"]):
                    data = (bundle / variant["artifact"]).read_bytes()
                    _, covered = image_id.hex_image(data)
                    self.assertEqual(covered, release.intel_hex(data)["data_bytes"])
                    self.assertEqual(covered, variant["flash"]["data_bytes"])


class KnownImagesTests(unittest.TestCase):
    def test_committed_table_matches_every_bundle_in_release(self):
        self.assertEqual(
            TABLE.read_text(), image_id.table(BUNDLES),
            "known-images.tsv is stale: python3 flash_wittypi4_from_standaloneraspberrypi/image_id.py "
            "table release/wp4-*/ > flash_wittypi4_from_standaloneraspberrypi/known-images.tsv")

    def test_standard_and_mini_of_one_release_are_told_apart(self):
        rows = [line.split("\t") for line in TABLE.read_text().splitlines() if not line.startswith("#")]
        by_release = {}
        for digest, variant, _, _, name in rows:
            by_release.setdefault(name, {})[variant] = digest
        for name, variants in by_release.items():
            with self.subTest(release=name):
                self.assertEqual(sorted(variants), ["l3v7", "mini", "standard"])
                self.assertEqual(len(set(variants.values())), 3)

    def test_identical_images_in_two_bundles_make_one_row(self):
        same = [b for b in BUNDLES if b.name.startswith("wp4-4.23-fw9-")]
        if len(same) != 2:
            self.skipTest("the two byte-identical fw9 bundles are not both present")
        rows = [line for line in image_id.table(same).splitlines() if not line.startswith("#")]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(same[0].name in row for row in rows))


class IdentifyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "flash.bin"

    def identify(self, image):
        self.path.write_bytes(image)
        return image_id.identify(self.path, TABLE, VENDOR_TABLE)

    def test_released_image_is_named_with_variant_and_revision(self):
        newest = BUNDLES[-1]
        manifest = json.loads((newest / "release-manifest.json").read_text())
        for variant in manifest["variants"]:
            image, _ = image_id.hex_image((newest / variant["artifact"]).read_bytes())
            kind, name, text = self.identify(image)
            self.assertEqual((kind, name), ("match", variant["name"]))
            self.assertIn(f"firmware revision {manifest['compatibility']['nominal_revision']}", text)
            self.assertIn(newest.name, text)

    def test_every_uugear_image_is_named_from_the_hex_its_commit_published(self):
        # vendor-images.tsv is checked against git history: each row's commit holds that variant's HEX.
        vendor = image_id.read_table(VENDOR_TABLE, columns=4)
        self.assertFalse(vendor.keys() & image_id.read_table(TABLE).keys(), "a released image is named by its release")
        for digest, (variant, revision, commit) in vendor.items():
            with self.subTest(commit=commit[:7], variant=variant):
                try:
                    data = subprocess.run(["git", "-C", str(FLASH.parent), "show", f"{commit}:{UUGEAR_HEX[variant]}"],
                                          capture_output=True, check=True).stdout
                except (OSError, subprocess.CalledProcessError):
                    self.skipTest("needs the repository's git history (UUGear commits)")
                image, _ = image_id.hex_image(data)
                self.assertEqual(image_id.fingerprint(image), digest)
                kind, name, text = self.identify(image.rstrip(b"\xff"))
                self.assertEqual((kind, name), ("match", variant))
                self.assertIn(f"UUGear firmware revision {revision} (vendor commit {commit[:7]})", text)

    def test_one_changed_byte_is_not_recognized(self):
        image, _ = image_id.hex_image((BUNDLES[-1] / "WittyPi4_Mini.ino.hex").read_bytes())
        changed = bytearray(image)
        changed[0] ^= 1
        kind, name, text = self.identify(bytes(changed))
        self.assertEqual((kind, name), ("unknown", "-"))
        self.assertIn("sha256 ", text)

    def test_every_released_image_is_named_from_a_trimmed_read(self):
        # avrdude 6.3 returns the flash without its trailing 0xFF bytes: a real fw7 board read as 8190 bytes.
        for bundle in BUNDLES:
            manifest = json.loads((bundle / "release-manifest.json").read_text())
            for variant in manifest["variants"]:
                with self.subTest(bundle=bundle.name, variant=variant["name"]):
                    image, _ = image_id.hex_image((bundle / variant["artifact"]).read_bytes())
                    self.assertLess(len(image.rstrip(b"\xff")), len(image))
                    kind, name, _ = self.identify(image.rstrip(b"\xff"))
                    self.assertEqual((kind, name), ("match", variant["name"]))

    def test_blank_flash_is_not_a_variant(self):
        for read in (b"", b"\xff" * 8192):
            with self.subTest(length=len(read)):
                self.assertEqual(self.identify(read)[:2], ("blank", "-"))

    def test_a_read_longer_than_the_flash_is_an_error(self):
        with self.assertRaises(image_id.ImageError):
            self.identify(b"\xff" * 8193)


class MatchesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.flash = Path(self.temporary.name) / "flash.bin"
        self.hex = BUNDLES[-1] / "WittyPi4_Mini.ino.hex"
        self.image, _ = image_id.hex_image(self.hex.read_bytes())

    def matches(self, read):
        self.flash.write_bytes(read)
        return image_id.matches(self.flash, self.hex)

    def test_the_image_and_its_trimmed_read_match(self):
        self.assertTrue(self.matches(self.image))
        self.assertLess(len(self.image.rstrip(b"\xff")), len(self.image))
        self.assertTrue(self.matches(self.image.rstrip(b"\xff")))

    def test_any_difference_is_a_mismatch(self):
        # What a half-written board looked like: whole pages erased, a byte off, data past the image.
        erased_page = bytearray(self.image)
        erased_page[0xA70:0xA80] = b"\xff" * 16
        wrong_byte = bytearray(self.image)
        wrong_byte[0xB40] ^= 0x0A
        extra = bytearray(self.image)
        extra[8191] = 0x00
        for label, read in (("erased page", erased_page), ("wrong byte", wrong_byte), ("data past the image", extra),
                            ("blank", b"")):
            with self.subTest(read=label):
                self.assertFalse(self.matches(bytes(read)))

    def test_a_read_longer_than_the_flash_is_an_error(self):
        with self.assertRaises(image_id.ImageError):
            self.matches(b"\xff" * 8193)


if __name__ == "__main__":
    unittest.main()
