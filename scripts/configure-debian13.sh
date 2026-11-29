#!/bin/bash
# Configure native Debian 13 (Trixie) ARM64 inside chroot on JDCloud ER2
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

echo "=== [1/7] Running debootstrap --second-stage natively on ARM64 ==="
if [ -x /debootstrap/debootstrap ]; then
  /debootstrap/debootstrap --second-stage
fi

echo "=== [2/7] Hostname, Locale, Timezone, APT sources ==="
echo "er2-debian" > /etc/hostname
cat > /etc/hosts << 'EOF'
127.0.0.1	localhost
127.0.1.1	er2-debian
::1		localhost ip6-localhost ip6-loopback
EOF

cat > /etc/apt/sources.list.d/debian.sources << 'EOF'
Types: deb
URIs: https://deb.debian.org/debian
Suites: trixie trixie-updates
Components: main contrib non-free-firmware
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb
URIs: https://deb.debian.org/debian-security
Suites: trixie-security
Components: main contrib non-free-firmware
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
EOF
rm -f /etc/apt/sources.list

ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime
echo "Asia/Shanghai" > /etc/timezone
sed -i 's/^# *en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen
locale-gen || true
echo 'LANG=en_US.UTF-8' > /etc/default/locale

echo "=== [3/7] fstab, /data mountpoint, ZRAM & sysctl ==="
mkdir -p /data
cat > /etc/fstab << 'EOF'
LABEL=er2-root  /      ext4  defaults,noatime,errors=remount-ro  0  1
LABEL=er2-swap  none   swap  sw,pri=10                           0  0
LABEL=er2-data  /data  ext4  defaults,noatime,nofail             0  2
EOF

cat > /etc/default/zramswap << 'EOF'
ALGO=zstd
PERCENT=50
PRIORITY=100
EOF

cat > /etc/sysctl.d/99-er2-debian.conf << 'EOF'
vm.swappiness = 10
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr
EOF

echo "=== [4/7] Native DSA systemd-networkd configuration ==="
mkdir -p /etc/systemd/network

# Bring up CPU conduit eth1 so DSA user ports (wan, lan1..3) work
cat > /etc/systemd/network/10-eth1.network << 'EOF'
[Match]
Name=eth1

[Network]
LinkLocalAddressing=no
ConfigureWithoutCarrier=yes
EOF

# LAN bridge across QCA8386 DSA ports lan1, lan2, lan3
cat > /etc/systemd/network/20-br-lan.netdev << 'EOF'
[NetDev]
Name=br-lan
Kind=bridge
MACAddress=00:03:7f:ba:db:ad
EOF

cat > /etc/systemd/network/21-lan-ports.network << 'EOF'
[Match]
Name=lan1 lan2 lan3

[Network]
Bridge=br-lan
ConfigureWithoutCarrier=yes
EOF

cat > /etc/systemd/network/22-br-lan.network << 'EOF'
[Match]
Name=br-lan

[Network]
Address=192.168.26.1/24
DHCPServer=yes
ConfigureWithoutCarrier=yes

[DHCPServer]
PoolOffset=100
PoolSize=100
EmitDNS=yes
DNS=223.5.5.5 1.1.1.1
EOF

# WAN 2.5G port (DHCP client)
cat > /etc/systemd/network/30-wan.network << 'EOF'
[Match]
Name=wan

[Network]
DHCP=yes
IPv6AcceptRA=yes

[DHCPv4]
RouteMetric=100
EOF

# 10G/2.5G SFP+ port (up and ready; configure static/DHCP/bridge as desired)
cat > /etc/systemd/network/40-sfp.network << 'EOF'
[Match]
Name=sfp

[Network]
DHCP=yes
IPv6AcceptRA=yes
ConfigureWithoutCarrier=yes

[DHCPv4]
RouteMetric=200
EOF

# Disable ifupdown/dnsmasq conflicts so systemd-networkd manages everything cleanly
systemctl enable systemd-networkd.service || true
systemctl disable systemd-networkd-wait-online.service 2>/dev/null || true
systemctl enable systemd-resolved.service || true
systemctl disable dnsmasq.service 2>/dev/null || true
systemctl enable ssh.service || true
systemctl enable chrony.service 2>/dev/null || true
systemctl enable fstrim.timer 2>/dev/null || true
systemctl enable serial-getty@ttyMSM0.service || true

# Cap systemd-journald disk usage to protect eMMC longevity
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/99-er2.conf << 'EOF'
[Journal]
SystemMaxUse=64M
MaxRetentionSec=14day
EOF

echo "=== [5/7] Root password, SSH & U-Boot tools ==="
echo "root:debian" | chpasswd
mkdir -p /etc/ssh/sshd_config.d /root/.ssh
chmod 700 /root/.ssh
cat > /etc/ssh/sshd_config.d/99-er2.conf << 'EOF'
PermitRootLogin yes
PasswordAuthentication yes
EOF

if [ -f /tmp/er2_authorized_keys ]; then
  cat /tmp/er2_authorized_keys >> /root/.ssh/authorized_keys
  chmod 600 /root/.ssh/authorized_keys
  rm -f /tmp/er2_authorized_keys
fi

cat > /etc/udev/rules.d/60-er2-leds.rules << 'EOF'
ACTION=="add", SUBSYSTEM=="net", KERNEL=="sfp", RUN+="/bin/sh -c 'echo netdev > /sys/class/leds/green:sfp/trigger; echo sfp > /sys/class/leds/green:sfp/device_name; echo 1 > /sys/class/leds/green:sfp/link; echo 1 > /sys/class/leds/green:sfp/rx; echo 1 > /sys/class/leds/green:sfp/tx'"
EOF

cat > /etc/fw_env.config << 'EOF'
/dev/mmcblk0p13 0x0 0x40000
EOF

cat > /usr/local/sbin/er2-flash-kernel << 'EOF'
#!/bin/bash
# Safely flash a FIT kernel image (.itb) to JDCloud ER2 0:HLOS (/dev/mmcblk0p21)
set -euo pipefail
IMG="${1:?Usage: er2-flash-kernel <path-to-fit.itb>}"
PART="/dev/mmcblk0p21"
PART_LABEL=$(blkid -s PARTLABEL -o value "$PART" 2>/dev/null || true)
if [ "$PART_LABEL" != "0:HLOS" ]; then
  echo "ERROR: $PART PARTLABEL is '$PART_LABEL', expected '0:HLOS'!" >&2
  exit 1
fi
MAX_BYTES=$((32 * 1024 * 1024))
IMG_BYTES=$(stat -c%s "$IMG")
if [ "$IMG_BYTES" -gt "$MAX_BYTES" ]; then
  echo "ERROR: FIT image ($IMG_BYTES bytes) exceeds 32 MiB limit!" >&2
  exit 1
fi
# Verify FIT magic (0xd00dfeed)
MAGIC=$(od -An -tx1 -N4 "$IMG" | tr -d ' \n')
if [ "$MAGIC" != "d00dfeed" ]; then
  echo "ERROR: $IMG is not a valid FDT/FIT image (magic=$MAGIC)!" >&2
  exit 1
fi
echo "Flashing $IMG ($IMG_BYTES bytes) -> $PART (0:HLOS)..."
dd if="$IMG" of="$PART" bs=1M conv=fsync status=progress
sync
echo "Done. Reboot to boot the new kernel."
EOF
chmod +x /usr/local/sbin/er2-flash-kernel

echo "=== [6/7] Kernel modules depmod ==="
KVER=$(ls /lib/modules | head -n 1)
if [ -n "$KVER" ]; then
  depmod -a "$KVER"
fi

echo "=== [7/7] Clean up ==="
apt-get clean || true
echo "=== DEBIAN_13_CONFIGURE_COMPLETE ==="
