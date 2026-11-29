#!/bin/sh
# Safe eMMC repartitioning script for JDCloud ER2 (SLD64G, 119783424 sectors).
# Strictly preserves p1..p20 (sectors 34..72737: SBL1..WIFIFW_1, U-Boot, ART).
# Rebuilds p21..p24 for Native Debian 13 (Trixie):
#   p21: 0:HLOS  (32 MiB,  sectors    72738..   138273) - FIT kernel + DTB
#   p22: rootfs  (16 GiB,  sectors   139264.. 33693695) - ext4 /
#   p23: swap    (2 GiB,   sectors 33693696.. 37887999) - linux-swap
#   p24: data    (39.05GiB,sectors 37888000..119779327) - ext4 /data
#
# MUST be run from initramfs/RAM root (not while p22/p23/p24 are mounted!).
set -eu

DEV="/dev/mmcblk0"

if [ "${CONFIRM_ER2_REPARTITION:-}" != "YES" ]; then
  echo "Refusing to run without CONFIRM_ER2_REPARTITION=YES"
  exit 1
fi

TOTAL_SECTORS=$(cat /sys/block/mmcblk0/size)
echo "Detected $DEV total sectors: $TOTAL_SECTORS"
if [ "$TOTAL_SECTORS" -lt 119783424 ]; then
  echo "ERROR: Unexpected eMMC size ($TOTAL_SECTORS < 119783424). Aborting!"
  exit 1
fi

# Verify p20 ends at 72737 before modifying anything
P20_START=$(cat /sys/block/mmcblk0/mmcblk0p20/start)
P20_SIZE=$(cat /sys/block/mmcblk0/mmcblk0p20/size)
P20_END=$((P20_START + P20_SIZE - 1))
echo "Verified p20: start=$P20_START size=$P20_SIZE end=$P20_END"
if [ "$P20_END" -ne 72737 ]; then
  echo "ERROR: p20 end ($P20_END) != 72737! Aborting to protect boot partitions!"
  exit 1
fi

# Ensure no partitions >= 21 are mounted
for p in 21 22 23 24 25 26 27; do
  if grep -q "^${DEV}p${p} " /proc/mounts 2>/dev/null; then
    echo "ERROR: ${DEV}p${p} is mounted! Unmount first."
    exit 1
  fi
done

echo "Removing old partitions >= 21..."
for p in $(seq 27 -1 21); do
  if [ -e "${DEV}p${p}" ]; then
    parted -s "$DEV" rm "$p"
  fi
done

echo "Creating p21 (0:HLOS, 32 MiB)..."
parted -s "$DEV" unit s mkpart "0:HLOS" 72738 138273

echo "Creating p22 (rootfs, 16 GiB, 4 MiB aligned)..."
parted -s "$DEV" unit s mkpart "rootfs" ext4 139264 33693695

echo "Creating p23 (swap, 2 GiB, 4 MiB aligned)..."
parted -s "$DEV" unit s mkpart "swap" linux-swap 33693696 37887999

echo "Creating p24 (data, ~39.05 GiB, 4 MiB aligned)..."
parted -s "$DEV" unit s mkpart "data" ext4 37888000 119779327

partprobe "$DEV" 2>/dev/null || blockdev --rereadpt "$DEV" || true
sleep 1

echo "=== New GPT layout ==="
parted -s "$DEV" unit s print
echo "=== Formatting filesystems ==="
mkfs.ext4 -F -L er2-root "${DEV}p22"
mkswap -L er2-swap "${DEV}p23"
mkfs.ext4 -F -L er2-data "${DEV}p24"
blkid "${DEV}p21" "${DEV}p22" "${DEV}p23" "${DEV}p24" || true
echo "=== REPARTITION COMPLETE ==="
