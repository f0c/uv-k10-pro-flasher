#!/usr/bin/env python3
"""Safe selective external-flash restore tool for UV-K10 Pro custom firmware.

Uses ONLY the custom firmware's raw external-flash commands (0x0514 handshake +
0x073A erase / 0x073C write / 0x073E CRC-32), which enforce firmware-side
protection of the factory calibration sector (0x020000-0x020FFF).

Never calls the stock 0x02C5 write command.

Safety guarantees:
  - Dry-run by default; requires --apply to erase or write anything.
  - Always skips protected sectors (0x020000-0x020FFF calibration,
    0x1FF000-0x1FFFFF stock device info) with no override flag.
  - Probes 0x073E before any write and aborts if the running firmware does not
    support ENABLE_FEAT_F4HWN_EXT_FLASH_RW.
  - Records calibration sector CRC-32 before and after restore to confirm it
    remained untouched.
  - Compares sector CRC-32 via 0x073E before erasing to skip unchanged sectors
    and verifies CRC-32 again after writing each sector.

Requires:
    pip install pyserial

Examples:
    # Preview what differs without writing (default dry-run)
    python3 restore_ext_flash.py --port /dev/cu.usbmodemXXXX backup.bin --region all

    # Check only (CRC-32 diff against the radio)
    python3 restore_ext_flash.py --port COM5 backup.bin --region stock --verify-only

    # Actually restore stock user/asset regions (calibration is always skipped)
    python3 restore_ext_flash.py --port COM5 backup.bin --region stock --apply

    # Restore a specific physical address range [start, end)
    python3 restore_ext_flash.py --port /dev/ttyACM0 backup.bin --range 0x000000:0x020000 --apply
"""

from __future__ import annotations

import argparse
import struct
import sys
import time
import zlib
from typing import Iterable, List, Optional, Tuple

try:
    import serial
except ImportError:
    print("Error: pyserial is required. Install it with: pip install pyserial", file=sys.stderr)
    sys.exit(2)


FLASH_TOTAL_4M = 0x400000
FLASH_TOTAL_2M = 0x200000
SECTOR_SIZE = 0x1000
RAW_CHUNK_SIZE = 128

CALIBRATION_BASE = 0x020000
DEVICE_INFO_BASE = 0x1FF000

# Always skipped regardless of requested ranges (no override provided).
PROTECTED_SECTORS = {
    CALIBRATION_BASE: "factory calibration (0x020000-0x020FFF)",
    DEVICE_INFO_BASE: "stock device info (0x1FF000-0x1FFFFF)",
}

REGION_PRESETS = {
    "stock-low": [(0x000000, 0x020000)],
    "stock-assets": [(0x050000, 0x0B0000)],
    "stock": [(0x000000, 0x020000), (0x021000, 0x030000), (0x050000, 0x0B0000)],
    "all": [(0x000000, FLASH_TOTAL_4M)],
}

OBFUSCATION = bytes([
    0x16, 0x6C, 0x14, 0xE6, 0x2E, 0x91, 0x0D, 0x40,
    0x21, 0x35, 0xD5, 0x40, 0x13, 0x03, 0xE9, 0x80,
])

MB_STATUS_NAMES = {
    0: "MB_OK",
    1: "MB_ERR_MAGIC",
    2: "MB_ERR_VERSION",
    3: "MB_ERR_NOT_COMMITTED",
    4: "MB_ERR_SIZE",
    5: "MB_ERR_CRC",
    6: "MB_ERR_SPI",
    7: "MB_ERR_SLOT",
    8: "MB_ERR_AUTH",
    9: "MB_ERR_RAM_LOAD",
    10: "MB_ERR_PROTECTED",
    11: "MB_ERR_MISMATCH",
}


def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def xor_obfuscate(data: bytes) -> bytes:
    return bytes(b ^ OBFUSCATION[i & 15] for i, b in enumerate(data))


def status_name(code: int) -> str:
    return MB_STATUS_NAMES.get(code, f"ERR_{code}")


class RadioClient:
    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.5) -> None:
        self.ser = serial.Serial(port=port, baudrate=baudrate, timeout=0.05)
        self.timeout = timeout
        self.timestamp = int(time.time()) & 0xFFFFFFFF
        self._rx_buf = bytearray()

    def close(self) -> None:
        self.ser.close()

    def __enter__(self) -> "RadioClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _send_frame(self, cmd_id: int, payload: bytes) -> None:
        body = struct.pack("<HH", cmd_id, len(payload)) + payload
        crc = crc16_xmodem(body)
        enc = xor_obfuscate(body + struct.pack("<H", crc))
        frame = b"\xAB\xCD" + struct.pack("<H", len(body)) + enc + b"\xDC\xBA"
        self.ser.write(frame)
        self.ser.flush()

    def _recv_frame(self, expected_id: Optional[int] = None, timeout: Optional[float] = None) -> Tuple[int, bytes]:
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while time.monotonic() < deadline:
            chunk = self.ser.read(256)
            if chunk:
                self._rx_buf.extend(chunk)
            while True:
                start = self._rx_buf.find(b"\xAB\xCD")
                if start < 0:
                    # Keep the last byte in case it's 0xAB.
                    if len(self._rx_buf) > 1:
                        del self._rx_buf[:-1]
                    break
                if start > 0:
                    del self._rx_buf[:start]
                if len(self._rx_buf) < 8:
                    break
                body_len = struct.unpack_from("<H", self._rx_buf, 2)[0]
                frame_len = 4 + body_len + 4
                if len(self._rx_buf) < frame_len:
                    break
                if self._rx_buf[frame_len - 2:frame_len] != b"\xDC\xBA":
                    del self._rx_buf[:2]
                    continue
                enc_body = bytes(self._rx_buf[4:4 + body_len])
                del self._rx_buf[:frame_len]
                plain = xor_obfuscate(enc_body)
                if len(plain) < 4:
                    continue
                reply_id, payload_len = struct.unpack_from("<HH", plain, 0)
                payload = plain[4:4 + payload_len]
                if expected_id is None or reply_id == expected_id:
                    return reply_id, payload
        raise TimeoutError(
            f"Timed out waiting for reply 0x{expected_id:04X}"
            if expected_id is not None else "Timed out waiting for reply"
        )

    def _drain(self) -> None:
        self._rx_buf.clear()
        self.ser.reset_input_buffer()

    def handshake(self) -> str:
        self._drain()
        self._send_frame(0x0514, struct.pack("<I", self.timestamp))
        _, payload = self._recv_frame(0x0515, timeout=2.0)
        version_raw = payload[:16].split(b"\x00", 1)[0]
        return version_raw.decode("ascii", errors="replace")

    def crc32(self, addr: int, length: int) -> Tuple[int, int]:
        """Call 0x073E -> (status, crc32)."""
        self._send_frame(0x073E, struct.pack("<III", addr, length, self.timestamp))
        _, payload = self._recv_frame(0x073F, timeout=3.0)
        if len(payload) != 13:
            raise RuntimeError(f"Unexpected 0x073F length: {len(payload)}")
        reply_addr, reply_size, crc, status = struct.unpack("<IIIB", payload)
        if reply_addr != addr:
            raise RuntimeError(f"0x073F address mismatch: got 0x{reply_addr:06X}, expected 0x{addr:06X}")
        if status == 0 and reply_size != length:
            raise RuntimeError(f"0x073F size mismatch: got {reply_size}, expected {length}")
        return status, crc

    def erase_sector(self, addr: int) -> int:
        """Call 0x073A -> status."""
        if addr in PROTECTED_SECTORS:
            raise RuntimeError(f"Refusing to erase protected sector 0x{addr:06X}")
        self._send_frame(0x073A, struct.pack("<II", addr, self.timestamp))
        _, payload = self._recv_frame(0x073B, timeout=5.0)
        if len(payload) != 5:
            raise RuntimeError(f"Unexpected 0x073B length: {len(payload)}")
        reply_addr, status = struct.unpack("<IB", payload)
        if reply_addr != addr:
            raise RuntimeError(f"0x073B address mismatch: got 0x{reply_addr:06X}, expected 0x{addr:06X}")
        return status

    def write_chunk(self, addr: int, data: bytes) -> int:
        """Call 0x073C -> status."""
        if not (1 <= len(data) <= RAW_CHUNK_SIZE):
            raise ValueError(f"Chunk size out of range: {len(data)}")
        if addr < CALIBRATION_BASE + SECTOR_SIZE and addr + len(data) > CALIBRATION_BASE:
            raise RuntimeError(f"Refusing to write overlapping calibration sector at 0x{addr:06X}")
        if addr < DEVICE_INFO_BASE + SECTOR_SIZE and addr + len(data) > DEVICE_INFO_BASE:
            raise RuntimeError(f"Refusing to write overlapping device info sector at 0x{addr:06X}")
        header = struct.pack("<IHI", addr, len(data), self.timestamp)
        self._send_frame(0x073C, header + data)
        _, payload = self._recv_frame(0x073D, timeout=3.0)
        if len(payload) != 7:
            raise RuntimeError(f"Unexpected 0x073D length: {len(payload)}")
        reply_addr, reply_size, status = struct.unpack("<IHB", payload)
        if reply_addr != addr:
            raise RuntimeError(f"0x073D address mismatch: got 0x{reply_addr:06X}, expected 0x{addr:06X}")
        if status == 0 and reply_size != len(data):
            raise RuntimeError(f"0x073D size mismatch: got {reply_size}, expected {len(data)}")
        return status


def parse_range(spec: str) -> Tuple[int, int]:
    parts = spec.split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"Invalid range '{spec}'. Expected START:END (e.g. 0x000000:0x020000).")
    try:
        start = int(parts[0], 0)
        end = int(parts[1], 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid integer in range '{spec}'.") from exc
    if start < 0 or end <= start or (start % SECTOR_SIZE) != 0 or (end % SECTOR_SIZE) != 0:
        raise argparse.ArgumentTypeError(
            f"Range '{spec}' must be 4 KiB-aligned (multiple of 0x1000) with 0 <= start < end."
        )
    return start, end


def collect_sectors(ranges: Iterable[Tuple[int, int]], file_size: int) -> Tuple[List[int], List[int]]:
    selected = set()
    for start, end in ranges:
        if end > file_size:
            raise ValueError(
                f"Requested range 0x{start:06X}-0x{end:06X} exceeds backup file size 0x{file_size:06X}."
            )
        for addr in range(start, end, SECTOR_SIZE):
            selected.add(addr)
    skipped = sorted(a for a in selected if a in PROTECTED_SECTORS)
    writable = sorted(a for a in selected if a not in PROTECTED_SECTORS)
    return writable, skipped


def format_ranges(sectors: List[int]) -> str:
    if not sectors:
        return "(none)"
    groups = []
    start = prev = sectors[0]
    for s in sectors[1:]:
        if s == prev + SECTOR_SIZE:
            prev = s
        else:
            groups.append(f"0x{start:06X}-0x{prev + SECTOR_SIZE - 1:06X}")
            start = prev = s
    groups.append(f"0x{start:06X}-0x{prev + SECTOR_SIZE - 1:06X}")
    return ", ".join(groups)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely restore selected regions of a UV-K10 Pro external-flash backup."
    )
    parser.add_argument("backup", help="Path to the .bin backup file (2 MiB or 4 MiB).")
    parser.add_argument("--port", required=True, help="Serial port (e.g. COM5, /dev/ttyACM0, /dev/cu.usbmodemXXXX).")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate (default: 115200).")
    parser.add_argument(
        "--region",
        action="append",
        choices=sorted(REGION_PRESETS.keys()),
        help="Named region preset to restore (repeatable). Use --range for custom ranges.",
    )
    parser.add_argument(
        "--range",
        dest="ranges",
        action="append",
        type=parse_range,
        help="Custom 4 KiB-aligned physical range START:END (exclusive end, repeatable).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Actually erase and write differing sectors (default is dry-run).",
    )
    mode.add_argument(
        "--verify-only",
        action="store_true",
        help="Compare sector CRC-32 values against the radio without writing.",
    )
    args = parser.parse_args()

    with open(args.backup, "rb") as f:
        image = f.read()

    if len(image) not in (FLASH_TOTAL_2M, FLASH_TOTAL_4M):
        print(
            f"Warning: backup size is {len(image)} bytes (0x{len(image):X}), expected 2 MiB or 4 MiB.",
            file=sys.stderr,
        )
        if len(image) % SECTOR_SIZE != 0:
            print("Error: backup size must be a multiple of 4096 bytes.", file=sys.stderr)
            return 2

    target_ranges: List[Tuple[int, int]] = []
    if args.region:
        for name in args.region:
            for start, end in REGION_PRESETS[name]:
                if name == "all" and end > len(image):
                    end = len(image)
                target_ranges.append((start, end))
    if args.ranges:
        target_ranges.extend(args.ranges)
    if not target_ranges:
        print("Error: specify at least one --region or --range.", file=sys.stderr)
        return 2

    try:
        sectors, skipped = collect_sectors(target_ranges, len(image))
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Backup file : {args.backup} ({len(image)} bytes)")
    print(f"Target range: {format_ranges(sectors)} ({len(sectors)} sectors)")
    for s in skipped:
        print(f"Protected   : skipping 0x{s:06X} ({PROTECTED_SECTORS[s]})")

    if not args.apply and not args.verify_only:
        print("\nMode: DRY-RUN (no erase or write will be performed; pass --apply to restore).")
    elif args.verify_only:
        print("\nMode: VERIFY-ONLY (CRC-32 compare only; no writes).")
    else:
        print("\nMode: APPLY (differing sectors will be erased, written, and CRC-verified).")

    with RadioClient(args.port, baudrate=args.baud) as radio:
        try:
            fw_version = radio.handshake()
        except Exception as exc:
            print(f"Error: handshake (0x0514) failed: {exc}", file=sys.stderr)
            return 1
        print(f"Firmware    : {fw_version}")

        # Probe 0x073E on calibration sector before touching anything.
        try:
            st, cal_crc_before = radio.crc32(CALIBRATION_BASE, SECTOR_SIZE)
        except TimeoutError:
            print(
                "Error: firmware did not respond to 0x073E (raw external-flash RW not supported).\n"
                "Refusing to fall back to stock 0x02C5 because 0x02C5 can overwrite calibration.",
                file=sys.stderr,
            )
            return 1
        if st != 0:
            print(f"Error: initial 0x073E calibration check returned {status_name(st)}", file=sys.stderr)
            return 1
        print(f"Calibration : CRC-32 before = 0x{cal_crc_before:08X} (protected, will not be touched)")

        if not args.apply and not args.verify_only:
            print("\nDry-run plan complete. Re-run with --verify-only to diff or --apply to restore.")
            return 0

        same = 0
        diff = 0
        written = 0
        total = len(sectors)
        ff_chunk = b"\xFF" * RAW_CHUNK_SIZE

        for idx, addr in enumerate(sectors, 1):
            sector_data = image[addr:addr + SECTOR_SIZE]
            expected_crc = zlib.crc32(sector_data) & 0xFFFFFFFF

            st, current_crc = radio.crc32(addr, SECTOR_SIZE)
            if st != 0:
                print(f"\nError: CRC read failed at 0x{addr:06X}: {status_name(st)}", file=sys.stderr)
                return 1

            if current_crc == expected_crc:
                same += 1
                if idx % 32 == 0 or idx == total:
                    print(f"  [{idx:4d}/{total}] 0x{addr:06X} unchanged ({same} same, {diff} diff)")
                continue

            diff += 1
            if args.verify_only:
                print(f"  [{idx:4d}/{total}] 0x{addr:06X} DIFF (radio=0x{current_crc:08X}, file=0x{expected_crc:08X})")
                continue

            print(f"  [{idx:4d}/{total}] 0x{addr:06X} restoring...", end="", flush=True)
            st = radio.erase_sector(addr)
            if st != 0:
                print(f" FAILED erase ({status_name(st)})", file=sys.stderr)
                return 1

            for off in range(0, SECTOR_SIZE, RAW_CHUNK_SIZE):
                chunk = sector_data[off:off + RAW_CHUNK_SIZE]
                if chunk == ff_chunk:
                    continue
                st = radio.write_chunk(addr + off, chunk)
                if st != 0:
                    print(f" FAILED write at +0x{off:03X} ({status_name(st)})", file=sys.stderr)
                    return 1

            st, verify_crc = radio.crc32(addr, SECTOR_SIZE)
            if st != 0 or verify_crc != expected_crc:
                print(
                    f" FAILED verify ({status_name(st)}, got=0x{verify_crc:08X}, expected=0x{expected_crc:08X})",
                    file=sys.stderr,
                )
                return 1

            written += 1
            print(f" OK (0x{verify_crc:08X})")

        # Re-check calibration sector CRC-32 after everything.
        st, cal_crc_after = radio.crc32(CALIBRATION_BASE, SECTOR_SIZE)
        if st != 0 or cal_crc_after != cal_crc_before:
            print(
                f"CRITICAL: calibration CRC-32 changed! before=0x{cal_crc_before:08X}, "
                f"after=0x{cal_crc_after:08X} ({status_name(st)})",
                file=sys.stderr,
            )
            return 1

        print(
            f"\nDone: {total} sectors checked, {same} unchanged, {diff} differed, {written} restored.\n"
            f"Calibration : CRC-32 after  = 0x{cal_crc_after:08X} (UNCHANGED)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
