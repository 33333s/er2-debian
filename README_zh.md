# er2-debian

面向 **京东云太乙 Plus（JDCloud ER2 / IPQ5322）** 的 **原生 Debian 13 (Trixie) ARM64 + Linux 6.18 LTS + 高通 PPE 全硬件流卸载 + 定制 WebUI**。

[English](README.md) | 简体中文

---

## 界面预览

| 浅色主题（牛皮纸 × 蓝灰） | 深色主题（深蓝灰 × 暖牛皮纸） |
| --- | --- |
| ![总览 浅色](docs/screenshots/dashboard-light.png) | ![总览 深色](docs/screenshots/dashboard-dark.png) |

| PPE / NSS 硬件流卸载 | 10G SFP+ 光模块诊断 | QCA8386 DSA 交换机 |
| --- | --- | --- |
| ![PPE 硬件卸载](docs/screenshots/ppe-dark.png) | ![SFP+ 10G](docs/screenshots/sfp-light.png) | ![DSA 交换机](docs/screenshots/switch-light.png) |

---

## 硬件适配状态

| 组件 | 硬件规格 | 状态 |
| --- | --- | --- |
| **SoC / 内存** | Qualcomm IPQ5322 (4× Cortex-A53) / 2 GiB DDR | 正常工作，`zram0` (~1 GiB zstd) + 2 GiB swap |
| **4× 2.5GbE 电口** | QCA8386 DSA (`wan`, `lan1`–`lan3`) | 802.1Q DSA (`vsc73xx-8021q` + 硬件 VTU)，支持独立口、桥接、VLAN、FDB |
| **PPE / NSS 硬件卸载** | IPQ5332 PPE + EDMA (`ppe_offload`) | **双向全硬件流卸载 (`[HW_OFFLOAD]`)**，NAT 转发 >99.6% 绕过 CPU |
| **10G SFP+ 光口** | UNIPHY1 (`xgmac2`, I2C DDM, TX_DIS/LOS) | 10Gbps/Full 满速连通（实测 10G 光转电与光模块，DDM 温度/光功率完整） |
| **64 GB eMMC** | HS200 (`p1`–`p20` 原样保留) | `p21` 32M 内核，`p22` 16G `/`，`p23` 2G swap，`p24` 39G `/data` |
| **M.2 NVMe / USB 3.0** | PCIe1 Gen3 ×2 / DWC3 USB 3.0 | 内核内置驱动，插盘即用 |
| **温控 / LED / 按键** | 5× `tsens` / 4× GPIO LED / Reset & WPS | 全部就绪，`green:sfp` 自动绑定 `sfp` 链路活动 |

---

## 刷机方法

> **安全前提**：全程严格保留 eMMC 前 20 个底层分区（`p1`–`p20`，含 SBL1 / QSEE / U-Boot / ART），原厂 U-Boot 与恢复模式不受影响。

### 1. 准备工作
- 连接 **TTL 串口**（`115200 8N1`，`ttyMSM0`）和一根网线（电脑接路由器任意 LAN 口，电脑网口配置静态 IP，例如 `192.168.1.100/24`）。
- 从 [Releases](https://github.com/33333s/er2-debian/releases) 下载构建包放入仓库 `out/` 目录：
  - `er2-6.18.55-ramtest.itb`（带 initramfs 的临时 RAM 启动镜像）
  - `er2-6.18.55-debian.itb`（正式 Debian 13 内核 FIT 镜像）
  - `er2-repart-tools.tar.gz`（安全重分区工具包）
  - `er2-debian13-trixie-arm64-stage1.tar.gz`（Debian 13 ARM64 根文件系统）
- 克隆仓库并安装串口依赖：
  ```bash
  git clone https://github.com/33333s/er2-debian.git
  cd er2-debian
  pip install pyserial
  ```

### 2. 备份原机底层分区（强烈建议）
在原厂系统 Shell 中备份前 50 MiB（含 GPT、`p1`–`p20` 及原机 ART 校准数据）到电脑或 U 盘：
```bash
dd if=/dev/mmcblk0 of=/tmp/er2-p0_to_p21-50M.img bs=1M count=50
```

### 3. RAM 启动临时系统
通过 U-Boot 串口中断进入命令行，使用脚本或 TFTP 启动 `er2-6.18.55-ramtest.itb`（不改动原系统）：
```bash
# 方式 A：暂存到 eMMC 末尾空闲扇区并自动 RAM 启动
python tools/ramtest_boot.py out/er2-6.18.55-ramtest.itb --pc-ip 192.168.1.100 --port COM3

# 方式 B：在 U-Boot 命令行中通过 TFTP 直接加载到内存启动
# (电脑运行: python tools/tftp_serve.py out --bind 192.168.1.100)
setenv ipaddr 192.168.1.1
setenv serverip 192.168.1.100
tftpboot 0x44000000 er2-6.18.55-ramtest.itb
bootm 0x44000000
```
进入 RAM Shell 后，为当前插线网口配置同网段临时 IP：
```bash
ip link set eth1 up && ip link set lan2 up && ip addr add 192.168.1.2/24 dev lan2
```

### 4. 一键分区并刷入原生 Debian 13
```bash
python tools/deploy_debian13.py --pc-ip 192.168.1.100 --port COM3
```
脚本会自动完成：
1. 仅重划 `p21`–`p24`（`p1`–`p20` 零改动，内置严格校验）
2. 格式化 `er2-root` (16G) / `er2-swap` (2G) / `er2-data` (39G)
3. 解压 Debian 13 根文件系统并执行原生 `debootstrap --second-stage` 与网络/SSH 配置
4. 将 `er2-6.18.55-debian.itb` 写入 `p21` (`0:HLOS`) 并冷启动直进系统（~11 秒）

### 5. 安装 WebUI 与免登录终端
系统启动后，电脑网口改为自动获取 DHCP（将获得 `192.168.26.x`），上传并安装 WebUI：
```bash
scp -r webui root@192.168.26.1:/tmp/er2-webui-src
ssh root@192.168.26.1 "bash /tmp/er2-webui-src/install.sh && rm -rf /tmp/er2-webui-src"
```

### 6. 后续升级内核
在设备内直接运行内置安全刷写工具（自动校验 `0:HLOS` 分区名、32 MiB 上限与 FIT 魔数）：
```bash
er2-flash-kernel /boot/er2-6.18.55-debian.itb
reboot
```

---

## 使用方法

- **WebUI 地址**：`http://192.168.26.1/`
- **默认账号 / 密码**：`root` / `debian`（WebUI 与 SSH 通用，可在 WebUI「系统」页修改密码）
- **免登录 Web 终端**：WebUI 侧栏 **「终端」** 页签直接打开（或访问 `http://192.168.26.1:7681/`）。`nftables` 默认仅允许 `br-lan` 访问，WAN / SFP+ 侧全部拦截。
- **默认网口规划**（`systemd-networkd`）：
  - `br-lan` (`lan1` / `lan2` / `lan3`)：`192.168.26.1/24`，内置 DHCP 服务（`192.168.26.100`–`199`）
  - `wan`：2.5GbE WAN 口（DHCPv4 + IPv6 RA，路由优先级 100）
  - `sfp`：10G/2.5G SFP+ 光口（默认 DHCPv4 + IPv6 RA，可在 WebUI「SFP+」页一键切换为静态 IP 或桥接入 `br-lan` 作为 10G LAN 口）
- **WebUI 核心功能**：
  - **总览**：CPU 总/逐核负载、内存/ZRAM、连接数（区分 PPE 硬件/软件卸载）、全机 6 路温度、5 口物理面板、实时吞吐与负载曲线
  - **PPE / NSS**：硬件流卸载开关与接口选择、`ethtool` 网卡卸载、BBR/Qdisc/Conntrack 调优、EDMA 16 路 IRQ 一键均衡、NSS 时钟与端口/队列监控
  - **CPU / LED**：调速器、频率上下限、核心在线开关、多核 RPS、4 颗 GPIO LED 控制（自动持久化）
  - **SFP+ / 交换机 / NVMe / 网络 / 防火墙**：DDM 诊断、VLAN Filtering、FDB 转发表、NVMe SMART/格式化/挂载/TRIM、静态路由、端口转发 (DNAT)、自定义 nftables 规则、监听端口与 Conntrack 检索

### 救砖与回退

原厂 U-Boot 未改动，任何情况下均可通过 U-Boot 串口/TFTP 重新刷写 `0:HLOS`，或从自己备份的 `er2-p0_to_p21-50M.img` 恢复原机分区表。

---

## 目录结构

```text
er2-debian/
├── dts/        # Linux 6.18 设备树 (ipq5332-jdcloud-er2.dts)
├── kernel/     # 内核配置与 QCA8386 802.1Q PPE 硬件卸载补丁
├── scripts/    # FIT 模板、安全 eMMC 重分区与 Debian 13 配置脚本
├── tools/      # 串口、TFTP、RAM 启动与一键部署工具
├── webui/      # 零外部依赖 Python WebUI、Lucide 离线图标、ttyd 终端与安装脚本
├── hardware/   # 原机 FDT 反编译 DTS 与原厂 5.4 内核配置参考
└── docs/       # WebUI 实机截图
```

---

## 开源协议与上游致谢

本项目及预编译 Release 中所有内核驱动与组件均基于公开开源代码构建（**不含任何闭源/机密 QSDK NSS 固件**）：

| 组件 | 上游来源 | 开源协议 |
| --- | --- | --- |
| **ER2 WebUI、脚本与工具** | 本仓库自研 | `MIT` |
| **设备树与内核补丁** | `dts/`, `kernel/patches/` | `GPL-2.0-only` / `GPL-2.0-or-later` |
| **Linux 6.18.55 LTS 内核** | [kernel.org](https://www.kernel.org/) | `GPL-2.0-only` |
| **高通 IPQ5332 PPE / EDMA / PCS 驱动** | [perceival/openwrt-flint3](https://github.com/perceival/openwrt-flint3) (`cd14979`) — 高通上游开源 `ppe` 驱动 | `GPL-2.0-only` |
| **QCA8386 DSA 交换机驱动** | [openwrt/openwrt](https://github.com/openwrt/openwrt) (`ee8c7b7`) | `GPL-2.0` |
| **Debian 13 (Trixie) ARM64** | [debian.org](https://www.debian.org/) | DFSG / 自由软件 |
| **Lucide SVG 图标库** | [lucide.dev](https://lucide.dev/)（内置于 `webui/frontend/icons/`） | `ISC` |
| **ttyd Web 终端** | [tsl0922/ttyd](https://github.com/tsl0922/ttyd)（由 `webui/install.sh` 运行时下载） | `MIT` |

完整许可证见 [`LICENSE`](LICENSE)（MIT），各组件说明见 [`NOTICE.md`](NOTICE.md)。
