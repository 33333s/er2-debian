"""Hardware and OS control operations for JDCloud ER2 Native Debian WebUI."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from firewall_mgr import (
    apply_firewall,
    get_live_ruleset,
    load_firewall_config,
    save_firewall_config,
)

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,32}$")
SAFE_MAC_RE = re.compile(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
SAFE_CIDR_RE = re.compile(r"^[0-9a-fA-F:./]{3,45}$")
SAFE_HOST_RE = re.compile(r"^[a-zA-Z0-9._:-]{1,128}$")
SAFE_DEV_RE = re.compile(r"^/dev/(nvme\d+n\d+(p\d+)?|mmcblk\d+p\d+|sd[a-z]\d*)$")

SWITCH_PORTS = ["sfp", "wan", "lan1", "lan2", "lan3", "eth1"]
DSA_USER_PORTS = ["wan", "lan1", "lan2", "lan3"]


def _run(cmd: list, timeout: int = 10) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "Command timed out"
    except Exception as e:
        return 1, "", str(e)


def _read(path: str, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return default


def _write(path: str, val: str) -> tuple[bool, str]:
    try:
        Path(path).write_text(str(val), encoding="utf-8")
        return True, ""
    except Exception as e:
        return False, str(e)


# =============================================================================
# 1. PPE / NSS LINK & OFFLOAD CONTROL
# =============================================================================
def get_ppe_status() -> dict:
    fw_cfg = load_firewall_config()
    debugfs_files = {}
    for name in ["port_rx", "port_tx", "qm", "cpu_code", "bm", "l2_forward", "parse", "vlan_rx", "vlan_tx"]:
        debugfs_files[name] = _read(f"/sys/kernel/debug/ppe/{name}")

    edma = {}
    for name in ["rx_ring_stats", "tx_ring_stats", "err_stats"]:
        edma[name] = _read(f"/sys/kernel/debug/ppe/edma/stats/{name}")

    # Parse structured PPE port & queue stats
    ports = {}
    for m in re.finditer(r"(\d+)/(\d+)\(port=(\d+)\)", debugfs_files.get("port_rx", "")):
        p = int(m.group(3))
        if p not in ports:
            ports[p] = {"port": p, "name": {0: "CPU (EDMA)", 1: "Port 1 (eth1 / QCA8386)", 2: "Port 2 (sfp 10G)"}.get(p, f"Port {p}"), "rx_pkts": int(m.group(1)), "rx_drop": int(m.group(2)), "tx_pkts": 0, "tx_drop": 0}
    for m in re.finditer(r"(\d+)/(\d+)\(port=(\d+)\)", debugfs_files.get("port_tx", "")):
        p = int(m.group(3))
        ports.setdefault(p, {"port": p, "name": f"Port {p}", "rx_pkts": 0, "rx_drop": 0, "tx_pkts": 0, "tx_drop": 0})
        ports[p]["tx_pkts"] = int(m.group(1))
        ports[p]["tx_drop"] = int(m.group(2))

    queues = []
    for m in re.finditer(r"(\d+)/(\d+)/(\d+)\(queue=(\d+)\)", debugfs_files.get("qm", "")):
        queues.append({
            "queue": int(m.group(4)),
            "tx": int(m.group(1)),
            "pend": int(m.group(2)),
            "drop": int(m.group(3)),
        })

    # NIC offloads via ethtool -k
    nic_offloads = {}
    tracked_features = [
        "hw-tc-offload", "rx-checksumming", "tx-checksumming",
        "tcp-segmentation-offload", "generic-receive-offload",
        "rx-gro-list", "rx-udp-gro-forwarding",
    ]
    for dev in ["sfp", "eth1"]:
        rc, out, _ = _run(["ethtool", "-k", dev])
        feats = {}
        if rc == 0:
            for line in out.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    k = k.strip()
                    if k in tracked_features:
                        feats[k] = {
                            "on": v.strip().startswith("on"),
                            "fixed": "[fixed]" in v,
                            "raw": v.strip(),
                        }
        nic_offloads[dev] = feats

    # EDMA IRQs across 4 cores
    irqs = []
    for line in _read("/proc/interrupts").splitlines():
        if any(tag in line for tag in ("txcmpl_", "rxdesc_", "3a000000", "misc")):
            parts = line.split()
            if len(parts) >= 7 and parts[0].endswith(":"):
                irq_num = parts[0].rstrip(":")
                irqs.append({
                    "irq": irq_num,
                    "cpus": [int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])],
                    "name": parts[-1],
                    "affinity": _read(f"/proc/irq/{irq_num}/smp_affinity_list"),
                })

    # Sysctl forwarding & acceleration knobs
    sysctls = {
        "ip_forward": _read("/proc/sys/net/ipv4/ip_forward") == "1",
        "ipv6_forward": _read("/proc/sys/net/ipv6/conf/all/forwarding") == "1",
        "tcp_congestion_control": _read("/proc/sys/net/ipv4/tcp_congestion_control"),
        "available_cc": _read("/proc/sys/net/ipv4/tcp_available_congestion_control").split(),
        "default_qdisc": _read("/proc/sys/net/core/default_qdisc"),
        "nf_conntrack_max": int(_read("/proc/sys/net/netfilter/nf_conntrack_max", "65536") or 65536),
        "nf_conntrack_count": int(_read("/proc/sys/net/netfilter/nf_conntrack_count", "0") or 0),
        "nf_conntrack_tcp_be_liberal": _read("/proc/sys/net/netfilter/nf_conntrack_tcp_be_liberal") == "1",
    }

    # NSSCC clocks summary
    nss_clks = []
    for line in _read("/sys/kernel/debug/clk/clk_summary").splitlines():
        if any(k in line for k in ("nss_cc_ppe", "nss_cc_edma", "nss_cc_port1_rx_clk ", "nss_cc_port1_tx_clk ", "nss_cc_port2_rx_clk ", "nss_cc_port2_tx_clk ", "nss_cc_port1_mac_clk", "nss_cc_port2_mac_clk")):
            cols = line.split()
            if len(cols) >= 5:
                nss_clks.append({"name": cols[0], "enabled": int(cols[1]) > 0, "rate_mhz": round(int(cols[4]) / 1_000_000, 2)})

    # Live flowtable check
    live_ft = ""
    rc, out, _ = _run(["nft", "list", "flowtable", "inet", "er2_fw", "ft_ppe"])
    if rc == 0:
        live_ft = out.strip()

    return {
        "offload_mode": fw_cfg.get("ppe_offload_mode", "hw"),
        "ppe_devices": fw_cfg.get("ppe_devices", ["sfp", "wan", "lan1", "lan2", "lan3"]),
        "live_flowtable": live_ft,
        "ports": [ports[k] for k in sorted(ports.keys())],
        "queues": queues,
        "nic_offloads": nic_offloads,
        "edma_irqs": irqs,
        "sysctls": sysctls,
        "nss_clocks": nss_clks,
        "debugfs": debugfs_files,
        "edma_stats": edma,
    }


def update_ppe_config(data: dict) -> dict:
    errors = []

    # 1. Flowtable offload mode / devices
    if "offload_mode" in data or "ppe_devices" in data:
        fw_cfg = load_firewall_config()
        if "offload_mode" in data and data["offload_mode"] in ("hw", "sw", "off"):
            fw_cfg["ppe_offload_mode"] = data["offload_mode"]
        if "ppe_devices" in data and isinstance(data["ppe_devices"], list):
            fw_cfg["ppe_devices"] = [d for d in data["ppe_devices"] if d in SWITCH_PORTS]
        res = save_firewall_config(fw_cfg, apply_now=True)
        if not res.get("ok"):
            errors.append("nftables: " + res.get("error", "failed"))

    # 2. NIC ethtool -K feature toggle
    if "nic_feature" in data:
        nf = data["nic_feature"]
        dev = nf.get("dev", "")
        feat = nf.get("feature", "")
        state = "on" if nf.get("on") else "off"
        allowed_feats = {
            "hw-tc-offload": "hw-tc-offload",
            "rx-checksumming": "rx",
            "tx-checksumming": "tx",
            "tcp-segmentation-offload": "tso",
            "generic-receive-offload": "gro",
            "rx-gro-list": "rx-gro-list",
            "rx-udp-gro-forwarding": "rx-udp-gro-forwarding",
        }
        if dev in ("sfp", "eth1") and feat in allowed_feats:
            rc, _, err = _run(["ethtool", "-K", dev, allowed_feats[feat], state])
            if rc != 0:
                errors.append(f"ethtool -K {dev} {feat}: {err.strip()}")

    # 3. Sysctls
    sysctl_updates = {}
    if "ip_forward" in data:
        sysctl_updates["net.ipv4.ip_forward"] = "1" if data["ip_forward"] else "0"
    if "ipv6_forward" in data:
        sysctl_updates["net.ipv6.conf.all.forwarding"] = "1" if data["ipv6_forward"] else "0"
    if "tcp_congestion_control" in data and data["tcp_congestion_control"] in ("bbr", "cubic", "reno"):
        sysctl_updates["net.ipv4.tcp_congestion_control"] = data["tcp_congestion_control"]
    if "default_qdisc" in data and data["default_qdisc"] in ("fq", "fq_codel", "pfifo_fast", "cake"):
        sysctl_updates["net.core.default_qdisc"] = data["default_qdisc"]
    if "nf_conntrack_max" in data:
        val = max(4096, min(262144, int(data["nf_conntrack_max"])))
        sysctl_updates["net.netfilter.nf_conntrack_max"] = str(val)
    if "nf_conntrack_tcp_be_liberal" in data:
        sysctl_updates["net.netfilter.nf_conntrack_tcp_be_liberal"] = "1" if data["nf_conntrack_tcp_be_liberal"] else "0"

    if sysctl_updates:
        for k, v in sysctl_updates.items():
            rc, _, err = _run(["sysctl", "-w", f"{k}={v}"])
            if rc != 0:
                errors.append(f"sysctl {k}: {err.strip()}")
        _persist_sysctl(sysctl_updates)

    # 4. Auto-balance EDMA IRQs across 4 cores
    if data.get("balance_edma_irqs"):
        idx = 0
        for line in _read("/proc/interrupts").splitlines():
            if any(tag in line for tag in ("txcmpl_", "rxdesc_")):
                parts = line.split()
                if parts and parts[0].endswith(":"):
                    irq_num = parts[0].rstrip(":")
                    _write(f"/proc/irq/{irq_num}/smp_affinity_list", str(idx % 4))
                    idx += 1

    return {"ok": len(errors) == 0, "errors": errors, "status": get_ppe_status()}


def _persist_sysctl(updates: dict):
    conf = Path("/etc/sysctl.d/99-er2-debian.conf")
    existing = {}
    if conf.exists():
        for line in conf.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                existing[k.strip()] = v.strip()
    existing.update(updates)
    lines = [f"{k} = {v}" for k, v in existing.items()]
    conf.write_text("\n".join(lines) + "\n", encoding="utf-8")


# =============================================================================
# 2. CPU & LED CONTROL
# =============================================================================
def get_cpu_status() -> dict:
    base = "/sys/devices/system/cpu/cpu0/cpufreq"
    avail_freqs = [int(x) for x in _read(f"{base}/scaling_available_frequencies").split() if x.isdigit()]
    avail_govs = _read(f"{base}/scaling_available_governors").split()
    cores = []
    for i in range(4):
        cpath = f"/sys/devices/system/cpu/cpu{i}"
        online = True if i == 0 else (_read(f"{cpath}/online", "1") == "1")
        cur_f = int(_read(f"{cpath}/cpufreq/scaling_cur_freq", "0") or 0)
        cores.append({
            "id": i,
            "online": online,
            "cur_freq_khz": cur_f,
            "cur_freq_mhz": round(cur_f / 1000),
        })

    # LEDs
    leds = []
    led_root = Path("/sys/class/leds")
    if led_root.exists():
        for p in sorted(led_root.iterdir()):
            trig_raw = _read(str(p / "trigger"))
            m = re.search(r"\[([^\]]+)\]", trig_raw)
            cur_trig = m.group(1) if m else "none"
            avail_trigs = [t.strip("[]") for t in trig_raw.split()]
            leds.append({
                "name": p.name,
                "brightness": int(_read(str(p / "brightness"), "0") or 0),
                "max_brightness": int(_read(str(p / "max_brightness"), "1") or 1),
                "trigger": cur_trig,
                "available_triggers": avail_trigs,
            })

    # RPS status for sfp & eth1
    rps = {}
    for dev in ["sfp", "eth1"]:
        masks = []
        qdir = Path(f"/sys/class/net/{dev}/queues")
        if qdir.exists():
            for rq in sorted(qdir.glob("rx-*")):
                masks.append({"queue": rq.name, "rps_cpus": _read(str(rq / "rps_cpus"))})
        rps[dev] = masks

    return {
        "model": "Qualcomm IPQ5322 (4x ARM Cortex-A53)",
        "driver": _read(f"{base}/scaling_driver"),
        "governor": _read(f"{base}/scaling_governor"),
        "available_governors": avail_govs,
        "available_frequencies_khz": avail_freqs,
        "min_freq_khz": int(_read(f"{base}/scaling_min_freq", "0") or 0),
        "max_freq_khz": int(_read(f"{base}/scaling_max_freq", "0") or 0),
        "cur_freq_khz": int(_read(f"{base}/scaling_cur_freq", "0") or 0),
        "boost": _read(f"{base}/boost") == "1",
        "cores": cores,
        "leds": leds,
        "rps": rps,
    }


HW_CONFIG_FILE = Path("/etc/er2-webui/hw.json")
DEFAULT_HW_CONFIG = {
    "governor": "schedutil",
    "min_freq_khz": 1100000,
    "max_freq_khz": 1500000,
    "boost": False,
    "rps_enable": False,
    "leds": {
        "green:sfp": {"trigger": "netdev"},
    },
}


def load_hw_config() -> dict:
    HW_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not HW_CONFIG_FILE.exists():
        HW_CONFIG_FILE.write_text(json.dumps(DEFAULT_HW_CONFIG, indent=2), encoding="utf-8")
        return json.loads(json.dumps(DEFAULT_HW_CONFIG))
    try:
        merged = json.loads(json.dumps(DEFAULT_HW_CONFIG))
        data = json.loads(HW_CONFIG_FILE.read_text(encoding="utf-8"))
        merged.update(data)
        return merged
    except Exception:
        return json.loads(json.dumps(DEFAULT_HW_CONFIG))


def save_hw_config(cfg: dict) -> None:
    HW_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    HW_CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def apply_saved_hw_config() -> None:
    cfg = load_hw_config()
    update_cpu_config({
        "governor": cfg.get("governor"),
        "min_freq_khz": cfg.get("min_freq_khz"),
        "max_freq_khz": cfg.get("max_freq_khz"),
        "boost": cfg.get("boost", False),
        "rps_enable": cfg.get("rps_enable", False),
        "_persist": False,
    })
    for lname, lcfg in (cfg.get("leds") or {}).items():
        payload = {"name": lname}
        payload.update(lcfg)
        update_cpu_config({"led": payload, "_persist": False})


def update_cpu_config(data: dict) -> dict:
    errors = []
    persist = data.get("_persist", True)
    hw_cfg = load_hw_config() if persist else None
    base = "/sys/devices/system/cpu/cpu0/cpufreq"
    avail_freqs = [int(x) for x in _read(f"{base}/scaling_available_frequencies").split() if x.isdigit()]
    avail_govs = _read(f"{base}/scaling_available_governors").split()

    # Preset shortcuts
    preset = data.get("preset")
    if preset == "performance":
        data["governor"] = "performance"
        if avail_freqs:
            data["min_freq_khz"] = max(avail_freqs)
            data["max_freq_khz"] = max(avail_freqs)
    elif preset == "balanced":
        data["governor"] = "schedutil"
        if avail_freqs:
            data["min_freq_khz"] = min(avail_freqs)
            data["max_freq_khz"] = max(avail_freqs)
    elif preset == "powersave":
        data["governor"] = "schedutil"
        if avail_freqs:
            data["min_freq_khz"] = min(avail_freqs)
            data["max_freq_khz"] = min(avail_freqs)

    if "governor" in data and data["governor"] in avail_govs:
        ok, err = _write(f"{base}/scaling_governor", data["governor"])
        if not ok:
            errors.append(f"governor: {err}")
        elif hw_cfg is not None:
            hw_cfg["governor"] = data["governor"]

    if "max_freq_khz" in data and data["max_freq_khz"] is not None and int(data["max_freq_khz"]) in avail_freqs:
        ok, err = _write(f"{base}/scaling_max_freq", str(int(data["max_freq_khz"])))
        if not ok:
            errors.append(f"max_freq: {err}")
        elif hw_cfg is not None:
            hw_cfg["max_freq_khz"] = int(data["max_freq_khz"])

    if "min_freq_khz" in data and data["min_freq_khz"] is not None and int(data["min_freq_khz"]) in avail_freqs:
        ok, err = _write(f"{base}/scaling_min_freq", str(int(data["min_freq_khz"])))
        if not ok:
            errors.append(f"min_freq: {err}")
        elif hw_cfg is not None:
            hw_cfg["min_freq_khz"] = int(data["min_freq_khz"])

    if "boost" in data and data["boost"] is not None:
        ok, err = _write(f"{base}/boost", "1" if data["boost"] else "0")
        if not ok:
            errors.append(f"boost: {err}")
        elif hw_cfg is not None:
            hw_cfg["boost"] = bool(data["boost"])

    if "core_online" in data:
        cid = int(data["core_online"].get("id", 0))
        on = bool(data["core_online"].get("online", True))
        if cid in (1, 2, 3):
            ok, err = _write(f"/sys/devices/system/cpu/cpu{cid}/online", "1" if on else "0")
            if not ok:
                errors.append(f"cpu{cid}: {err}")

    if "rps_enable" in data and data["rps_enable"] is not None:
        mask = "f" if data["rps_enable"] else "0"
        for dev in ["sfp", "eth1"]:
            qdir = Path(f"/sys/class/net/{dev}/queues")
            if qdir.exists():
                for rq in qdir.glob("rx-*"):
                    _write(str(rq / "rps_cpus"), mask)
        if hw_cfg is not None:
            hw_cfg["rps_enable"] = bool(data["rps_enable"])

    if "led" in data:
        led = data["led"]
        lname = led.get("name", "")
        if SAFE_NAME_RE.match(lname) and Path(f"/sys/class/leds/{lname}").exists():
            if "trigger" in led and SAFE_NAME_RE.match(led["trigger"]):
                _write(f"/sys/class/leds/{lname}/trigger", led["trigger"])
                if led["trigger"] == "netdev" and lname == "green:sfp":
                    _write(f"/sys/class/leds/{lname}/device_name", "sfp")
                    _write(f"/sys/class/leds/{lname}/link", "1")
                    _write(f"/sys/class/leds/{lname}/rx", "1")
                    _write(f"/sys/class/leds/{lname}/tx", "1")
            if "brightness" in led:
                _write(f"/sys/class/leds/{lname}/brightness", "1" if int(led["brightness"]) > 0 else "0")
            if hw_cfg is not None:
                hw_cfg.setdefault("leds", {})[lname] = {
                    k: led[k] for k in ("trigger", "brightness") if k in led
                }

    if hw_cfg is not None:
        save_hw_config(hw_cfg)

    return {"ok": len(errors) == 0, "errors": errors, "status": get_cpu_status()}


# =============================================================================
# 3. NVME & STORAGE CONTROL
# =============================================================================
def get_nvme_status() -> dict:
    # PCIe devices
    pci_devs = []
    pci_root = Path("/sys/bus/pci/devices")
    if pci_root.exists():
        for d in sorted(pci_root.iterdir()):
            pci_devs.append({
                "slot": d.name,
                "vendor": _read(str(d / "vendor")),
                "device": _read(str(d / "device")),
                "class": _read(str(d / "class")),
                "link_speed": _read(str(d / "current_link_speed")),
                "link_width": _read(str(d / "current_link_width")),
                "max_speed": _read(str(d / "max_link_speed")),
                "max_width": _read(str(d / "max_link_width")),
            })
    _, lspci_out, _ = _run(["lspci"])

    # NVMe devices via nvme list -o json
    nvme_list = []
    rc, out, _ = _run(["nvme", "list", "-o", "json"])
    if rc == 0 and out.strip():
        try:
            nvme_list = json.loads(out).get("Devices", [])
        except Exception:
            pass

    # SMART info for each NVMe
    nvme_smart = {}
    for dev in nvme_list:
        path = dev.get("DevicePath", "")
        if path and SAFE_DEV_RE.match(path):
            rc2, out2, _ = _run(["nvme", "smart-log", path, "-o", "json"])
            if rc2 == 0 and out2.strip():
                try:
                    sm = json.loads(out2)
                    if "temperature" in sm and sm["temperature"] > 200:
                        sm["temperature_c"] = round(sm["temperature"] - 273.15, 1)
                    nvme_smart[path] = sm
                except Exception:
                    pass

    # Block devices (lsblk -J)
    blocks = []
    rc, out, _ = _run(["lsblk", "-J", "-o", "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINT,MODEL,TRAN"])
    if rc == 0 and out.strip():
        try:
            blocks = json.loads(out).get("blockdevices", [])
        except Exception:
            pass

    # Disk usage for mounted filesystems
    mounts = []
    for mp in ["/", "/data", "/mnt/nvme"]:
        if os.path.ismount(mp) or mp == "/":
            try:
                u = shutil.disk_usage(mp)
                mounts.append({
                    "mountpoint": mp,
                    "total": u.total,
                    "used": u.used,
                    "free": u.free,
                    "percent": round(u.used / u.total * 100, 1) if u.total else 0.0,
                })
            except Exception:
                pass

    return {
        "pci_devices": pci_devs,
        "lspci": lspci_out.strip(),
        "nvme_devices": nvme_list,
        "nvme_smart": nvme_smart,
        "blockdevices": blocks,
        "mounts": mounts,
    }


def nvme_action(data: dict) -> dict:
    action = data.get("action", "")
    if action == "rescan":
        ok, err = _write("/sys/bus/pci/rescan", "1")
        return {"ok": ok, "error": err, "status": get_nvme_status()}

    if action == "fstrim":
        mp = data.get("mountpoint", "/")
        if mp not in ("/", "/data", "/mnt/nvme") and not re.match(r"^/mnt/[a-zA-Z0-9_-]+$", mp):
            return {"ok": False, "error": "Invalid mountpoint"}
        rc, out, err = _run(["fstrim", "-v", mp], timeout=30)
        return {"ok": rc == 0, "output": out.strip(), "error": err.strip()}

    if action == "mount":
        dev = data.get("device", "")
        mp = data.get("mountpoint", "/mnt/nvme")
        if not SAFE_DEV_RE.match(dev) or not re.match(r"^/mnt/[a-zA-Z0-9_-]+$", mp):
            return {"ok": False, "error": "Invalid device or mountpoint (/mnt/...)"}
        Path(mp).mkdir(parents=True, exist_ok=True)
        rc, out, err = _run(["mount", dev, mp])
        if rc == 0 and data.get("persist_fstab"):
            rc_b, uuid_out, _ = _run(["blkid", "-s", "UUID", "-o", "value", dev])
            rc_t, fstype_out, _ = _run(["blkid", "-s", "TYPE", "-o", "value", dev])
            uuid = uuid_out.strip()
            fstype = fstype_out.strip() or "auto"
            if rc_b == 0 and uuid:
                fstab = Path("/etc/fstab")
                lines = [l for l in fstab.read_text(encoding="utf-8").splitlines() if f" {mp} " not in l and f"UUID={uuid}" not in l]
                lines.append(f"UUID={uuid}  {mp}  {fstype}  defaults,noatime,nofail  0  2")
                fstab.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"ok": rc == 0, "output": out.strip(), "error": err.strip(), "status": get_nvme_status()}

    if action == "umount":
        mp = data.get("mountpoint", "/mnt/nvme")
        if not re.match(r"^/mnt/[a-zA-Z0-9_-]+$", mp):
            return {"ok": False, "error": "Can only unmount under /mnt/..."}
        rc, out, err = _run(["umount", mp])
        return {"ok": rc == 0, "output": out.strip(), "error": err.strip(), "status": get_nvme_status()}

    if action == "format_ext4":
        dev = data.get("device", "")
        label = data.get("label", "er2-nvme")
        if not re.match(r"^/dev/nvme\d+n\d+(p\d+)?$", dev):
            return {"ok": False, "error": "Safety guard: format only allowed on /dev/nvme* devices"}
        if not re.match(r"^[a-zA-Z0-9_-]{1,16}$", label):
            return {"ok": False, "error": "Invalid label"}
        rc, out, err = _run(["mkfs.ext4", "-F", "-L", label, dev], timeout=60)
        return {"ok": rc == 0, "output": out.strip(), "error": err.strip(), "status": get_nvme_status()}

    return {"ok": False, "error": f"Unknown action: {action}"}


# =============================================================================
# 4. SFP+ CONTROL
# =============================================================================
def get_sfp_status() -> dict:
    # ethtool sfp
    _, eth_out, _ = _run(["ethtool", "sfp"])
    link_info = {}
    for line in eth_out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            link_info[k.strip()] = v.strip()

    # ethtool -m sfp (EEPROM / DDM)
    rc_m, eep_out, _ = _run(["ethtool", "-m", "sfp"])
    eeprom = {}
    if rc_m == 0:
        for line in eep_out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                eeprom[k.strip()] = v.strip()

    # debugfs sfp state
    sfp_state = {}
    sfp_state_files = list(Path("/sys/kernel/debug").glob("sfp*/state"))
    if sfp_state_files:
        for line in _read(str(sfp_state_files[0])).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                sfp_state[k.strip()] = v.strip()

    # ethtool -a sfp (pause)
    _, pause_out, _ = _run(["ethtool", "-a", "sfp"])
    pause = {"rx": "on" in pause_out.lower(), "tx": "on" in pause_out.lower(), "raw": pause_out.strip()}
    for line in pause_out.splitlines():
        if line.strip().startswith("RX:"):
            pause["rx"] = "on" in line.lower()
        elif line.strip().startswith("TX:"):
            pause["tx"] = "on" in line.lower()

    # Role from 40-sfp.network
    net_cfg = _read("/etc/systemd/network/40-sfp.network")
    role = "wan_dhcp"
    static_ip = ""
    gateway = ""
    if "Bridge=br-lan" in net_cfg:
        role = "bridge_lan"
    elif "Address=" in net_cfg:
        role = "static"
        m = re.search(r"Address=(\S+)", net_cfg)
        if m:
            static_ip = m.group(1)
        mg = re.search(r"Gateway=(\S+)", net_cfg)
        if mg:
            gateway = mg.group(1)

    # IP & operstate
    ip_info = _get_iface_ip("sfp")
    led_trig_raw = _read("/sys/class/leds/green:sfp/trigger")
    lm = re.search(r"\[([^\]]+)\]", led_trig_raw)

    return {
        "present": eeprom.get("Identifier") is not None or sfp_state.get("Module state") == "present",
        "operstate": _read("/sys/class/net/sfp/operstate", "down"),
        "carrier": _read("/sys/class/net/sfp/carrier", "0") == "1",
        "mac": _read("/sys/class/net/sfp/address"),
        "mtu": int(_read("/sys/class/net/sfp/mtu", "1500") or 1500),
        "ips": ip_info,
        "link": link_info,
        "eeprom": eeprom,
        "state_machine": sfp_state,
        "pause": pause,
        "role": role,
        "static_ip": static_ip,
        "gateway": gateway,
        "led_trigger": lm.group(1) if lm else "none",
    }


def update_sfp_config(data: dict) -> dict:
    errors = []

    if "admin_up" in data:
        state = "up" if data["admin_up"] else "down"
        rc, _, err = _run(["ip", "link", "set", "sfp", state])
        if rc != 0:
            errors.append(err.strip())

    if "pause" in data:
        rx = "on" if data["pause"].get("rx", True) else "off"
        tx = "on" if data["pause"].get("tx", True) else "off"
        rc, _, err = _run(["ethtool", "-A", "sfp", "rx", rx, "tx", tx])
        if rc != 0:
            errors.append(f"pause: {err.strip()}")

    if "mtu" in data:
        mtu = max(576, min(9000, int(data["mtu"])))
        rc, _, err = _run(["ip", "link", "set", "sfp", "mtu", str(mtu)])
        if rc != 0:
            errors.append(f"mtu: {err.strip()}")

    if "role" in data:
        role = data["role"]
        net_file = Path("/etc/systemd/network/40-sfp.network")
        fw_cfg = load_firewall_config()
        if role == "wan_dhcp":
            net_file.write_text(
                "[Match]\nName=sfp\n\n[Network]\nDHCP=yes\nIPv6AcceptRA=yes\nConfigureWithoutCarrier=yes\n\n[DHCPv4]\nRouteMetric=200\n",
                encoding="utf-8",
            )
            if "sfp" not in fw_cfg["wan_ifaces"]:
                fw_cfg["wan_ifaces"].append("sfp")
        elif role == "bridge_lan":
            net_file.write_text(
                "[Match]\nName=sfp\n\n[Network]\nBridge=br-lan\nConfigureWithoutCarrier=yes\n",
                encoding="utf-8",
            )
            fw_cfg["wan_ifaces"] = [w for w in fw_cfg["wan_ifaces"] if w != "sfp"]
        elif role == "static":
            sip = str(data.get("static_ip", "")).strip()
            gw = str(data.get("gateway", "")).strip()
            if not SAFE_CIDR_RE.match(sip) or "/" not in sip:
                return {"ok": False, "error": "Invalid static CIDR (e.g. 192.168.68.2/24)"}
            lines = ["[Match]", "Name=sfp", "", "[Network]", f"Address={sip}", "ConfigureWithoutCarrier=yes"]
            if gw and SAFE_CIDR_RE.match(gw):
                lines.append(f"Gateway={gw}")
            net_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            if "sfp" not in fw_cfg["wan_ifaces"]:
                fw_cfg["wan_ifaces"].append("sfp")
        save_firewall_config(fw_cfg, apply_now=True)
        _run(["networkctl", "reload"])
        _run(["networkctl", "reconfigure", "sfp"])

    if "led_trigger" in data and SAFE_NAME_RE.match(data["led_trigger"]):
        update_cpu_config({"led": {"name": "green:sfp", "trigger": data["led_trigger"]}})

    return {"ok": len(errors) == 0, "errors": errors, "status": get_sfp_status()}


# =============================================================================
# 5. SWITCH CONTROL (QCA8386 DSA + BRIDGE VLAN/FDB)
# =============================================================================
def get_switch_status() -> dict:
    ports = []
    # Bridge members
    rc_b, out_b, _ = _run(["bridge", "-j", "link", "show"])
    br_members = {}
    if rc_b == 0 and out_b.strip():
        try:
            for item in json.loads(out_b):
                br_members[item.get("ifname")] = item.get("master")
        except Exception:
            pass

    for name in SWITCH_PORTS:
        if not Path(f"/sys/class/net/{name}").exists():
            continue
        oper = _read(f"/sys/class/net/{name}/operstate", "down")
        carrier = _read(f"/sys/class/net/{name}/carrier", "0") == "1"
        speed = _read(f"/sys/class/net/{name}/speed", "-1")
        duplex = _read(f"/sys/class/net/{name}/duplex", "unknown")
        flags = int(_read(f"/sys/class/net/{name}/flags", "0x0") or "0x0", 16)
        admin_up = bool(flags & 0x1)
        ports.append({
            "name": name,
            "role": "10G SFP+" if name == "sfp" else ("CPU Conduit" if name == "eth1" else ("2.5G WAN" if name == "wan" else "2.5G LAN")),
            "admin_up": admin_up,
            "operstate": oper,
            "carrier": carrier,
            "speed_mbps": int(speed) if speed.lstrip("-").isdigit() and int(speed) > 0 else 0,
            "duplex": duplex if carrier else "-",
            "mac": _read(f"/sys/class/net/{name}/address"),
            "mtu": int(_read(f"/sys/class/net/{name}/mtu", "1500") or 1500),
            "bridge": br_members.get(name, ""),
            "rx_bytes": int(_read(f"/sys/class/net/{name}/statistics/rx_bytes", "0") or 0),
            "tx_bytes": int(_read(f"/sys/class/net/{name}/statistics/tx_bytes", "0") or 0),
            "rx_errors": int(_read(f"/sys/class/net/{name}/statistics/rx_errors", "0") or 0),
            "tx_errors": int(_read(f"/sys/class/net/{name}/statistics/tx_errors", "0") or 0),
        })

    # VLANs
    vlans = []
    rc_v, out_v, _ = _run(["bridge", "-j", "vlan", "show"])
    if rc_v == 0 and out_v.strip():
        try:
            vlans = json.loads(out_v)
        except Exception:
            pass

    # FDB (MAC table)
    fdb = []
    rc_f, out_f, _ = _run(["bridge", "-j", "fdb", "show"])
    if rc_f == 0 and out_f.strip():
        try:
            raw = json.loads(out_f)
            for e in raw:
                if e.get("ifname") in SWITCH_PORTS and not e.get("mac", "").startswith(("33:33:", "01:00:5e:", "01:80:c2:")):
                    fdb.append({
                        "mac": e.get("mac"),
                        "ifname": e.get("ifname"),
                        "vlan": e.get("vlan", 1),
                        "state": e.get("state", "dynamic"),
                        "master": e.get("master", ""),
                    })
        except Exception:
            pass

    vlan_filtering = _read("/sys/class/net/br-lan/bridge/vlan_filtering", "0") == "1"
    return {
        "switch_chip": "Qualcomm QCA8386 (Native Linux DSA)",
        "vlan_filtering": vlan_filtering,
        "ports": ports,
        "vlans": vlans,
        "fdb": fdb[:128],
    }


def update_switch_config(data: dict) -> dict:
    errors = []
    action = data.get("action", "")

    if action == "port_state":
        port = data.get("port", "")
        if port not in DSA_USER_PORTS and port != "sfp":
            return {"ok": False, "error": "Protected or invalid port"}
        st = "up" if data.get("admin_up") else "down"
        rc, _, err = _run(["ip", "link", "set", port, st])
        if rc != 0:
            errors.append(err.strip())

    elif action == "port_speed":
        port = data.get("port", "")
        if port not in DSA_USER_PORTS:
            return {"ok": False, "error": "Speed control supported on QCA8386 2.5G ports"}
        mode = data.get("mode", "auto")
        if mode == "auto":
            rc, _, err = _run(["ethtool", "-s", port, "autoneg", "on"])
        elif mode in ("1000", "100", "10"):
            rc, _, err = _run(["ethtool", "-s", port, "autoneg", "off", "speed", mode, "duplex", "full"])
        elif mode == "2500":
            rc, _, err = _run(["ethtool", "-s", port, "autoneg", "on", "advertise", "0x800000000000"])
        else:
            return {"ok": False, "error": "Invalid speed mode"}
        if rc != 0:
            errors.append(err.strip())

    elif action == "port_bridge":
        port = data.get("port", "")
        in_bridge = bool(data.get("in_bridge"))
        if port not in DSA_USER_PORTS and port != "sfp":
            return {"ok": False, "error": "Invalid port"}
        if in_bridge:
            rc, _, err = _run(["ip", "link", "set", port, "master", "br-lan"])
        else:
            rc, _, err = _run(["ip", "link", "set", port, "nomaster"])
        if rc != 0:
            errors.append(err.strip())

    elif action == "vlan_filtering":
        val = "1" if data.get("enabled") else "0"
        rc, _, err = _run(["ip", "link", "set", "br-lan", "type", "bridge", "vlan_filtering", val])
        if rc != 0:
            errors.append(err.strip())

    elif action == "vlan_edit":
        op = "add" if data.get("op") == "add" else "del"
        port = data.get("port", "")
        vid = int(data.get("vid", 1))
        if port not in SWITCH_PORTS or vid < 1 or vid > 4094:
            return {"ok": False, "error": "Invalid port or VLAN ID"}
        cmd = ["bridge", "vlan", op, "dev", port, "vid", str(vid)]
        if op == "add":
            if data.get("pvid"):
                cmd.append("pvid")
            if data.get("untagged"):
                cmd.append("untagged")
        rc, _, err = _run(cmd)
        if rc != 0:
            errors.append(err.strip())

    return {"ok": len(errors) == 0, "errors": errors, "status": get_switch_status()}


# =============================================================================
# 6. NETWORK, DHCP & ROUTING CONTROL
# =============================================================================
def _get_iface_ip(name: str) -> list:
    rc, out, _ = _run(["ip", "-j", "addr", "show", "dev", name])
    ips = []
    if rc == 0 and out.strip():
        try:
            arr = json.loads(out)
            if arr:
                for ai in arr[0].get("addr_info", []):
                    ips.append(f"{ai.get('local')}/{ai.get('prefixlen')}")
        except Exception:
            pass
    return ips


def get_network_status() -> dict:
    # All interfaces
    rc, out, _ = _run(["ip", "-j", "addr", "show"])
    ifaces = []
    if rc == 0 and out.strip():
        try:
            for item in json.loads(out):
                name = item.get("ifname")
                if name in ("lo", "dummy0"):
                    continue
                ifaces.append({
                    "name": name,
                    "operstate": item.get("operstate", "UNKNOWN"),
                    "mac": item.get("address", ""),
                    "mtu": item.get("mtu", 1500),
                    "master": item.get("master", ""),
                    "addrs": [
                        {"family": a.get("family"), "local": a.get("local"), "prefixlen": a.get("prefixlen"), "scope": a.get("scope")}
                        for a in item.get("addr_info", [])
                    ],
                })
        except Exception:
            pass

    # Routes
    routes = []
    rc_r, out_r, _ = _run(["ip", "-j", "route", "show"])
    if rc_r == 0 and out_r.strip():
        try:
            routes = json.loads(out_r)
        except Exception:
            pass

    # ARP / Neighbors
    neighs = []
    rc_n, out_n, _ = _run(["ip", "-j", "neigh", "show"])
    if rc_n == 0 and out_n.strip():
        try:
            for n in json.loads(out_n):
                if n.get("state") and "FAILED" not in n.get("state"):
                    neighs.append({
                        "ip": n.get("dst", ""),
                        "dev": n.get("dev", ""),
                        "mac": n.get("lladdr", ""),
                        "state": ",".join(n.get("state", [])),
                    })
        except Exception:
            pass

    # Parse 22-br-lan.network (line-anchored regexes so EmitDNS=yes never matches DNS=!)
    lan_raw = _read("/etc/systemd/network/22-br-lan.network")
    lan_cfg = {"address": "192.168.26.1/24", "dhcp_server": True, "pool_offset": 100, "pool_size": 100, "dns": "223.5.5.5 1.1.1.1"}
    m = re.search(r"^Address=(\S+)", lan_raw, re.M)
    if m:
        lan_cfg["address"] = m.group(1)
    lan_cfg["dhcp_server"] = bool(re.search(r"^DHCPServer=yes\b", lan_raw, re.M))
    m = re.search(r"^PoolOffset=(\d+)", lan_raw, re.M)
    if m:
        lan_cfg["pool_offset"] = int(m.group(1))
    m = re.search(r"^PoolSize=(\d+)", lan_raw, re.M)
    if m:
        lan_cfg["pool_size"] = int(m.group(1))
    m = re.search(r"^DNS=(.+)$", lan_raw, re.M)
    if m:
        lan_cfg["dns"] = m.group(1).strip()

    # Parse 30-wan.network
    wan_raw = _read("/etc/systemd/network/30-wan.network")
    wan_cfg = {"mode": "dhcp", "address": "", "gateway": "", "dns": ""}
    if re.search(r"^Address=", wan_raw, re.M):
        wan_cfg["mode"] = "static"
        m = re.search(r"^Address=(\S+)", wan_raw, re.M)
        if m:
            wan_cfg["address"] = m.group(1)
        m = re.search(r"^Gateway=(\S+)", wan_raw, re.M)
        if m:
            wan_cfg["gateway"] = m.group(1)
        m = re.search(r"^DNS=(.+)$", wan_raw, re.M)
        if m:
            wan_cfg["dns"] = m.group(1).strip()

    return {
        "interfaces": ifaces,
        "routes": routes,
        "neighbors": neighs,
        "lan_config": lan_cfg,
        "wan_config": wan_cfg,
    }


def update_network_config(data: dict) -> dict:
    action = data.get("action", "")
    if action == "save_lan":
        addr = str(data.get("address", "192.168.26.1/24")).strip()
        if not SAFE_CIDR_RE.match(addr) or "/" not in addr:
            return {"ok": False, "error": "Invalid LAN CIDR"}
        dhcp = bool(data.get("dhcp_server", True))
        offset = max(2, min(250, int(data.get("pool_offset", 100))))
        size = max(1, min(250, int(data.get("pool_size", 100))))
        dns = str(data.get("dns", "223.5.5.5 1.1.1.1")).strip()
        content = (
            "[Match]\nName=br-lan\n\n[Network]\n"
            f"Address={addr}\n"
            f"DHCPServer={'yes' if dhcp else 'no'}\n"
            "ConfigureWithoutCarrier=yes\n\n"
            "[DHCPServer]\n"
            f"PoolOffset={offset}\n"
            f"PoolSize={size}\n"
            "EmitDNS=yes\n"
            f"DNS={dns}\n"
        )
        Path("/etc/systemd/network/22-br-lan.network").write_text(content, encoding="utf-8")
        _run(["networkctl", "reload"])
        _run(["networkctl", "reconfigure", "br-lan"])
        return {"ok": True, "new_ip": addr.split("/")[0]}

    if action == "save_wan":
        mode = data.get("mode", "dhcp")
        f = Path("/etc/systemd/network/30-wan.network")
        if mode == "dhcp":
            f.write_text(
                "[Match]\nName=wan\n\n[Network]\nDHCP=yes\nIPv6AcceptRA=yes\n\n[DHCPv4]\nRouteMetric=100\n",
                encoding="utf-8",
            )
        else:
            addr = str(data.get("address", "")).strip()
            gw = str(data.get("gateway", "")).strip()
            dns = str(data.get("dns", "")).strip()
            if not SAFE_CIDR_RE.match(addr) or "/" not in addr:
                return {"ok": False, "error": "Invalid WAN CIDR"}
            lines = ["[Match]", "Name=wan", "", "[Network]", f"Address={addr}"]
            if gw and SAFE_CIDR_RE.match(gw):
                lines.append(f"Gateway={gw}")
            if dns:
                lines.append(f"DNS={dns}")
            f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _run(["networkctl", "reload"])
        _run(["networkctl", "reconfigure", "wan"])
        return {"ok": True, "status": get_network_status()}

    if action == "route_add":
        dst = str(data.get("dst", "")).strip()
        gw = str(data.get("gateway", "")).strip()
        dev = str(data.get("dev", "")).strip()
        if not SAFE_CIDR_RE.match(dst):
            return {"ok": False, "error": "Invalid destination CIDR"}
        cmd = ["ip", "route", "replace", dst]
        if gw and SAFE_CIDR_RE.match(gw):
            cmd += ["via", gw]
        if dev and SAFE_NAME_RE.match(dev):
            cmd += ["dev", dev]
        rc, _, err = _run(cmd)
        return {"ok": rc == 0, "error": err.strip(), "status": get_network_status()}

    if action == "route_del":
        dst = str(data.get("dst", "")).strip()
        if not SAFE_CIDR_RE.match(dst):
            return {"ok": False, "error": "Invalid destination"}
        rc, _, err = _run(["ip", "route", "del", dst])
        return {"ok": rc == 0, "error": err.strip(), "status": get_network_status()}

    if action == "diag_ping":
        host = str(data.get("host", "223.5.5.5")).strip()
        iface = str(data.get("iface", "")).strip()
        if not SAFE_HOST_RE.match(host):
            return {"ok": False, "error": "Invalid host"}
        cmd = ["ping", "-c", "4", "-W", "2"]
        if iface and SAFE_NAME_RE.match(iface):
            cmd += ["-I", iface]
        cmd.append(host)
        rc, out, err = _run(cmd, timeout=12)
        return {"ok": rc == 0, "output": (out + err).strip()}

    if action == "reload":
        rc, out, err = _run(["networkctl", "reload"])
        return {"ok": rc == 0, "output": (out + err).strip(), "status": get_network_status()}

    return {"ok": False, "error": f"Unknown network action: {action}"}


# =============================================================================
# 7. FIREWALL, LISTENING PORTS & CONNTRACK
# =============================================================================
def get_firewall_and_ports() -> dict:
    cfg = load_firewall_config()
    # Listening ports via ss -tulnp
    ports = []
    rc, out, _ = _run(["ss", "-tulnpH"])
    if rc == 0:
        for line in out.splitlines():
            cols = line.split()
            if len(cols) >= 5:
                proc = cols[6] if len(cols) >= 7 else ""
                m_p = re.search(r'"([^"]+)",pid=(\d+)', proc)
                ports.append({
                    "proto": cols[0],
                    "state": cols[1],
                    "local": cols[4],
                    "peer": cols[5] if len(cols) > 5 else "",
                    "process": m_p.group(1) if m_p else proc,
                    "pid": int(m_p.group(2)) if m_p else 0,
                })

    return {
        "config": cfg,
        "ruleset": get_live_ruleset(),
        "listening_ports": ports,
    }


def get_conntrack_entries(limit: int = 150) -> dict:
    entries = []
    try:
        with open("/proc/net/nf_conntrack", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if len(entries) >= limit:
                    break
                parts = line.split()
                if len(parts) < 6:
                    continue
                kv = {}
                flags = []
                for tok in parts[4:]:
                    if "=" in tok:
                        k, v = tok.split("=", 1)
                        if k not in kv:
                            kv[k] = v
                    elif tok.startswith("[") and tok.endswith("]"):
                        flags.append(tok.strip("[]"))
                state = parts[5] if parts[2] == "tcp" and "=" not in parts[5] else ""
                entries.append({
                    "family": parts[0],
                    "proto": parts[2],
                    "timeout": int(parts[4]) if parts[4].isdigit() else 0,
                    "state": state,
                    "src": kv.get("src", ""),
                    "dst": kv.get("dst", ""),
                    "sport": kv.get("sport", ""),
                    "dport": kv.get("dport", ""),
                    "bytes": int(kv.get("bytes", "0") or 0),
                    "hw_offloaded": "HW_OFFLOAD" in flags,
                    "sw_offloaded": ("OFFLOAD" in flags and "HW_OFFLOAD" not in flags),
                    "offloaded": ("OFFLOAD" in flags or "HW_OFFLOAD" in flags),
                    "flags": flags,
                })
    except Exception:
        pass
    return {
        "count": int(_read("/proc/sys/net/netfilter/nf_conntrack_count", "0") or 0),
        "max": int(_read("/proc/sys/net/netfilter/nf_conntrack_max", "65536") or 65536),
        "entries": entries,
    }


def flush_conntrack() -> dict:
    rc, out, err = _run(["conntrack", "-F"])
    return {"ok": rc == 0, "output": (out + err).strip()}


# =============================================================================
# 8. SYSTEM INFO, U-BOOT ENV & LOGS
# =============================================================================
def get_system_info() -> dict:
    _, uname, _ = _run(["uname", "-a"])
    os_name = "Debian GNU/Linux 13 (trixie)"
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip('"')
    _, failed_out, _ = _run(["systemctl", "--failed", "--no-legend", "--no-pager"])
    failed_units = [l.strip() for l in failed_out.splitlines() if l.strip()]
    _, fw_env, _ = _run(["fw_printenv"])
    return {
        "hostname": _read("/etc/hostname", "er2-debian"),
        "model": _read("/proc/device-tree/model", "JDCloud ER2").rstrip("\x00"),
        "os": os_name,
        "kernel": uname.strip(),
        "failed_units": failed_units,
        "uboot_env": fw_env.strip(),
    }


def get_logs(source: str = "dmesg", lines: int = 120) -> str:
    lines = max(20, min(500, int(lines)))
    if source == "journal":
        _, out, err = _run(["journalctl", "-n", str(lines), "--no-pager"])
        return out or err
    if source == "webui":
        _, out, err = _run(["journalctl", "-u", "er2-webui", "-n", str(lines), "--no-pager"])
        return out or err
    _, out, err = _run(["dmesg", "-T"])
    arr = (out or err).splitlines()
    return "\n".join(arr[-lines:])
