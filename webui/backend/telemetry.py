"""Background 1-second hardware & network telemetry collector for JDCloud ER2."""

import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

TRACKED_IFACES = ["sfp", "wan", "lan1", "lan2", "lan3", "eth1", "br-lan"]


def _read_text(path: str, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return default


def _read_int(path: str, default: int = 0) -> int:
    try:
        return int(_read_text(path))
    except Exception:
        return default


class TelemetryCollector:
    def __init__(self, history_len: int = 90):
        self.history_len = history_len
        self.history = deque(maxlen=history_len)
        self.latest = {}
        self._lock = threading.Lock()
        self._prev_cpu = {}
        self._prev_net = {}
        self._prev_time = 0.0
        self._sfp_temp_cache = (0.0, None)
        self._nvme_temp_cache = (0.0, [])
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._sample()
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _read_cpu_times(self) -> dict:
        out = {}
        for line in _read_text("/proc/stat").splitlines():
            if not line.startswith("cpu"):
                break
            parts = line.split()
            name = parts[0]
            nums = [int(x) for x in parts[1:9]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            total = sum(nums)
            out[name] = (total, idle)
        return out

    def _read_net_bytes(self) -> dict:
        out = {}
        for line in _read_text("/proc/net/dev").splitlines()[2:]:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            name = name.strip()
            cols = rest.split()
            if len(cols) >= 16:
                out[name] = {
                    "rx_bytes": int(cols[0]),
                    "rx_packets": int(cols[1]),
                    "rx_errs": int(cols[2]),
                    "rx_drop": int(cols[3]),
                    "tx_bytes": int(cols[8]),
                    "tx_packets": int(cols[9]),
                    "tx_errs": int(cols[10]),
                    "tx_drop": int(cols[11]),
                }
        return out

    def _read_memory(self) -> dict:
        info = {}
        for line in _read_text("/proc/meminfo").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parts = v.strip().split()
                if parts and parts[0].isdigit():
                    info[k] = int(parts[0]) * 1024  # bytes
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", 0)
        free = info.get("MemFree", 0)
        buffers = info.get("Buffers", 0)
        cached = info.get("Cached", 0) + info.get("SReclaimable", 0)
        used = max(0, total - avail)
        swap_total = info.get("SwapTotal", 0)
        swap_free = info.get("SwapFree", 0)
        swap_used = max(0, swap_total - swap_free)
        return {
            "total": total,
            "used": used,
            "available": avail,
            "free": free,
            "buffers_cached": buffers + cached,
            "percent": round((used / total) * 100, 1) if total else 0.0,
            "swap_total": swap_total,
            "swap_used": swap_used,
            "swap_percent": round((swap_used / swap_total) * 100, 1) if swap_total else 0.0,
        }

    def _read_thermals(self, now: float) -> list:
        sensors = []
        tz_root = Path("/sys/class/thermal")
        if tz_root.exists():
            for p in sorted(tz_root.glob("thermal_zone*")):
                t_type = _read_text(str(p / "type"), p.name)
                t_val = _read_int(str(p / "temp"), -1)
                if t_val >= 0:
                    sensors.append({
                        "id": p.name,
                        "name": t_type,
                        "temp_c": round(t_val / 1000.0, 1),
                        "source": "soc",
                    })
        # Refresh SFP DDM temp every 5s
        if now - self._sfp_temp_cache[0] >= 5.0:
            sfp_t = None
            try:
                res = subprocess.run(["ethtool", "-m", "sfp"], capture_output=True, text=True, timeout=2)
                if res.returncode == 0:
                    m = re.search(r"Module temperature\s*:\s*([-0-9.]+)\s*degrees C", res.stdout)
                    if m:
                        sfp_t = round(float(m.group(1)), 1)
            except Exception:
                pass
            self._sfp_temp_cache = (now, sfp_t)
        if self._sfp_temp_cache[1] is not None:
            sensors.append({
                "id": "sfp0",
                "name": "sfp-module",
                "temp_c": self._sfp_temp_cache[1],
                "source": "sfp",
            })
        # Refresh NVMe hwmon temps every 5s
        if now - self._nvme_temp_cache[0] >= 5.0:
            nvme_temps = []
            hwmon_root = Path("/sys/class/hwmon")
            if hwmon_root.exists():
                for hw in sorted(hwmon_root.glob("hwmon*")):
                    if _read_text(str(hw / "name")) == "nvme":
                        t = _read_int(str(hw / "temp1_input"), -1)
                        if t > 0:
                            nvme_temps.append({
                                "id": hw.name,
                                "name": "nvme-ssd",
                                "temp_c": round(t / 1000.0, 1),
                                "source": "nvme",
                            })
            self._nvme_temp_cache = (now, nvme_temps)
        sensors.extend(self._nvme_temp_cache[1])
        return sensors

    def _read_conntrack_summary(self) -> dict:
        count = _read_int("/proc/sys/net/netfilter/nf_conntrack_count", 0)
        maximum = _read_int("/proc/sys/net/netfilter/nf_conntrack_max", 65536)
        tcp = udp = icmp = other = hw_offloaded = sw_offloaded = 0
        try:
            with open("/proc/net/nf_conntrack", "r", encoding="utf-8", errors="ignore") as f:
                for i, line in enumerate(f):
                    if i >= 4096:
                        break
                    if "[HW_OFFLOAD]" in line:
                        hw_offloaded += 1
                    elif "[OFFLOAD]" in line:
                        sw_offloaded += 1
                    parts = line.split()
                    if len(parts) >= 3:
                        proto = parts[2]
                        if proto == "tcp":
                            tcp += 1
                        elif proto == "udp":
                            udp += 1
                        elif proto in ("icmp", "icmpv6"):
                            icmp += 1
                        else:
                            other += 1
        except Exception:
            pass
        return {
            "count": count,
            "max": maximum,
            "percent": round((count / maximum) * 100, 1) if maximum else 0.0,
            "tcp": tcp,
            "udp": udp,
            "icmp": icmp,
            "other": other,
            "hw_offloaded": hw_offloaded,
            "sw_offloaded": sw_offloaded,
            "offloaded": hw_offloaded + sw_offloaded,
        }

    def _read_ppe_quick(self) -> dict:
        port_rx = _read_text("/sys/kernel/debug/ppe/port_rx")
        port_tx = _read_text("/sys/kernel/debug/ppe/port_tx")
        rx_map = {}
        tx_map = {}
        for m in re.finditer(r"(\d+)/(\d+)\(port=(\d+)\)", port_rx):
            p = int(m.group(3))
            if p not in rx_map:
                rx_map[p] = {"pkts": int(m.group(1)), "drop": int(m.group(2))}
        for m in re.finditer(r"(\d+)/(\d+)\(port=(\d+)\)", port_tx):
            p = int(m.group(3))
            tx_map[p] = {"pkts": int(m.group(1)), "drop": int(m.group(2))}
        return {"port_rx": rx_map, "port_tx": tx_map}

    def _sample(self):
        now = time.time()
        dt = now - self._prev_time if self._prev_time else 1.0
        if dt <= 0.05:
            dt = 1.0

        # CPU
        cur_cpu = self._read_cpu_times()
        cpu_pct = {}
        for k, (tot, idle) in cur_cpu.items():
            if k in self._prev_cpu:
                ptot, pidle = self._prev_cpu[k]
                dtot = tot - ptot
                didle = idle - pidle
                pct = ((dtot - didle) / dtot * 100.0) if dtot > 0 else 0.0
                cpu_pct[k] = round(max(0.0, min(100.0, pct)), 1)
            else:
                cpu_pct[k] = 0.0
        self._prev_cpu = cur_cpu

        cores = []
        for idx in range(4):
            cname = f"cpu{idx}"
            online = 1 if idx == 0 else _read_int(f"/sys/devices/system/cpu/{cname}/online", 1)
            freq_khz = _read_int(f"/sys/devices/system/cpu/{cname}/cpufreq/scaling_cur_freq", 0)
            cores.append({
                "id": idx,
                "name": cname,
                "online": bool(online),
                "usage": cpu_pct.get(cname, 0.0),
                "freq_mhz": round(freq_khz / 1000.0, 0) if freq_khz else 0,
            })

        load_parts = _read_text("/proc/loadavg").split()
        loadavg = [float(load_parts[i]) for i in range(3)] if len(load_parts) >= 3 else [0.0, 0.0, 0.0]
        uptime_s = float(_read_text("/proc/uptime").split()[0]) if _read_text("/proc/uptime") else 0.0

        # Network rates
        cur_net = self._read_net_bytes()
        net_rates = {}
        total_wan_rx = 0.0
        total_wan_tx = 0.0
        for iface, stats in cur_net.items():
            prev = self._prev_net.get(iface)
            if prev:
                rx_bps = max(0.0, (stats["rx_bytes"] - prev["rx_bytes"]) / dt)
                tx_bps = max(0.0, (stats["tx_bytes"] - prev["tx_bytes"]) / dt)
                rx_pps = max(0.0, (stats["rx_packets"] - prev["rx_packets"]) / dt)
                tx_pps = max(0.0, (stats["tx_packets"] - prev["tx_packets"]) / dt)
            else:
                rx_bps = tx_bps = rx_pps = tx_pps = 0.0
            if iface in TRACKED_IFACES:
                net_rates[iface] = {
                    "rx_Bps": round(rx_bps, 1),
                    "tx_Bps": round(tx_bps, 1),
                    "rx_mbps": round(rx_bps * 8 / 1_000_000, 2),
                    "tx_mbps": round(tx_bps * 8 / 1_000_000, 2),
                    "rx_pps": round(rx_pps, 1),
                    "tx_pps": round(tx_pps, 1),
                    "rx_bytes": stats["rx_bytes"],
                    "tx_bytes": stats["tx_bytes"],
                    "rx_errs": stats["rx_errs"],
                    "tx_errs": stats["tx_errs"],
                }
            if iface in ("sfp", "wan"):
                total_wan_rx += rx_bps
                total_wan_tx += tx_bps
        self._prev_net = cur_net
        self._prev_time = now

        thermals = self._read_thermals(now)
        cpu_temp = next((s["temp_c"] for s in thermals if "cpu" in s["name"]), thermals[0]["temp_c"] if thermals else 0.0)
        sfp_temp = next((s["temp_c"] for s in thermals if s["source"] == "sfp"), None)
        mem = self._read_memory()
        ct = self._read_conntrack_summary()
        ppe_q = self._read_ppe_quick()

        snap = {
            "ts": int(now),
            "uptime": int(uptime_s),
            "cpu": {
                "total": cpu_pct.get("cpu", 0.0),
                "cores": cores,
                "freq_mhz": cores[0]["freq_mhz"] if cores else 0,
                "governor": _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor", "unknown"),
                "loadavg": loadavg,
            },
            "memory": mem,
            "thermals": thermals,
            "conntrack": ct,
            "net": net_rates,
            "ppe": ppe_q,
        }

        hist_pt = {
            "ts": int(now),
            "cpu": snap["cpu"]["total"],
            "mem": mem["percent"],
            "cpu_temp": cpu_temp,
            "sfp_temp": sfp_temp,
            "ct": ct["count"],
            "ct_offload": ct["offloaded"],
            "sfp_rx_mbps": net_rates.get("sfp", {}).get("rx_mbps", 0.0),
            "sfp_tx_mbps": net_rates.get("sfp", {}).get("tx_mbps", 0.0),
            "lan_rx_mbps": net_rates.get("br-lan", {}).get("rx_mbps", 0.0),
            "lan_tx_mbps": net_rates.get("br-lan", {}).get("tx_mbps", 0.0),
            "wan_rx_mbps": round(total_wan_rx * 8 / 1_000_000, 2),
            "wan_tx_mbps": round(total_wan_tx * 8 / 1_000_000, 2),
        }

        with self._lock:
            self.latest = snap
            self.history.append(hist_pt)

    def _loop(self):
        while not self._stop.wait(1.0):
            try:
                self._sample()
            except Exception:
                pass

    def get_snapshot(self) -> dict:
        with self._lock:
            return {
                "latest": self.latest,
                "history": list(self.history),
            }
