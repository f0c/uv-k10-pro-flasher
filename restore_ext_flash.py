#!/usr/bin/env python3
"""Power-user external SPI flash utility for UV-K10 Pro (custom & stock firmware).

Supports BOTH protocol dialects directly:
  - Custom K5 dialect (XOR + CRC-16/XMODEM):
      0x0514 handshake, 0x0738 raw read, 0x073A sector erase,
      0x073C raw write, 0x073E hardware CRC-32, 0x05DD reboot.
      (Firmware enforces hard protection on 0x020000-0x020FFF calibration.)
  - Stock K10 dialect (plain + CRC-16/0x8408):
      0x02BC handshake, 0x02C3 physical read, 0x02C5 physical write.
      (Firmware accepts < 0x1FF000 and 0x300000-0x3FFFFF; works on stock FW too.)

Subcommands:
  info     Probe firmware version, protocol support, calibration & key headers.
  dump     Back up the full 4 MiB / 2 MiB flash or selected regions (resumable).
  verify   Compare a backup .bin against the radio sector-by-sector (CRC-32).
  restore  Restore selected regions, full flash (--full), and/or calibration
           (--restore-calibration). Dry-run by default; requires --apply.
  erase    Erase selected 4 KiB sectors via 0x073A (requires --apply).
  reboot   Send 0x05DD reboot command.

Safety design:
  - Dry-run by default on restore/erase; pass --apply to actually write.
  - Factory calibration (0x020000-0x020FFF) is skipped unless
    --restore-calibration is explicitly passed (uses 0x02C5 + read-back CRC-32).
  - Stock device info (0x1FF000-0x1FFFFF) is always skipped (no override).
  - Interactive confirmation prompt when writing calibration or --full unless
    --yes is passed.

Requires:
    pip install pyserial
"""

from __future__ import annotations

import argparse
import hashlib
import os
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
SSTV_PIC_BASE = 0x300000

PROTECTED_SECTORS = {
    CALIBRATION_BASE: "factory calibration (0x020000-0x020FFF)",
    DEVICE_INFO_BASE: "stock device info (0x1FF000-0x1FFFFF)",
}

REGION_PRESETS = {
    "cal": [(CALIBRATION_BASE, CALIBRATION_BASE + SECTOR_SIZE)],
    "stock-low": [(0x000000, 0x020000)],
    "stock-assets": [(0x050000, 0x0B0000)],
    "stock": [(0x000000, 0x020000), (0x021000, 0x030000), (0x050000, 0x0B0000)],
    "multiboot": [(0x030000, 0x050000), (0x102000, 0x182000)],
    "apps": [(0x200000, 0x280000)],
    "sstv": [(0x300000, 0x31D000)],
    "all-2m": [(0x000000, FLASH_TOTAL_2M)],
    "all-4m": [(0x000000, FLASH_TOTAL_4M)],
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
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc


def crc16_8408(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8408) if (crc & 1) else (crc >> 1)
    return (~crc) & 0xFFFF


def xor_obfuscate(data: bytes) -> bytes:
    return bytes(b ^ OBFUSCATION[i & 15] for i, b in enumerate(data))


def status_name(code: int) -> str:
    return MB_STATUS_NAMES.get(code, f"ERR_{code}")


def k10_write_allowed(addr: int, length: int) -> bool:
    """Firmware 0x02C5 address check (mirrors App/app/uart.c)."""
    if addr < 0 or length <= 0:
        return False
    low = addr < DEVICE_INFO_BASE and length <= DEVICE_INFO_BASE - addr
    high = addr >= 0x300000 and addr <= FLASH_TOTAL_4M and length <= FLASH_TOTAL_4M - addr
    return low or high


class RadioClient:
    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.5) -> None:
        self.ser = serial.Serial(port=port, baudrate=baudrate, timeout=0.05)
        self.timeout = timeout
        self.timestamp = int(time.time()) & 0xFFFFFFFF
        self.k10_session_id = 0x4B313050
        self._rx_buf = bytearray()

    def close(self) -> None:
        self.ser.close()

    def __enter__(self) -> "RadioClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _send_frame(self, cmd_id: int, payload: bytes, plain: bool = False) -> None:
        body = struct.pack("<HH", cmd_id, len(payload)) + payload
        if plain:
            crc = crc16_8408(body)
            wire = body + struct.pack("<H", crc)
        else:
            crc = crc16_xmodem(body)
            wire = xor_obfuscate(body + struct.pack("<H", crc))
        frame = b"\xAB\xCD" + struct.pack("<H", len(body)) + wire + b"\xDC\xBA"
        self.ser.write(frame)
        self.ser.flush()

    def _recv_frame(
        self,
        expected_id: Optional[int] = None,
        timeout: Optional[float] = None,
        plain: bool = False,
    ) -> Tuple[int, bytes]:
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while time.monotonic() < deadline:
            chunk = self.ser.read(256)
            if chunk:
                self._rx_buf.extend(chunk)
            while True:
                start = self._rx_buf.find(b"\xAB\xCD")
                if start < 0:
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
                raw_body = bytes(self._rx_buf[4:4 + body_len])
                del self._rx_buf[:frame_len]
                body = raw_body if plain else xor_obfuscate(raw_body)
                if len(body) < 4:
                    continue
                reply_id, payload_len = struct.unpack_from("<HH", body, 0)
                payload = body[4:4 + payload_len]
                if expected_id is None or reply_id == expected_id:
                    return reply_id, payload
        raise TimeoutError(
            f"Timed out waiting for reply 0x{expected_id:04X}"
            if expected_id is not None else "Timed out waiting for reply"
        )

    def _drain(self) -> None:
        self._rx_buf.clear()
        self.ser.reset_input_buffer()

    # ---- K5 custom dialect ----
    def handshake(self) -> str:
        self._drain()
        self._send_frame(0x0514, struct.pack("<I", self.timestamp))
        _, payload = self._recv_frame(0x0515, timeout=2.0)
        return payload[:16].split(b"\x00", 1)[0].decode("ascii", errors="replace")

    def raw_read(self, addr: int, length: int) -> Tuple[int, bytes]:
        if not (1 <= length <= RAW_CHUNK_SIZE):
            raise ValueError(f"Read size out of range: {length}")
        req = struct.pack("<IHI", addr, length, self.timestamp)
        self._send_frame(0x0738, req)
        _, payload = self._recv_frame(0x0739, timeout=3.0)
        if len(payload) < 7:
            raise RuntimeError(f"Unexpected 0x0739 length: {len(payload)}")
        reply_addr, reply_size, status = struct.unpack_from("<IHB", payload, 0)
        if reply_addr != addr:
            raise RuntimeError(f"0x0739 address mismatch: got 0x{reply_addr:06X}, expected 0x{addr:06X}")
        return status, payload[7:7 + reply_size]

    def raw_read_sector(self, addr: int) -> bytes:
        buf = bytearray()
        for off in range(0, SECTOR_SIZE, RAW_CHUNK_SIZE):
            st, chunk = self.raw_read(addr + off, RAW_CHUNK_SIZE)
            if st != 0 or len(chunk) != RAW_CHUNK_SIZE:
                raise RuntimeError(f"0x0738 read failed at 0x{addr + off:06X}: {status_name(st)}")
            buf.extend(chunk)
        return bytes(buf)

    def crc32(self, addr: int, length: int) -> Tuple[int, int]:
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

    def reboot(self) -> None:
        self._send_frame(0x05DD, b"")

    # ---- Stock K10 plain8408 dialect ----
    def k10_handshake(self) -> str:
        self._drain()
        utc = int(time.time()) & 0xFFFFFFFF
        self._send_frame(0x02BC, struct.pack("<III", self.k10_session_id, utc, 0), plain=True)
        _, payload = self._recv_frame(0x02BD, timeout=3.0, plain=True)
        return payload[:16].split(b"\x00", 1)[0].decode("ascii", errors="replace")

    def k10_read_block(self, addr: int, length: int) -> bytes:
        if not (1 <= length <= RAW_CHUNK_SIZE):
            raise ValueError(f"Read size out of range: {length}")
        req = struct.pack("<IHHI", addr, length, 0, self.k10_session_id)
        for _ in range(3):
            self._send_frame(0x02C3, req, plain=True)
            try:
                _, payload = self._recv_frame(0x02C4, timeout=2.0, plain=True)
                if len(payload) >= 8 + length:
                    reply_addr, reply_len = struct.unpack_from("<IH", payload, 0)
                    if reply_addr == addr and reply_len == length:
                        return payload[8:8 + length]
            except TimeoutError:
                continue
        raise RuntimeError(f"0x02C3 read failed at 0x{addr:06X}")

    def k10_read_sector(self, addr: int) -> bytes:
        buf = bytearray()
        for off in range(0, SECTOR_SIZE, RAW_CHUNK_SIZE):
            buf.extend(self.k10_read_block(addr + off, RAW_CHUNK_SIZE))
        return bytes(buf)

    def k10_write_block(self, addr: int, data: bytes) -> None:
        if not (1 <= len(data) <= RAW_CHUNK_SIZE):
            raise ValueError(f"Write size out of range: {len(data)}")
        if addr < DEVICE_INFO_BASE + SECTOR_SIZE and addr + len(data) > DEVICE_INFO_BASE:
            raise RuntimeError(f"Refusing to write overlapping device info sector at 0x{addr:06X}")
        if not k10_write_allowed(addr, len(data)):
            raise RuntimeError(
                f"0x02C5 does not accept 0x{addr:06X} ({len(data)} B). "
                "Firmware allows < 0x1FF000 or 0x300000-0x3FFFFF."
            )
        req = struct.pack("<IHHI", addr, len(data), 0, self.k10_session_id) + data
        for _ in range(3):
            self._send_frame(0x02C5, req, plain=True)
            try:
                _, payload = self._recv_frame(0x02C6, timeout=4.0, plain=True)
                if len(payload) >= 4 and struct.unpack_from("<I", payload, 0)[0] == addr:
                    return
            except TimeoutError:
                continue
        raise RuntimeError(f"0x02C5 write failed at 0x{addr:06X}")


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


def collect_sectors(
    ranges: Iterable[Tuple[int, int]],
    max_size: Optional[int] = None,
    allow_calibration: bool = False,
) -> Tuple[List[int], List[int]]:
    selected = set()
    for start, end in ranges:
        if max_size is not None and end > max_size:
            raise ValueError(
                f"Requested range 0x{start:06X}-0x{end:06X} exceeds size 0x{max_size:06X}."
            )
        for addr in range(start, end, SECTOR_SIZE):
            selected.add(addr)
    skipped = sorted(
        a for a in selected
        if a == DEVICE_INFO_BASE or (a == CALIBRATION_BASE and not allow_calibration)
    )
    writable = sorted(a for a in selected if a not in skipped)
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


def extract_calibration_sector(image: bytes) -> bytes:
    if len(image) == SECTOR_SIZE:
        return image
    if len(image) >= CALIBRATION_BASE + SECTOR_SIZE:
        return image[CALIBRATION_BASE:CALIBRATION_BASE + SECTOR_SIZE]
    raise ValueError(
        f"Backup file ({len(image)} bytes) is neither a 4 KiB calibration dump "
        f"nor large enough to contain 0x{CALIBRATION_BASE:06X}-0x{CALIBRATION_BASE + SECTOR_SIZE - 1:06X}."
    )


def confirm_or_abort(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    try:
        ans = input(f"{prompt} [y/N]: ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def detect_raw_rw(radio: RadioClient) -> Tuple[bool, Optional[str], Optional[int]]:
    """Probe custom 0x0514 + 0x073E. Returns (supported, fw_ver, cal_crc)."""
    try:
        fw_ver = radio.handshake()
    except TimeoutError:
        return False, None, None
    try:
        st, crc = radio.crc32(CALIBRATION_BASE, SECTOR_SIZE)
        if st == 0:
            return True, fw_ver, crc
    except TimeoutError:
        pass
    return False, fw_ver, None


def resolve_ranges(
    regions: Optional[List[str]],
    custom_ranges: Optional[List[Tuple[int, int]]],
    full: bool = False,
    file_size: Optional[int] = None,
) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    if full:
        end = file_size if file_size is not None else FLASH_TOTAL_4M
        out.append((0x000000, end))
    if regions:
        for name in regions:
            for start, end in REGION_PRESETS[name]:
                if name == "all" and file_size is not None and end > file_size:
                    end = file_size
                out.append((start, end))
    if custom_ranges:
        out.extend(custom_ranges)
    return out


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def cmd_info(args: argparse.Namespace) -> int:
    with RadioClient(args.port, baudrate=args.baud) as radio:
        raw_ok, fw_k5, cal_crc = detect_raw_rw(radio)
        print(f"K5 handshake (0x0514) : {'OK (' + fw_k5 + ')' if fw_k5 else 'NO RESPONSE'}")
        print(f"Raw ext flash (0x073x): {'SUPPORTED' if raw_ok else 'NOT SUPPORTED'}")
        if raw_ok and cal_crc is not None:
            print(f"Calibration CRC-32    : 0x{cal_crc:08X} (0x020000-0x020FFF)")

        try:
            fw_k10 = radio.k10_handshake()
            print(f"K10 handshake (0x02BC): OK ({fw_k10})")
        except TimeoutError:
            print("K10 handshake (0x02BC): NO RESPONSE")
            return 0 if raw_ok else 1

        cal = radio.k10_read_sector(CALIBRATION_BASE)
        cal_crc2 = zlib.crc32(cal) & 0xFFFFFFFF
        bat_vals = struct.unpack_from("<6H", cal, 0x118)
        print(f"Calibration (0x02C3)  : CRC-32=0x{cal_crc2:08X}, bat_cal={list(bat_vals)}")

        try:
            hdr = radio.k10_read_block(SSTV_PIC_BASE, 16)
            magic, w, h, scrc, slen = struct.unpack("<IHHII", hdr)
            if magic == 0x43495053 and w == 320 and h == 240 and slen == 115200:
                print(f"SSTV picture (0x300000): VALID ({w}x{h}, CRC-32=0x{scrc:08X})")
            else:
                print("SSTV picture (0x300000): empty / none")
        except Exception:
            print("SSTV picture (0x300000): unreadable (firmware < 1.2.0 or stock)")
    return 0


def cmd_dump(args: argparse.Namespace) -> int:
    ranges = resolve_ranges(args.region, args.ranges, full=False)
    if not ranges:
        ranges = [(0x000000, FLASH_TOTAL_4M)]
    # For dump, allow reading every sector including calibration & device info
    selected = sorted({
        addr for s, e in ranges for addr in range(s, e, SECTOR_SIZE)
    })
    start_addr = selected[0]
    end_addr = selected[-1] + SECTOR_SIZE
    contiguous = (selected == list(range(start_addr, end_addr, SECTOR_SIZE)))
    if not contiguous:
        print("Error: dump supports a single contiguous range.", file=sys.stderr)
        return 2
    total_len = end_addr - start_addr

    existing = bytearray()
    if args.resume and os.path.exists(args.output):
        with open(args.output, "rb") as f:
            existing = bytearray(f.read())
        if len(existing) % RAW_CHUNK_SIZE != 0 or len(existing) > total_len:
            print("Error: existing file size is incompatible with --resume.", file=sys.stderr)
            return 2
        print(f"Resuming from offset 0x{len(existing):06X} ({len(existing)} / {total_len} B)")

    with RadioClient(args.port, baudrate=args.baud) as radio:
        use_raw = False
        if args.proto == "raw":
            raw_ok, fw_ver, _ = detect_raw_rw(radio)
            if not raw_ok:
                print("Error: firmware does not support 0x0738 raw read.", file=sys.stderr)
                return 1
            use_raw = True
            print(f"Protocol: raw 0x0738 (firmware: {fw_ver})")
        elif args.proto == "k10":
            fw_ver = radio.k10_handshake()
            print(f"Protocol: stock 0x02C3 (firmware: {fw_ver})")
        else:
            raw_ok, fw_ver, _ = detect_raw_rw(radio)
            if raw_ok:
                use_raw = True
                print(f"Protocol: raw 0x0738 (firmware: {fw_ver})")
            else:
                fw_ver = radio.k10_handshake()
                print(f"Protocol: stock 0x02C3 (firmware: {fw_ver})")

        buf = existing
        t0 = time.monotonic()
        mode = "ab" if args.resume and buf else "wb"
        with open(args.output, mode) as f:
            off = len(buf)
            while off < total_len:
                addr = start_addr + off
                n = min(RAW_CHUNK_SIZE, total_len - off)
                if use_raw:
                    st, chunk = radio.raw_read(addr, n)
                    if st != 0 or len(chunk) != n:
                        print(f"\nStopped at 0x{addr:06X}: {status_name(st)}", file=sys.stderr)
                        break
                else:
                    try:
                        chunk = radio.k10_read_block(addr, n)
                    except Exception as exc:
                        print(f"\nStopped at 0x{addr:06X}: {exc}", file=sys.stderr)
                        break
                f.write(chunk)
                buf.extend(chunk)
                off += n
                if off % 0x4000 == 0 or off == total_len:
                    elapsed = max(0.001, time.monotonic() - t0)
                    done_now = off - (len(buf) - off) if False else off
                    pct = off * 100.0 / total_len
                    rate = (off / elapsed) / 1024.0
                    eta = ((total_len - off) / max(1.0, off / elapsed)) / 60.0
                    print(
                        f"\r  0x{start_addr + off:06X}  {off / 1048576:.2f}/{total_len / 1048576:.2f} MiB  "
                        f"({pct:5.1f}%)  {rate:5.1f} KiB/s  ETA {eta:4.1f} min",
                        end="",
                        flush=True,
                    )
        print()

    sha = hashlib.sha256(buf).hexdigest()
    crc = zlib.crc32(buf) & 0xFFFFFFFF
    print(f"Saved : {args.output} ({len(buf)} bytes)")
    print(f"CRC-32: 0x{crc:08X}")
    print(f"SHA256: {sha}")
    return 0 if len(buf) == total_len else 1


def _verify_sectors(radio: RadioClient, image: bytes, sectors: List[int], use_raw: bool) -> Tuple[int, int]:
    same = 0
    diff = 0
    total = len(sectors)
    for idx, addr in enumerate(sectors, 1):
        sector_data = image[addr:addr + SECTOR_SIZE]
        exp_crc = zlib.crc32(sector_data) & 0xFFFFFFFF
        if use_raw:
            st, cur_crc = radio.crc32(addr, SECTOR_SIZE)
            if st != 0:
                raise RuntimeError(f"CRC read failed at 0x{addr:06X}: {status_name(st)}")
        else:
            cur_crc = zlib.crc32(radio.k10_read_sector(addr)) & 0xFFFFFFFF
        if cur_crc == exp_crc:
            same += 1
            if idx % 32 == 0 or idx == total:
                print(f"  [{idx:4d}/{total}] 0x{addr:06X} unchanged ({same} same, {diff} diff)")
        else:
            diff += 1
            print(f"  [{idx:4d}/{total}] 0x{addr:06X} DIFF (radio=0x{cur_crc:08X}, file=0x{exp_crc:08X})")
    return same, diff


def cmd_verify(args: argparse.Namespace) -> int:
    with open(args.backup, "rb") as f:
        image = f.read()
    if len(image) == SECTOR_SIZE:
        cal_only = True
    elif len(image) % SECTOR_SIZE == 0:
        cal_only = False
    else:
        print("Error: backup size must be a multiple of 4096 bytes.", file=sys.stderr)
        return 2

    with RadioClient(args.port, baudrate=args.baud) as radio:
        if cal_only:
            fw = radio.k10_handshake()
            print(f"Firmware: {fw} (standalone 4 KiB calibration verify)")
            cur = radio.k10_read_sector(CALIBRATION_BASE)
            c_crc, f_crc = zlib.crc32(cur) & 0xFFFFFFFF, zlib.crc32(image) & 0xFFFFFFFF
            print(f"Calibration: radio=0x{c_crc:08X}, file=0x{f_crc:08X} -> {'MATCH' if c_crc == f_crc else 'DIFF'}")
            return 0 if c_crc == f_crc else 1

        ranges = resolve_ranges(args.region, args.ranges, full=args.full or (not args.region and not args.ranges), file_size=len(image))
        sectors, _ = collect_sectors(ranges, max_size=len(image), allow_calibration=True)
        use_raw = False
        if args.proto == "k10":
            fw = radio.k10_handshake()
        else:
            raw_ok, fw, _ = detect_raw_rw(radio)
            use_raw = raw_ok
            if not use_raw:
                if args.proto == "raw":
                    print("Error: firmware does not support 0x073E.", file=sys.stderr)
                    return 1
                fw = radio.k10_handshake()
        print(f"Firmware: {fw} | Protocol: {'raw 0x073E' if use_raw else 'stock 0x02C3'} | Sectors: {len(sectors)}")
        same, diff = _verify_sectors(radio, image, sectors, use_raw)
        print(f"\nVerify done: {len(sectors)} checked, {same} match, {diff} differ.")
        return 0 if diff == 0 else 1


def _restore_calibration(radio: RadioClient, cal_data: bytes, apply_writes: bool, assume_yes: bool) -> int:
    fw_version = radio.k10_handshake()
    print(f"Calibration : K10 handshake OK (firmware: {fw_version})")
    current = radio.k10_read_sector(CALIBRATION_BASE)
    cur_crc = zlib.crc32(current) & 0xFFFFFFFF
    new_crc = zlib.crc32(cal_data) & 0xFFFFFFFF
    print(f"Calibration : radio CRC-32 = 0x{cur_crc:08X}, backup CRC-32 = 0x{new_crc:08X}")
    if cur_crc == new_crc:
        print("Calibration : unchanged, nothing to write.")
        return 0
    if not apply_writes:
        print("Calibration : DIFF detected (dry-run; pass --apply to write).")
        return 0
    if not confirm_or_abort("OVERWRITE factory calibration sector 0x020000-0x020FFF?", assume_yes):
        print("Calibration : cancelled by user.")
        return 1
    print("Calibration : writing 0x020000-0x020FFF via 0x02C5...", end="", flush=True)
    for off in range(0, SECTOR_SIZE, RAW_CHUNK_SIZE):
        radio.k10_write_block(CALIBRATION_BASE + off, cal_data[off:off + RAW_CHUNK_SIZE])
    verify = radio.k10_read_sector(CALIBRATION_BASE)
    verify_crc = zlib.crc32(verify) & 0xFFFFFFFF
    if verify_crc != new_crc:
        print(f" FAILED verify (got=0x{verify_crc:08X}, expected=0x{new_crc:08X})", file=sys.stderr)
        return 1
    print(f" OK (verified CRC-32 = 0x{verify_crc:08X})")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    with open(args.backup, "rb") as f:
        image = f.read()

    if len(image) == SECTOR_SIZE and not args.restore_calibration:
        print("Error: 4 KiB file looks like a calibration backup. Pass --restore-calibration.", file=sys.stderr)
        return 2
    if len(image) not in (SECTOR_SIZE, FLASH_TOTAL_2M, FLASH_TOTAL_4M):
        print(f"Warning: backup size is {len(image)} bytes (expected 4 KiB, 2 MiB, or 4 MiB).", file=sys.stderr)
        if len(image) % SECTOR_SIZE != 0:
            print("Error: backup size must be a multiple of 4096 bytes.", file=sys.stderr)
            return 2

    target_ranges = resolve_ranges(args.region, args.ranges, full=args.full, file_size=len(image))
    if not target_ranges and not args.restore_calibration:
        print("Error: specify --full, --region, --range, or --restore-calibration.", file=sys.stderr)
        return 2

    cal_data: Optional[bytes] = None
    if args.restore_calibration:
        try:
            cal_data = extract_calibration_sector(image)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

    sectors: List[int] = []
    skipped: List[int] = []
    if target_ranges:
        try:
            sectors, skipped = collect_sectors(target_ranges, max_size=len(image), allow_calibration=False)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

    print(f"Backup file : {args.backup} ({len(image)} bytes)")
    if sectors or skipped:
        print(f"Target range: {format_ranges(sectors)} ({len(sectors)} sectors)")
    for s in skipped:
        if s == CALIBRATION_BASE and args.restore_calibration:
            continue
        print(f"Protected   : skipping 0x{s:06X} ({PROTECTED_SECTORS[s]})")
    if args.restore_calibration:
        print("Calibration : WILL BE RESTORED via stock 0x02C5 (0x020000-0x020FFF)")

    if not args.apply:
        print("\nMode: DRY-RUN (no erase or write; pass --apply to restore).")
    else:
        print("\nMode: APPLY (differing sectors will be written and verified).")

    if args.apply and args.full and sectors:
        if not confirm_or_abort(f"FULL RESTORE {len(sectors)} sectors ({format_ranges(sectors)})?", args.yes):
            print("Cancelled by user.")
            return 1

    with RadioClient(args.port, baudrate=args.baud) as radio:
        # Pass 1: Non-calibration sectors
        if sectors:
            use_raw = False
            if args.proto == "k10":
                fw_ver = radio.k10_handshake()
            elif args.proto == "raw":
                raw_ok, fw_ver, _ = detect_raw_rw(radio)
                if not raw_ok:
                    print("Error: firmware does not support 0x073x raw RW.", file=sys.stderr)
                    return 1
                use_raw = True
            else:
                raw_ok, fw_ver, _ = detect_raw_rw(radio)
                if raw_ok:
                    use_raw = True
                else:
                    fw_ver = radio.k10_handshake()
            print(f"Firmware    : {fw_ver} | Protocol: {'raw 0x073A/0x073C/0x073E' if use_raw else 'stock 0x02C5'}")

            # Filter out sectors that 0x02C5 refuses if using stock dialect
            if not use_raw:
                rejected = [a for a in sectors if not k10_write_allowed(a, SECTOR_SIZE)]
                if rejected:
                    print(f"Notice      : stock 0x02C5 cannot write {format_ranges(rejected)}; skipping them.")
                    sectors = [a for a in sectors if k10_write_allowed(a, SECTOR_SIZE)]

            if not args.apply:
                print("\nDry-run plan complete. Pass --apply to write.")
                if not args.restore_calibration:
                    return 0
            else:
                same = 0
                diff = 0
                written = 0
                total = len(sectors)
                ff_chunk = b"\xFF" * RAW_CHUNK_SIZE
                t0 = time.monotonic()

                for idx, addr in enumerate(sectors, 1):
                    sector_data = image[addr:addr + SECTOR_SIZE]
                    expected_crc = zlib.crc32(sector_data) & 0xFFFFFFFF

                    if not args.force_write:
                        if use_raw:
                            st, cur_crc = radio.crc32(addr, SECTOR_SIZE)
                            if st != 0:
                                print(f"\nError: CRC read failed at 0x{addr:06X}: {status_name(st)}", file=sys.stderr)
                                return 1
                        else:
                            cur_crc = zlib.crc32(radio.k10_read_sector(addr)) & 0xFFFFFFFF
                        if cur_crc == expected_crc:
                            same += 1
                            if idx % 32 == 0 or idx == total:
                                print(f"  [{idx:4d}/{total}] 0x{addr:06X} unchanged ({same} same, {written} written)")
                            continue

                    diff += 1
                    print(f"  [{idx:4d}/{total}] 0x{addr:06X} restoring...", end="", flush=True)
                    if use_raw:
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
                            print(f" FAILED verify (got=0x{verify_crc:08X}, expected=0x{expected_crc:08X})", file=sys.stderr)
                            return 1
                    else:
                        for off in range(0, SECTOR_SIZE, RAW_CHUNK_SIZE):
                            radio.k10_write_block(addr + off, sector_data[off:off + RAW_CHUNK_SIZE])
                        verify_crc = zlib.crc32(radio.k10_read_sector(addr)) & 0xFFFFFFFF
                        if verify_crc != expected_crc:
                            print(f" FAILED verify (got=0x{verify_crc:08X}, expected=0x{expected_crc:08X})", file=sys.stderr)
                            return 1
                    written += 1
                    print(f" OK (0x{verify_crc:08X})")

                elapsed = time.monotonic() - t0
                print(f"\nDone in {elapsed:.1f}s: {total} checked, {same} unchanged, {diff} differed, {written} restored.")

        # Pass 2: Explicit calibration restore via stock 0x02C5
        if args.restore_calibration and cal_data is not None:
            rc = _restore_calibration(radio, cal_data, args.apply, args.yes)
            if rc != 0:
                return rc
    return 0


def cmd_erase(args: argparse.Namespace) -> int:
    ranges = resolve_ranges(args.region, args.ranges, full=False)
    if not ranges:
        print("Error: specify at least one --region or --range.", file=sys.stderr)
        return 2
    sectors, skipped = collect_sectors(ranges, max_size=FLASH_TOTAL_4M, allow_calibration=False)
    print(f"Target erase: {format_ranges(sectors)} ({len(sectors)} sectors)")
    for s in skipped:
        print(f"Protected   : skipping 0x{s:06X} ({PROTECTED_SECTORS[s]})")
    if not args.apply:
        print("\nMode: DRY-RUN (nothing erased; pass --apply to erase).")
        return 0
    if not confirm_or_abort(f"ERASE {len(sectors)} sectors ({format_ranges(sectors)})?", args.yes):
        print("Cancelled by user.")
        return 1
    with RadioClient(args.port, baudrate=args.baud) as radio:
        raw_ok, fw_ver, _ = detect_raw_rw(radio)
        if not raw_ok:
            print("Error: firmware does not support 0x073A sector erase.", file=sys.stderr)
            return 1
        print(f"Firmware: {fw_ver}")
        for idx, addr in enumerate(sectors, 1):
            st = radio.erase_sector(addr)
            if st != 0:
                print(f"FAILED at 0x{addr:06X}: {status_name(st)}", file=sys.stderr)
                return 1
            if idx % 16 == 0 or idx == len(sectors):
                print(f"  [{idx:4d}/{len(sectors)}] erased up to 0x{addr:06X}")
    print("Erase complete.")
    return 0


def cmd_reboot(args: argparse.Namespace) -> int:
    with RadioClient(args.port, baudrate=args.baud) as radio:
        radio.reboot()
        print("Reboot command (0x05DD) sent.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Power-user external SPI flash tool for UV-K10 Pro (dump / verify / restore / erase)."
    )
    parser.add_argument("--port", required=True, help="Serial port (e.g. COM5, /dev/ttyACM0, /dev/cu.usbmodemXXXX).")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate (default: 115200).")
    sub = parser.add_subparsers(dest="command", required=True)

    # info
    p_info = sub.add_parser("info", help="Probe firmware version, protocol support, calibration & key headers.")
    p_info.set_defaults(func=cmd_info)

    # dump
    p_dump = sub.add_parser("dump", help="Dump full flash or a contiguous region to a .bin file.")
    p_dump.add_argument("output", help="Output .bin path.")
    p_dump.add_argument("--region", action="append", choices=sorted(REGION_PRESETS.keys()))
    p_dump.add_argument("--range", dest="ranges", action="append", type=parse_range)
    p_dump.add_argument("--proto", choices=("auto", "raw", "k10"), default="auto")
    p_dump.add_argument("--resume", action="store_true", help="Resume an interrupted dump into the existing file.")
    p_dump.set_defaults(func=cmd_dump)

    # verify
    p_ver = sub.add_parser("verify", help="Compare a backup .bin against the radio (read-only CRC-32 diff).")
    p_ver.add_argument("backup", help="Backup .bin path (4 KiB calibration, 2 MiB, or 4 MiB).")
    p_ver.add_argument("--full", action="store_true", help="Verify the entire backup file.")
    p_ver.add_argument("--region", action="append", choices=sorted(REGION_PRESETS.keys()))
    p_ver.add_argument("--range", dest="ranges", action="append", type=parse_range)
    p_ver.add_argument("--proto", choices=("auto", "raw", "k10"), default="auto")
    p_ver.set_defaults(func=cmd_verify)

    # restore
    p_res = sub.add_parser("restore", help="Restore regions, full flash (--full), and/or calibration.")
    p_res.add_argument("backup", help="Backup .bin path (4 KiB calibration, 2 MiB, or 4 MiB).")
    p_res.add_argument("--full", action="store_true", help="Restore the entire backup file (protected sectors skipped unless opted in).")
    p_res.add_argument("--region", action="append", choices=sorted(REGION_PRESETS.keys()))
    p_res.add_argument("--range", dest="ranges", action="append", type=parse_range)
    p_res.add_argument("--restore-calibration", action="store_true", help="Explicitly restore 0x020000-0x020FFF via stock 0x02C5.")
    p_res.add_argument("--proto", choices=("auto", "raw", "k10"), default="auto")
    p_res.add_argument("--force-write", action="store_true", help="Rewrite sectors even if CRC-32 already matches.")
    p_res.add_argument("--apply", action="store_true", help="Actually write to flash (default is dry-run).")
    p_res.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt.")
    p_res.set_defaults(func=cmd_restore)

    # erase
    p_er = sub.add_parser("erase", help="Erase 4 KiB sectors via 0x073A (protected sectors always skipped).")
    p_er.add_argument("--region", action="append", choices=sorted(REGION_PRESETS.keys()))
    p_er.add_argument("--range", dest="ranges", action="append", type=parse_range)
    p_er.add_argument("--apply", action="store_true", help="Actually erase sectors (default is dry-run).")
    p_er.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt.")
    p_er.set_defaults(func=cmd_erase)

    # reboot
    p_rb = sub.add_parser("reboot", help="Reboot the radio (0x05DD).")
    p_rb.set_defaults(func=cmd_reboot)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
