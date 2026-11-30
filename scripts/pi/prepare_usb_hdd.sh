#!/usr/bin/env bash
# Identify, partition-check and (only after explicit typed confirmation) format the USB HDD as ext4.
#
#   scripts/pi/prepare_usb_hdd.sh                 -> list candidate disks, change nothing
#   scripts/pi/prepare_usb_hdd.sh /dev/sda        -> format /dev/sda1 (creates the partition table!)
#
# HARDWARE WARNINGS (read before blaming software):
#  * Portable 2.5" HDDs draw up to ~1 A at spin-up. The Pi 4 USB ports can brown out -> random disconnects,
#    corrupted databases. Use a GOOD QUALITY USB 3 cable (short), and/or the HDD's own power supply,
#    or a POWERED USB 3 hub. Use the official 5.1 V / 3 A Pi supply.
#  * Some USB-SATA bridges need the UAS driver quirk disabled (see docs/STORAGE.md) to be stable.
. "$(dirname "$0")/lib.sh"
[ "$(id -u)" -ne 0 ] || die "Run as a normal user; sudo is used internally."

list_disks() {
  echo "Block devices (look for the USB HDD by SIZE and MODEL):"
  lsblk -o NAME,SIZE,TYPE,TRAN,MODEL,SERIAL,FSTYPE,UUID,MOUNTPOINTS
  echo; echo "Stable IDs:"; ls -l /dev/disk/by-id/ 2>/dev/null | grep -v -E 'part|-> ../../mmcblk' | awk '{print $9, $10, $11}' | grep usb || true
}

if [ $# -eq 0 ]; then list_disks; echo; echo "Re-run with the device to format, e.g.: $0 /dev/sda"; exit 0; fi

DEV="$1"
[[ "$DEV" =~ ^/dev/(sd[a-z]|nvme[0-9]n[0-9])$ ]] || die "Give the WHOLE disk (e.g. /dev/sda), not a partition. Got: $DEV"
[ -b "$DEV" ] || die "$DEV is not a block device"
case "$DEV" in /dev/mmcblk*) die "That is the SD card!";; esac

TRAN=$(lsblk -dno TRAN "$DEV" || true)
ROOT_DISK=$(lsblk -no PKNAME "$(findmnt -no SOURCE /)" 2>/dev/null || true)
[ "/dev/$ROOT_DISK" != "$DEV" ] || die "$DEV holds the running root filesystem!"
[ "$TRAN" = "usb" ] || die "$DEV is not on a USB transport (TRAN='$TRAN'). Refusing: too risky to guess."
if lsblk -no MOUNTPOINTS "$DEV" | grep -q .; then die "$DEV has mounted partitions. Unmount them first."; fi

echo "TARGET DISK:"; lsblk -o NAME,SIZE,MODEL,SERIAL,FSTYPE,LABEL,UUID "$DEV"
if lsblk -no FSTYPE "$DEV" | grep -q .; then warn "The disk ALREADY contains filesystem(s) shown above. ALL DATA WILL BE DESTROYED."; fi
SIZE=$(lsblk -dno SIZE "$DEV"); SERIAL=$(lsblk -dno SERIAL "$DEV")
echo
echo "To confirm, type exactly:  FORMAT $DEV $SIZE"
read -r -p "> " answer
[ "$answer" = "FORMAT $DEV $SIZE" ] || die "Confirmation did not match. Nothing was changed."

sudo parted -s "$DEV" mklabel gpt mkpart stockdata ext4 1MiB 100%
sudo partprobe "$DEV"; sleep 2
PART="${DEV}1"; [[ "$DEV" == *nvme* ]] && PART="${DEV}p1"
[ -b "$PART" ] || die "partition $PART did not appear"
# -m 1: reserve 1% (not the default 5%) for root; -E lazy_itable_init=0 so the first writes are not slow.
sudo mkfs.ext4 -F -m 1 -L stockdata -E lazy_itable_init=0 "$PART"
UUID=$(sudo blkid -s UUID -o value "$PART")
info "Formatted $PART  UUID=$UUID  serial=$SERIAL"
echo "Next:  scripts/pi/configure_storage.sh $UUID"
