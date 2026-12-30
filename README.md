# UV-K10 Pro Flasher

**https://f0c.github.io/uv-k10-pro-flasher/** installs [uv-k10-pro-firmware-custom](https://github.com/f0c/uv-k10-pro-firmware-custom) on the Quansheng UV-K10 Pro and manages its apps, pictures and backups. Choose the firmware version on top of the page: **2.0** (current) or **1.3.8** (the last 1.x).

给泉盛 UV-K10 Pro 安装 [uv-k10-pro-firmware-custom](https://github.com/f0c/uv-k10-pro-firmware-custom)，并管理小程序、图片和备份的网页。在页面顶部选固件版本：**2.0**（当前）或 **1.3.8**（1.x 最后一版）。

Needs Chrome, Edge or Opera on a computer (Web Serial). Everything runs in the browser; nothing from the radio is uploaded. The page only fetches the release files and a public counter of flashes.

需要电脑上的 Chrome、Edge 或 Opera。全部在浏览器里完成，电台里的数据不会上传；网页只下载发布文件，并给公开的烧写次数计数。

## From 1.x to 2.0 / 从 1.x 升级

1. **Backup & Restore**: make a full backup (about 30 minutes) and keep it. / 先做整片备份并保存好。
2. **Flash FW**: radio off, hold **PTT** while switching it on, then install the firmware. / 关机，按住 PTT 开机，安装固件。
3. Switch the radio on normally. **Apps**: “Tick those on the radio”, then “Download & install selected”. / 正常开机，到“小程序”页点“勾选电台上原有的”，再安装。

Channels and settings stay. Apps of 1.x do not run on 2.0 and are replaced by their 2.0 builds; their own settings are not carried over. / 信道和设置保留；1.x 的小程序换成 2.0 版，小程序自己的设置不会带过来。

**Back to 1.x / 退回 1.x**: choose 1.3.8, flash it, then install its apps or restore the backup made before. / 选 1.3.8 刷入，再装它的小程序，或恢复升级前的备份。

## How the two versions are kept apart / 两个版本怎么分开

Firmware 2.0 keeps its apps in a shared pool (428 pages of 4 KB, `App/apps/app_overlay.h`), 1.x in 64 fixed slots of 8 KB. Writing the one way to a radio that runs the other would spoil its apps, so each has a page of its own: `index.html` for 2.0, `1.x.html` for 1.3.8. Both ask the radio first and write no apps, and 1.x no full restore, when it runs the other generation; the page then offers to switch.

The release lists are `manifest-v2.json` (2.x) and `manifest.json` (1.3.8) on the firmware repository's Pages; `?manifest=<url>` takes another one. `stock/` holds the manufacturer's firmware and screen data.

## Test

```bash
python3 tests/sim.py ../uv-k10-pro-firmware-custom SITE BACKUP_1X.bin
```

Runs both pages in headless Chrome against a simulated radio: for 2.0 the firmware's own app-pool functions, for 1.x a model of its slots. `SITE` is what the firmware's `tools/release_manifest.py --out` and `tools/release_keep_1x.sh` write, `BACKUP_1X.bin` a 4 MB backup of a radio with firmware 1.3.x. The bootloader is not simulated.

## Soft-Power Switch Rescue / 软开关救砖

If bad firmware prevents the soft power switch from resetting into DFU:
1. Remove the battery and unplug USB-C for **30 seconds**.
2. Flip the power switch to **ON** first.
3. Hold **PTT**, insert the battery, and plug in USB-C.
