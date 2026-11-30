# Storage (USB HDD) guide

**Hardware warnings.** Portable 2.5" HDDs can draw ~1 A at spin-up; the Pi 4 USB ports may brown out -> disconnects and database corruption. Use a good-quality *short* USB 3 cable, the drive's own PSU or a *powered* USB 3 hub, and the official 5.1 V/3 A supply. Check `vcgencmd get_throttled` (must be `0x0`). Some USB-SATA bridges are unstable with UAS: if `dmesg` shows resets, add `usb-storage.quirks=VID:PID:u` to `/boot/firmware/cmdline.txt` (find VID:PID with `lsusb`).

**Layout** `/mnt/stockdata/{postgres,documents,market-data,backups/{daily,weekly},logs,export,cache}`; PostgreSQL data is on the HDD, never the microSD.

**Silent-SD-card-write protection (5 layers):** `nofail,x-systemd.automount` fstab by UUID (boot never blocks) -> `chattr +i` on the unmounted mount point -> marker file + `mountpoint` check before start (`assert_storage_mounted`) -> `stockintel.service` has `RequiresMountsFor`/`ConditionPathExists=marker` -> compose bind mounts use `create_host_path: false`, so a missing HDD makes containers fail instead of writing to the SD card.

**Monitoring:** `health_check.sh` (every 5 min via cron): mount, writable, free GB, inodes, dmesg USB/FS errors, SMART (`smartctl -d sat`, informational when the bridge does not pass SMART through), temperature/throttling, containers, API, last verified backup.
