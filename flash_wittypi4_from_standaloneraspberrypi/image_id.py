#!/usr/bin/env python3
"""Name the Witty Pi 4 image a board runs, from a raw ATtiny841 flash read.

  image_id.py identify FLASH.bin known-images.tsv vendor-images.tsv
                                                    one line: kind TAB variant TAB description
  image_id.py matches FLASH.bin IMAGE.hex           yes if the flash read equals the HEX image, else no
  image_id.py table BUNDLE...                       known-images.tsv content for those bundles

The fingerprint is the SHA-256 of the whole 8192-byte flash with unwritten bytes as 0xFF,
which is what the chip holds after `avrdude -U flash:w:<hex>` (chip erase, then write).
avrdude 6.3 drops trailing 0xFF bytes from a flash read (observed on a real board: 8190
bytes for an 8190-byte image; a blank chip is expected to read as an empty file, not yet
observed), so a shorter read is padded back with 0xFF. known-images.tsv names the images of
the release bundles; vendor-images.tsv names the images UUGear published in this repository's
history before them (what a board never flashed with a bundle holds: one standard board read
as UUGear revision 5). Any other image (an unreleased build) is "unknown".
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

FLASH_BYTES = 8192  # ATtiny841; equals capacity_bytes in every release manifest
ERASED = 0xFF
TABLE_HEADER = "# sha256 of the 8192-byte flash image\tvariant\trevision\tsoftware\trelease"


class ImageError(Exception):
    pass


def hex_image(data):
    """Intel HEX bytes -> (flash image padded with 0xFF, number of data bytes)."""
    image = bytearray([ERASED]) * FLASH_BYTES
    covered = 0
    eof = False
    for number, line in enumerate(data.decode("ascii").splitlines(), 1):
        if eof:
            raise ImageError(f"Intel HEX data after EOF at line {number}")
        if re.fullmatch(r":(?:[0-9A-Fa-f]{2})+", line) is None:
            raise ImageError(f"invalid Intel HEX record at line {number}")
        record = bytes.fromhex(line[1:])
        if len(record) < 5 or len(record) != record[0] + 5 or sum(record) % 256:
            raise ImageError(f"invalid Intel HEX length or checksum at line {number}")
        size, address, kind = record[0], (record[1] << 8) | record[2], record[3]
        if kind == 0:
            if address + size > FLASH_BYTES:
                raise ImageError(f"Intel HEX exceeds the {FLASH_BYTES}-byte flash at line {number}")
            image[address:address + size] = record[4:-1]
            covered += size
        elif kind == 1:
            eof = True
        else:
            raise ImageError(f"unsupported Intel HEX record type {kind} at line {number}")
    if not eof:
        raise ImageError("Intel HEX has no EOF record")
    return bytes(image), covered


def fingerprint(image):
    return hashlib.sha256(image).hexdigest()


def natural_key(path):
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", path.name)]


def table(bundles):
    """One row per distinct (image, variant); the earliest bundle that holds an image names it."""
    owner = {}
    rows = []
    for bundle in sorted((Path(b) for b in bundles), key=natural_key):
        manifest = json.loads((bundle / "release-manifest.json").read_text())
        for variant in manifest["variants"]:
            image, _ = hex_image((bundle / variant["artifact"]).read_bytes())
            digest = fingerprint(image)
            if owner.setdefault(digest, variant["name"]) != variant["name"]:
                raise ImageError(f"{bundle.name}: image {digest} is both {owner[digest]} and {variant['name']}")
            if any(row[0] == digest for row in rows):
                continue
            rows.append((digest, variant["name"], str(manifest["compatibility"]["nominal_revision"]),
                         manifest["software_version"], manifest["release_name"]))
    return "\n".join([TABLE_HEADER] + ["\t".join(row) for row in rows]) + "\n"


def read_table(path, columns=5):
    """{sha256: the other fields} of a fingerprint table whose rows have that many columns."""
    known = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != columns or re.fullmatch(r"[0-9a-f]{64}", fields[0]) is None:
            raise ImageError(f"{path}:{number}: malformed row")
        known[fields[0]] = tuple(fields[1:])
    return known


def read_flash(path):
    """A raw flash read padded back to the whole 8192 bytes with 0xFF."""
    flash = Path(path).read_bytes()
    if len(flash) > FLASH_BYTES:
        raise ImageError(f"expected at most {FLASH_BYTES} bytes of flash, read {len(flash)}")
    return flash.ljust(FLASH_BYTES, bytes([ERASED]))


def matches(flash_path, hex_path):
    """The flash read equals the whole image the HEX leaves on a chip (unwritten bytes are 0xFF)."""
    return read_flash(flash_path) == hex_image(Path(hex_path).read_bytes())[0]


def identify(flash_path, table_path, vendor_path):
    """(kind, variant, description): kind is match, blank or unknown; variant is '-' unless match."""
    flash = read_flash(flash_path)
    if flash == bytes([ERASED]) * FLASH_BYTES:
        return "blank", "-", "flash is blank (erased)"
    digest = fingerprint(flash)
    known = read_table(table_path)
    if digest in known:
        variant, revision, software, release = known[digest]
        return "match", variant, f"{variant} image, firmware revision {revision} (software {software}, {release})"
    vendor = read_table(vendor_path, columns=4)
    if digest in vendor:
        variant, revision, commit = vendor[digest]
        return "match", variant, f"{variant} image, UUGear firmware revision {revision} (vendor commit {commit[:7]})"
    return "unknown", "-", f"image not recognized (sha256 {digest})"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("identify")
    find.add_argument("flash")
    find.add_argument("table")
    find.add_argument("vendor")
    same = commands.add_parser("matches")
    same.add_argument("flash")
    same.add_argument("hex")
    rows = commands.add_parser("table")
    rows.add_argument("bundles", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "identify":
            print("\t".join(identify(args.flash, args.table, args.vendor)))
        elif args.command == "matches":
            print("yes" if matches(args.flash, args.hex) else "no")
        else:
            sys.stdout.write(table(args.bundles))
    except (ImageError, OSError, KeyError, ValueError) as exc:
        print(f"image_id: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
