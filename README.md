# UV-K10 Pro Flasher

Web Serial flasher and manager dedicated to **uv-k10-pro-firmware-custom** (F4HWN v7.0 for Quansheng UV-K10 Pro).

专用于 **uv-k10-pro-firmware-custom**（泉盛 UV-K10 Pro 的 F4HWN v7.0 自定义固件）的 Web Serial 在线烧录与管理工具。

> **Local only / 纯本地运行**：All flashing, slot management, app installation, and calibration backups run directly in your browser via Web Serial API (desktop Chrome / Edge / Opera). No firmware or radio data is ever uploaded.
>
> 如需烧录或管理 **uv-k10-pro-ble-firmware**（4 槽位 `K10B`）及旧版固件，请使用 `uv-k10-pro-ble-firmware/uv-k10-pro-flasher-desktop` 中的桌面工具（macOS 原生 App + Python 脚本）。

## Features (`index.html`)

| Feature | Protocol / Region | Details |
|---|---|---|
| **Latest release (online)** | `manifest.json` on `f0c.github.io/uv-k10-pro-firmware-custom` | Loads the firmware and the K10 apps built by the firmware repository's release workflow (tag `v<version>`), checks size and SHA-256, and writes them directly to the radio in one click. Apps marked **K10** were written or changed for the K10; the others are upstream sources built for the K10. `?manifest=<url>` points to another manifest. |
| **Restore stock firmware** | `stock/*.raw.bin` (DFU, same as below) | One-click restore of the manufacturer's firmware: English v8.02.16 or Chinese v8.01.49 raw images (unpacked from the stock `_publish.bin`), size and SHA-256 checked before flashing. Calibration is not touched. |
| **DFU Firmware Flash** | `0x02C0 / 0x02D8 / 0x02C1 / 0x02C2` (`0x08002000`, 120 KiB) | Supports raw `.bin`, F4HWN v7.0 `FWAT` release packages (auto-strips external assets before DFU), and official `_publish.bin` (auto-decrypt). Never touches the 8 KiB bootloader or `0x020000` calibration. |
| **External FW Assets (`FW_ASSETS`)** | `0x0750–0x0757` (16 KiB per slot, `FWA1`) | Syncs external fonts/menu strings after DFU boot (or standalone `.assets.bin`) with `build_id` verification and live LCD reload. |
| **5-Slot Multiboot (`FMB1`)** | `0x0720–0x0729` (Slot 0 `0x030000`, Slots 1–4 `0x102000–0x181FFF`) | Read-only status/CRC check for Slot 0 (firmware-managed backup); erase, write, auto-sync `FWAT` assets, on-radio CRC-32 verify, and Config Bank 1–4 reset (`0x0728`) for Slots 1–4. Hold **MENU** at power-on to switch. |
| **Overlay Apps (64 Slots, `FAP1`)** | `0x0730–0x0737`, `0x0760–0x0761` (`0x200000–0x27FFFF`, 64 × 8 KiB; firmware before 1.2.0: `0x1A2000`, 46 slots) | Drag-and-drop batch install/update of `APP_TARGET=k10` `.app` files (same-name updates preserve 16 B local config), per-slot `.app` backup, and uninstall. |
| **SSTV Colour Picture (`SPIC`)** | `0x02BC + 0x02C3 / 0x02C5` (`0x300000–0x31C20F`, 115,216 B) | Converts any local image to 320×240 BT.601 YCbCr 4:2:0 (`SPIC` header + CRC-32) with cover/contain preview and uploads it to external flash for `SSTV` colour transmission in all 14 modes (firmware 1.2.0+). |
| **Full Backup (4 MB)** | `0x02BC + 0x02C3` (`0x000000–0x3FFFFF`) | Read-only backup of the whole 4 MiB external flash (about 30 min). Firmware before 1.2.0 stops at `0x1FF000`; the part read is still saved. |
| **Calibration Backup** | `0x02BC + 0x02C3` (`0x020000–0x020FFF`, 4 KiB) | Read-only backup of factory calibration (squelch, 7-band TX power, battery ADC, crystal) with SHA-256 verification. Works on both stock and custom firmware. |

## Quick Start

1. **Back up calibration first**: Power on normally, connect USB-C, open **Calibration / 校准备份**, read and download `k10_calibration_0x020000_*.bin`.
2. **Flash main firmware (DFU)**: Click **Load latest firmware** (or select a `.bin` yourself), power off, **hold PTT while switching power on** until the progress bar appears, and click **Flash Main FW (DFU)**.
3. **Sync external assets (if applicable)**: If your build enables `ENABLE_FEAT_F4HWN_FW_ASSETS` (`FWAT` package), power on normally after DFU and click **Sync Assets to Running Slot**.
4. **Install Overlay Apps**: Power on normally, open **Apps (64 Slots)**, tick apps under **Latest released apps** and click **Download & install selected** to write them straight to the radio in one step (or drag local `build/Apps-K10/*.app` files below and click **Batch Install / Update**).

## Soft-Power Switch Rescue / 软开关救砖

If bad firmware prevents the soft power switch from resetting into DFU:
1. Remove the battery and unplug USB-C for **30 seconds**.
2. Flip the power switch to **ON** first.
3. Hold **PTT**, insert the battery, and plug in USB-C.

## Related Repositories

- `f0c/uv-k10-pro-firmware-custom` — F4HWN v7.0 custom firmware for UV-K10 Pro (5 slots + 64 overlay apps)
- `f0c/uv-k10-pro-ble-firmware` — BLE-centric UV-K10 Pro firmware (includes `uv-k10-pro-flasher-desktop/` macOS App & Python CLI/GUI)
- `f0c/uvk10ble` — iOS companion app for UV-K10 Pro
