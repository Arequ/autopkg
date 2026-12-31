#!/usr/local/autopkg/python
"""Find the volumes on a disk image the way macOS does, from the disk itself.

A disk image also has a list of its parts, with a label for each of them.
macOS mounts what the partition map on the disk says, and 7-Zip goes by the labels.
Anyone can change the labels, so nothing here depends on them.
"""

import os
import plistlib
import struct
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from xml.parsers.expat import ExpatError

_SECTOR = 512
_TRAILER = 512
_MAX_LIST_SIZE = 64 * 1024**2
_MAX_PARTITIONS = 256
# As far as the first bytes of a volume say what it is.
_START = 64 * 1024
_ZEROS, _RAW, _IGNORED, _COMMENT, _END = 0, 1, 2, 0x7FFFFFFE, 0xFFFFFFFF
_EFI_SYSTEM = bytes.fromhex("28732ac11ff8d211ba4b00a0c93ec93b")


class LayoutError(Exception):
    """Raised for a disk image whose parts cannot be made out."""


@dataclass(frozen=True)
class FoundVolume:
    start: int
    kind: str


@dataclass(frozen=True)
class Part:
    """A part of a disk image, by where it is on the disk."""

    start: int
    size: int


# Reads size bytes at an offset of the disk. Returns fewer at the end of the disk.
Reader = Callable[[int, int], bytes]


def image_parts(path: str) -> list[Part] | None:
    """Return the parts of a disk image in the order it lists them.

    Returns None for a file that is the disk itself.
    """
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size < _TRAILER:
            return None
        f.seek(size - _TRAILER)
        trailer = f.read(_TRAILER)
        if trailer[:4] != b"koly":
            return None
        offset, length = struct.unpack_from(">QQ", trailer, 0xD8)
        if not length or length > _MAX_LIST_SIZE or offset + length > size - _TRAILER:
            raise LayoutError("The disk image has no valid list of its parts")
        f.seek(offset)
        listing = f.read(length)
    # Programs differ in which one they use if there are two.
    if (
        any(
            listing.count(b"<key>%s</key>" % k) != 1
            for k in (b"blkx", b"resource-fork")
        )
        or b"<!--" in listing
        or b"<![CDATA[" in listing
    ):
        raise LayoutError("The disk image's list of its parts is ambiguous")
    try:
        tables = plistlib.loads(listing)["resource-fork"]["blkx"]
        parts = [_part(table["Data"]) for table in tables]
    except (ExpatError, ValueError, KeyError, TypeError, struct.error) as err:
        raise LayoutError(f"Cannot read the disk image's parts: {err}") from err
    end = 0
    for part in sorted(parts, key=lambda part: part.start):
        if part.start < end:
            raise LayoutError("The disk image has parts that overlap")
        end = part.start + part.size
    return parts


def _part(table: bytes) -> Part:
    magic, _, first, sectors = struct.unpack_from(">4sIQQ", table)
    (count,) = struct.unpack_from(">I", table, 200)
    if magic != b"mish" or len(table) < 204 + count * 40:
        raise LayoutError("The disk image has a part that is not valid")
    end = 0
    for number in range(count):
        kind, _, start, length = struct.unpack_from(">IIQQ", table, 204 + number * 40)
        if kind == _END:
            break
        if kind == _COMMENT:
            continue
        if start != end:
            raise LayoutError("The disk image has a part with gaps or overlaps")
        end += length
    if end != sectors:
        raise LayoutError("The disk image has a part with the wrong size")
    return Part(first * _SECTOR, sectors * _SECTOR)


def find_volumes(read: Reader, parts: Iterable[Part] = ()) -> list[FoundVolume]:
    """Return the volumes that macOS could mount from a disk.

    Every place where a volume can start is looked at:
    where the partition maps say, where the image's parts are, and the start of the disk.
    """
    efi = set()
    starts = {0} | {part.start for part in parts}
    for find in (_guid_partitions, _apple_partitions, _mbr_partitions):
        for start, is_efi in find(read):
            starts.add(start)
            if is_efi:
                efi.add(start)
    found = []
    hidden = False
    for start in sorted(starts):
        kind = _volume_kind(read(start, _START))
        if kind == "FAT" and start in efi:
            # macOS does not mount it.
            hidden = True
        elif kind:
            found.append(FoundVolume(start, kind))
    if len(found) > 1 and found[0] == FoundVolume(0, "ISO"):
        # Discs made on a Mac have the same files twice, and macOS shows the other volume.
        del found[0]
    if hidden and any(volume.kind == "FAT" for volume in found):
        raise LayoutError("The disk image has more than one FAT volume")
    return found


def _volume_kind(start: bytes) -> str | None:
    if start[1024:1026] in (b"H+", b"HX", b"BD"):
        return "HFS"
    if start[32:36] == b"NXSB":
        return "APFS"
    if start[3:11] in (b"EXFAT   ", b"NTFS    "):
        return "FAT"
    if len(start) >= _SECTOR and start[0] in (0xE9, 0xEB):
        sector, cluster, _, fats = struct.unpack_from("<HBHB", start, 11)
        if sector in (512, 1024, 2048, 4096) and cluster and fats in (1, 2):
            if not cluster & (cluster - 1):
                return "FAT"
    if start[16 * 2048 + 1 : 16 * 2048 + 6] in (b"CD001", b"BEA01"):
        return "ISO"
    return None


def _guid_partitions(read: Reader) -> list[tuple[int, bool]]:
    header = read(_SECTOR, _SECTOR)
    is_protected = any(kind == 0xEE for kind, _ in _mbr_entries(read(0, _SECTOR)))
    if header[:8] != b"EFI PART":
        if is_protected:
            raise LayoutError("The disk image's partition map is damaged")
        return []
    size, checksum = struct.unpack_from("<II", header, 12)
    table, count, length, table_checksum = struct.unpack_from("<QIII", header, 72)
    if not 92 <= size <= _SECTOR or length != 128 or count > _MAX_PARTITIONS:
        raise LayoutError("The disk image's partition map is not valid")
    entries = read(table * _SECTOR, count * length)
    blank = header[:16] + bytes(4) + header[20:size]
    if zlib.crc32(blank) != checksum or zlib.crc32(entries) != table_checksum:
        # macOS would use the copy at the end of the disk.
        raise LayoutError("The disk image's partition map is damaged")
    found = []
    for at in range(0, len(entries), length):
        kind = entries[at : at + 16]
        if any(kind):
            (first,) = struct.unpack_from("<Q", entries, at + 32)
            found.append((first * _SECTOR, kind == _EFI_SYSTEM))
    return found


def _apple_partitions(read: Reader) -> list[tuple[int, bool]]:
    start = read(0, _SECTOR)
    if start[:2] != b"ER":
        return []
    sizes = {_SECTOR, int.from_bytes(start[2:4], "big")}
    found = []
    # Discs can have a map for each of two block sizes.
    for block in sizes & {512, 1024, 2048, 4096}:
        count = number = 1
        while number <= count:
            entry = read(number * block, _SECTOR)
            if entry[:2] != b"PM":
                break
            count, first = struct.unpack_from(">II", entry, 4)
            if count > _MAX_PARTITIONS:
                raise LayoutError("The disk image has too many partitions")
            found.append((first * block, False))
            number += 1
    return found


def _mbr_entries(sector: bytes) -> list[tuple[int, int]]:
    if sector[510:512] != b"\x55\xaa":
        return []
    entries = (struct.unpack_from("<4xB3xI", sector, at) for at in range(446, 510, 16))
    return [(kind, first * _SECTOR) for kind, first in entries if kind and first]


def _mbr_partitions(read: Reader) -> list[tuple[int, bool]]:
    found = []
    for kind, start in _mbr_entries(read(0, _SECTOR)):
        if kind in (0x05, 0x0F, 0x85) and _mbr_entries(read(start, _SECTOR)):
            raise LayoutError("The disk image has partitions inside of a partition")
        # In a protective map this is the partition map itself.
        found.append((start, kind == 0xEF))
    return found
