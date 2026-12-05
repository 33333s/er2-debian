# er2-debian

**Native Debian 13 (Trixie) ARM64 + Linux 6.18 LTS + Full Qualcomm PPE Hardware Offload + Custom WebUI** for **JDCloud ER2 (IPQ5322)**.

English | [简体中文](README_zh.md)

---

## Screenshots

| Light Theme (Kraft Paper & Blue-Gray) | Dark Theme (Deep Blue-Gray & Kraft Tan) |
| --- | --- |
| ![Dashboard Light](docs/screenshots/dashboard-light.png) | ![Dashboard Dark](docs/screenshots/dashboard-dark.png) |

| PPE / NSS Hardware Offload | 10G SFP+ Diagnostics | QCA8386 DSA Switch |
| --- | --- | --- |
| ![PPE Offload](docs/screenshots/ppe-dark.png) | ![SFP+ 10G](docs/screenshots/sfp-light.png) | ![DSA Switch](docs/screenshots/switch-light.png) |

---

## Hardware Support

| Component | Hardware | Status |
| --- | --- | --- |
| **SoC / RAM** | Qualcomm IPQ5322 (4× Cortex-A53) / 2 GiB DDR | Working, `zram0` (~1 GiB zstd) + 2 GiB swap |
| **4× 2.5GbE Switch** | QCA8386 DSA (`wan`, `lan1`–`lan3`) | 802.1Q DSA (`vsc73xx-8021q` + HW VTU), bridge, VLAN filtering, FDB |
| **PPE / NSS Offload** | IPQ5332 PPE + EDMA (`ppe_offload`) | **Full bidirectional HW flow offload (`[HW_OFFLOAD]`)**, >99.6% NAT packets bypass CPU |
| **10G SFP+ Cage** | UNIPHY1 (`xgmac2`, I2C DDM, TX_DIS/LOS) | 10Gbps/Full verified (10G copper & optical modules, full DDM telemetry) |
| **64 GB eMMC** | HS200 (`p1`–`p20` untouched) | `p21` 32M kernel, `p22` 16G `/`, `p23` 2G swap, `p24` 39G `/data` |
| **M.2 NVMe / USB 3.0** | PCIe1 Gen3 ×2 / DWC3 USB 3.0 | Built-in kernel drivers, plug-and-play |
| **Thermal / LEDs / Keys** | 5× `tsens` / 4× GPIO LEDs / Reset & WPS | Fully working (`green:sfp` bound to `sfp` netdev trigger) |

---

## Flashing Guide

> **Safety Notice**: Factory eMMC partitions `p1`–`p20` (SBL1, QSEE, U-Boot, ART) are never touched. Stock U-Boot and recovery remain intact.

1. **Prerequisites**
   - Connect **TTL UART** (`115200 8N1`, `ttyMSM0`) and an Ethernet cable from your PC (set a static IP such as `192.168.1.100/24`) to a LAN port on the ER2.
   - Download the prebuilt artifacts from [Releases](https://github.com/33333s/er2-debian/releases) into `out/`:
     - `er2-6.18.55-ramtest.itb`
     - `er2-6.18.55-debian.itb`
     - `er2-repart-tools.tar.gz`
     - `er2-debian13-trixie-arm64-stage1.tar.gz`
   - Clone this repository and install `pyserial`:
     ```bash
     git clone https://github.com/33333s/er2-debian.git
     cd er2-debian
     pip install pyserial
     ```

2. **Back up factory partitions (recommended)**
   From the stock shell, dump the first 50 MiB (GPT + `p1`–`p20` + ART calibration) to external storage:
   ```bash
   dd if=/dev/mmcblk0 of=/tmp/er2-p0_to_p21-50M.img bs=1M count=50
   ```

3. **RAM-boot the installer kernel**
   ```bash
   # Option A: Stage to unused end-of-eMMC scratch sectors and RAM-boot via U-Boot
   python tools/ramtest_boot.py out/er2-6.18.55-ramtest.itb --pc-ip 192.168.1.100 --port COM3

   # Option B: TFTP boot directly from U-Boot prompt
   # (Host: python tools/tftp_serve.py out --bind 192.168.1.100)
   setenv ipaddr 192.168.1.1
   setenv serverip 192.168.1.100
   tftpboot 0x44000000 er2-6.18.55-ramtest.itb
   bootm 0x44000000
   ```
   Assign a temporary IP on the active DSA port in the RAM shell:
   ```bash
   ip link set eth1 up && ip link set lan2 up && ip addr add 192.168.1.2/24 dev lan2
   ```

4. **Repartition `p21`–`p24` and deploy Debian 13**
   ```bash
   python tools/deploy_debian13.py --pc-ip 192.168.1.100 --port COM3
   ```
   This script safely repartitions only `p21`–`p24`, extracts Debian 13 ARM64, runs native `debootstrap --second-stage`, flashes `er2-6.18.55-debian.itb` to `0:HLOS` (`p21`), and cold-boots straight into Debian (~11s).

5. **Install WebUI & Passwordless Web Shell**
   Switch your PC Ethernet back to DHCP (gets `192.168.26.x`), then install the WebUI:
   ```bash
   scp -r webui root@192.168.26.1:/tmp/er2-webui-src
   ssh root@192.168.26.1 "bash /tmp/er2-webui-src/install.sh && rm -rf /tmp/er2-webui-src"
   ```

6. **Future kernel upgrades**
   ```bash
   er2-flash-kernel /boot/er2-6.18.55-debian.itb
   reboot
   ```

---

## Usage

- **WebUI**: `http://192.168.26.1/` — default credentials: `root` / `debian` (same for SSH; changeable under **System**).
- **Passwordless Web Shell**: Built into the **Terminal** tab (`ttyd` on port `7681`). Protected by `nftables` `input` drop policy — reachable on `br-lan` only, blocked on `wan` and `sfp`.
- **Default Interfaces** (`systemd-networkd`):
  - `br-lan` (`lan1`, `lan2`, `lan3`): `192.168.26.1/24` with built-in DHCP server (`192.168.26.100`–`199`)
  - `wan`: 2.5GbE WAN (DHCPv4 + IPv6 RA, metric 100)
  - `sfp`: 10G/2.5G SFP+ (DHCPv4 + IPv6 RA by default; switchable in WebUI to Static IP or 10G LAN bridge port)
- **WebUI Features**: Real-time telemetry & charts (CPU/RAM/conntrack/6-zone thermals), PPE hardware flow offload & EDMA IRQ balancing, CPU governor/freq/RPS & GPIO LED persistence, SFP+ DDM/EEPROM diagnostics, QCA8386 DSA switch/VLAN/FDB management, NVMe SMART/mount/format/TRIM, `nftables` firewall/DNAT/port monitor, and light/dark themes.

### Recovery

Stock U-Boot is untouched. At any time you can re-flash `0:HLOS` over U-Boot UART/TFTP, or restore the factory partition table from your `er2-p0_to_p21-50M.img` backup.

---

## Repository Layout

```text
er2-debian/
├── dts/        # Linux 6.18 device tree (ipq5332-jdcloud-er2.dts)
├── kernel/     # Kernel configs & QCA8386 802.1Q PPE offload patch
├── scripts/    # FIT template, safe eMMC repartition & Debian 13 setup scripts
├── tools/      # Serial, TFTP, RAM-boot & automated deployment helpers
├── webui/      # Zero-dependency Python WebUI, Lucide SVG icons, ttyd shell & installer
├── hardware/   # Stock FDT DTS & 5.4 kernel config reference
└── docs/       # WebUI screenshots
```

---

## Open-Source Licenses & Upstream Credits

All drivers and components used in this project and its prebuilt releases are open source (no proprietary QSDK NSS firmware blobs):

| Component | Source | License |
| --- | --- | --- |
| **ER2 WebUI, scripts & tools** | This repository | `MIT` |
| **Device Tree & Kernel Patch** | `dts/`, `kernel/patches/` | `GPL-2.0-only` / `GPL-2.0-or-later` |
| **Linux Kernel 6.18.55 LTS** | [kernel.org](https://www.kernel.org/) | `GPL-2.0-only` |
| **Qualcomm IPQ5332 PPE / EDMA / PCS drivers** | [perceival/openwrt-flint3](https://github.com/perceival/openwrt-flint3) (`cd14979`) — upstream Qualcomm `ppe` driver | `GPL-2.0-only` |
| **QCA8386 DSA switch driver** | [openwrt/openwrt](https://github.com/openwrt/openwrt) (`ee8c7b7`) | `GPL-2.0` |
| **Debian 13 (Trixie) ARM64** | [debian.org](https://www.debian.org/) | DFSG / Free Software |
| **Lucide SVG Icons** | [lucide.dev](https://lucide.dev/) (bundled in `webui/frontend/icons/`) | `ISC` |
| **ttyd Web Terminal** | [tsl0922/ttyd](https://github.com/tsl0922/ttyd) (installed at runtime by `webui/install.sh`) | `MIT` |

Full license text: [`LICENSE`](LICENSE) (MIT). Per-component notes: [`NOTICE.md`](NOTICE.md).
