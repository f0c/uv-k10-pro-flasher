# Safe External Flash Restore (`restore_ext_flash.py`)

Command-line utility for restoring selected regions of a full 2 MiB or 4 MiB external SPI flash backup (`.bin`) to a UV-K10 Pro running custom firmware with `ENABLE_FEAT_F4HWN_EXT_FLASH_RW` enabled.

## Why a CLI Script Instead of the Web UI

The stock K10 write command (`0x02C5`) accepts addresses below `0x1FF000`, which includes the factory calibration sector (`0x020000-0x020FFF`). To eliminate any risk of accidental calibration erasure, this script:

- **Never calls `0x02C5`.** It only uses `0x0514` (handshake) and `0x073A` / `0x073C` / `0x073E` (erase / write / CRC-32), where the custom firmware enforces hard protection on the calibration sector (`MB_ERR_PROTECTED`).
- **Always skips protected sectors** with no override flag:
  - `0x020000-0x020FFF` (4 KiB factory calibration)
  - `0x1FF000-0x1FFFFF` (4 KiB stock device info)
- **Probes firmware support first** via a read-only `0x073E` CRC-32 check and aborts immediately if the running firmware does not support it.
- **Checks calibration CRC-32 before and after** the restore to verify the sector remained unchanged.
- **Defaults to dry-run.** Nothing is erased or written unless `--apply` is passed.
- **Compares CRC-32 per 4 KiB sector** before erasing to skip unchanged sectors, skips all-`0xFF` chunks during writes, and verifies CRC-32 again after each modified sector is written.

## Requirements

- Python 3.8+
- `pyserial`:

```bash
pip install pyserial
```

- Radio powered on normally (not in DFU mode) and connected via USB-C.
- Custom firmware built with `ENABLE_FEAT_F4HWN_EXT_FLASH_RW`.

## Usage

### 1. Dry-run (preview target sectors, no serial writes)

```bash
python3 restore_ext_flash.py --port /dev/cu.usbmodemXXXX backup.bin --region stock
```

### 2. Verify-only (CRC-32 diff against the radio, no writes)

```bash
python3 restore_ext_flash.py --port /dev/cu.usbmodemXXXX backup.bin --region all --verify-only
```

### 3. Restore named region presets

```bash
python3 restore_ext_flash.py --port COM5 backup.bin --region stock --apply
```

Available `--region` presets (repeatable):

| Preset | Physical Address Range | Contents |
|---|---|---|
| `stock-low` | `0x000000-0x01FFFF` | Stock settings, channels, and logs |
| `stock-assets` | `0x050000-0x0AFFFF` | Stock assets (including Si4732 SSB patch at `0x0A0000`) |
| `stock` | `0x000000-0x01FFFF`, `0x021000-0x02FFFF`, `0x050000-0x0AFFFF` | All stock areas except calibration |
| `all` | `0x000000-0x3FFFFF` (or `0x1FFFFF` for 2 MiB files) | Full backup except protected sectors |

### 4. Restore a custom 4 KiB-aligned range

```bash
python3 restore_ext_flash.py --port /dev/ttyACM0 backup.bin --range 0x000000:0x020000 --apply
```

The `--range START:END` argument uses an exclusive end address, must be aligned to `0x1000` (4 KiB), and can be repeated. Even if a range covers `0x020000` or `0x1FF000`, those two sectors are automatically skipped.

## Typical Serial Port Names

- **Windows**: `COM3`, `COM4`, `COM5`, ... (check Device Manager)
- **macOS**: `/dev/cu.usbmodem*`
- **Linux**: `/dev/ttyACM0` (or `/dev/ttyUSB0`)

## Troubleshooting

- **`firmware did not respond to 0x073E`**: The radio is either running stock/older firmware without raw external-flash RW support, or is in DFU mode instead of normal boot. The script intentionally refuses to fall back to `0x02C5`.
- **`Timed out waiting for reply 0x0515`**: Verify the serial port, unplug/replug USB-C, and close any browser tab or terminal holding the port open.
- **Permission denied on Linux**: Run with the appropriate dialout group (`sudo usermod -aG dialout $USER`, then re-login).
- **Backup size mismatch**: Full UV-K10 Pro backups are 4 MiB (`4,194,304` bytes); pre-1.2.0 backups are 2 MiB (`2,097,152` bytes).
