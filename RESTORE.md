# External Flash CLI Tool (`restore_ext_flash.py`)

Power-user command-line utility for inspecting, dumping, verifying, restoring, and erasing the UV-K10 Pro's 4 MiB external SPI flash (works with both custom firmware and stock firmware).

## Capabilities

| Subcommand | Description |
|---|---|
| `info` | Probe firmware version, protocol support (`0x073x` raw RW vs. stock `0x02C3`/`0x02C5`), calibration CRC-32 / battery calibration, and SSTV picture header (`0x300000`). |
| `dump` | Back up the full 4 MiB flash or any contiguous region (`--resume` supported). Prints CRC-32 and SHA-256 on completion. |
| `verify` | Read-only CRC-32 diff of a 4 KiB / 2 MiB / 4 MiB backup against the radio. |
| `restore` | Selective or full (`--full`) restore, plus explicit calibration restore (`--restore-calibration`). Dry-run by default; requires `--apply`. |
| `erase` | Erase 4 KiB-aligned sectors via `0x073A` (protected sectors always skipped; requires `--apply`). |
| `reboot` | Send `0x05DD` to reboot the radio. |

## Safety Design

- **Dry-run by default.** Neither `restore` nor `erase` touches flash without `--apply`.
- **Factory calibration (`0x020000-0x020FFF`)** is skipped unless `--restore-calibration` is explicitly passed. When enabled, it uses the stock K10 protocol (`0x02BC` / `0x02C3` / `0x02C5`, plain CRC-16/0x8408) with full read-back CRC-32 verification and a confirmation prompt (bypass with `--yes`).
- **Stock device info (`0x1FF000-0x1FFFFF`)** is always skipped with no override flag.
- **Unchanged sectors are skipped** by default (CRC-32 comparison). Pass `--force-write` to rewrite every sector in range.
- **Protocol selection (`--proto auto|raw|k10`)**:
  - `raw` uses custom firmware commands `0x0738` / `0x073A` / `0x073C` / `0x073E` (full 4 MiB read/write/erase/CRC-32).
  - `k10` uses stock commands `0x02C3` / `0x02C5` (works on stock firmware too; writes allowed on `< 0x1FF000` and `0x300000-0x3FFFFF`).

## Requirements

- Python 3.8+
- `pyserial`:

```bash
pip install pyserial
```

## Region Presets (`--region`)

| Preset | Physical Address Range | Contents |
|---|---|---|
| `cal` | `0x020000-0x020FFF` | Factory calibration (4 KiB) |
| `stock-low` | `0x000000-0x01FFFF` | Stock settings, channels, and logs |
| `stock-assets` | `0x050000-0x0AFFFF` | Stock assets (including Si4732 SSB patch at `0x0A0000`) |
| `stock` | `0x000000-0x01FFFF`, `0x021000-0x02FFFF`, `0x050000-0x0AFFFF` | All stock areas except calibration |
| `multiboot` | `0x030000-0x04FFFF`, `0x102000-0x181FFF` | Multiboot slots |
| `apps` | `0x200000-0x27FFFF` | Overlay app slots (64 × 8 KiB) |
| `sstv` | `0x300000-0x31CFFF` | SSTV colour picture |
| `all-2m` | `0x000000-0x1FFFFF` | First 2 MiB |
| `all-4m` / `all` | `0x000000-0x3FFFFF` | Full 4 MiB |

## Examples

```bash
# 1. Inspect radio & protocol support
python3 restore_ext_flash.py --port /dev/cu.usbmodemXXXX info

# 2. Full 4 MiB backup (resumable if interrupted)
python3 restore_ext_flash.py --port COM5 dump k10_full_4MB.bin --region all-4m --resume

# 3. Dump calibration only (4 KiB)
python3 restore_ext_flash.py --port COM5 dump k10_cal.bin --region cal

# 4. Verify a backup against the radio (read-only)
python3 restore_ext_flash.py --port COM5 verify k10_full_4MB.bin --full

# 5. Full restore (skips calibration & device info by default)
python3 restore_ext_flash.py --port COM5 restore k10_full_4MB.bin --full --apply

# 6. Full restore INCLUDING factory calibration (with confirmation prompt)
python3 restore_ext_flash.py --port COM5 restore k10_full_4MB.bin --full --restore-calibration --apply

# 7. Restore calibration ONLY from a 4 KiB dump (works on stock & custom FW)
python3 restore_ext_flash.py --port COM5 restore k10_cal.bin --restore-calibration --apply

# 8. Force-rewrite a custom range using stock 0x02C5
python3 restore_ext_flash.py --port COM5 restore backup.bin --range 0x000000:0x020000 --proto k10 --force-write --apply

# 9. Erase overlay apps area (custom FW only)
python3 restore_ext_flash.py --port COM5 erase --region apps --apply

# 10. Reboot radio
python3 restore_ext_flash.py --port COM5 reboot
```
