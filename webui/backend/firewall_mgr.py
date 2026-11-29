"""Persistent nftables + Qualcomm PPE hardware flowtable manager for JDCloud ER2."""

import json
import os
import re
import subprocess
from pathlib import Path

CONFIG_DIR = Path("/etc/er2-webui")
FW_CONFIG_FILE = CONFIG_DIR / "firewall.json"
NFT_CONF_FILE = Path("/etc/nftables.conf")

DEFAULT_FIREWALL = {
    "nat_enabled": True,
    "wan_ifaces": ["wan", "sfp"],
    "lan_ifaces": ["br-lan"],
    "ppe_offload_mode": "hw",  # "hw" (Qualcomm PPE HW flow offload via QCA8386 802.1Q DSA) | "sw" | "off"
    "ppe_devices": ["sfp", "wan", "lan1", "lan2", "lan3"],
    "syn_flood_protect": True,
    "wan_allow_ping": True,
    "wan_allow_ssh": False,
    "wan_allow_webui": False,
    "mss_clamping": True,
    "port_forwards": [],
    "custom_rules": [],
}

SAFE_IFACE_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,20}$")
SAFE_PORT_RE = re.compile(r"^\d{1,5}(-\d{1,5})?$")
SAFE_IP_RE = re.compile(r"^[0-9a-fA-F:./]{3,45}$")


def _valid_iface(name: str) -> bool:
    return bool(name and SAFE_IFACE_RE.match(name))


def _valid_port(port) -> bool:
    s = str(port).strip()
    if not SAFE_PORT_RE.match(s):
        return False
    for p in s.split("-"):
        n = int(p)
        if n < 1 or n > 65535:
            return False
    return True


def _valid_ip(ip: str) -> bool:
    return bool(ip and SAFE_IP_RE.match(ip.strip()))


def load_firewall_config() -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not FW_CONFIG_FILE.exists():
        save_firewall_config(DEFAULT_FIREWALL, apply_now=False)
        return json.loads(json.dumps(DEFAULT_FIREWALL))
    try:
        data = json.loads(FW_CONFIG_FILE.read_text(encoding="utf-8"))
        merged = json.loads(json.dumps(DEFAULT_FIREWALL))
        merged.update(data)
        return merged
    except Exception:
        return json.loads(json.dumps(DEFAULT_FIREWALL))


def existing_netdevs() -> set:
    try:
        return set(os.listdir("/sys/class/net"))
    except Exception:
        return set()


def render_nftables(cfg: dict) -> str:
    devs = existing_netdevs()
    wan_ifaces = [i for i in cfg.get("wan_ifaces", ["wan", "sfp"]) if _valid_iface(i)]
    lan_ifaces = [i for i in cfg.get("lan_ifaces", ["br-lan"]) if _valid_iface(i)]
    ppe_mode = cfg.get("ppe_offload_mode", "hw")
    ppe_devs = [
        i for i in cfg.get("ppe_devices", ["sfp", "wan", "lan1", "lan2", "lan3"])
        if _valid_iface(i) and (not devs or i in devs)
    ]

    wan_set = "{ " + ", ".join(f'"{i}"' for i in wan_ifaces) + " }" if wan_ifaces else ""
    lan_set = "{ " + ", ".join(f'"{i}"' for i in lan_ifaces) + " }" if lan_ifaces else ""

    lines = [
        "#!/usr/sbin/nft -f",
        "# Managed by ER2 WebUI (/etc/er2-webui/firewall.json)",
        "flush ruleset",
        "",
        "table inet er2_fw {",
    ]

    if ppe_mode in ("hw", "sw") and ppe_devs:
        lines.append("    flowtable ft_ppe {")
        lines.append("        hook ingress priority filter")
        lines.append("        devices = { " + ", ".join(ppe_devs) + " }")
        if ppe_mode == "hw":
            lines.append("        flags offload")
        lines.append("    }")
        lines.append("")

    # Input chain
    lines += [
        "    chain input {",
        "        type filter hook input priority filter; policy drop;",
        "        iifname \"lo\" accept",
        "        ct state established,related accept",
        "        ct state invalid drop",
    ]
    if lan_set:
        lines.append(f"        iifname {lan_set} accept")
    if cfg.get("syn_flood_protect", True):
        lines.append("        tcp flags syn / fin,syn,rst,ack limit rate over 100/second burst 200 packets drop")
    if cfg.get("wan_allow_ping", True):
        lines.append("        ip protocol icmp icmp type echo-request limit rate 20/second accept")
        lines.append("        ip6 nexthdr ipv6-icmp accept")
    else:
        lines.append("        ip6 nexthdr ipv6-icmp icmpv6 type { nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit } accept")
    if wan_set:
        lines.append(f"        iifname {wan_set} udp dport 68 accept")
        lines.append(f"        iifname {wan_set} udp dport 546 accept")
        if cfg.get("wan_allow_ssh", False):
            lines.append(f"        iifname {wan_set} tcp dport 22 accept")
        if cfg.get("wan_allow_webui", False):
            lines.append(f"        iifname {wan_set} tcp dport {{ 80, 443 }} accept")

    # Custom input rules
    for r in cfg.get("custom_rules", []):
        if not r.get("enabled", True) or r.get("chain") != "input":
            continue
        rule_str = _build_custom_rule(r)
        if rule_str:
            lines.append(f"        {rule_str}")

    lines.append("    }")
    lines.append("")

    # Forward chain
    lines += [
        "    chain forward {",
        "        type filter hook forward priority filter; policy drop;",
    ]
    if cfg.get("mss_clamping", True):
        lines.append("        tcp flags syn tcp option maxseg size set rt mtu")
    if ppe_mode in ("hw", "sw") and ppe_devs:
        lines.append("        ip protocol { tcp, udp } flow add @ft_ppe")
        lines.append("        ip6 nexthdr { tcp, udp } flow add @ft_ppe")
    lines += [
        "        ct state established,related accept",
        "        ct state invalid drop",
    ]
    if lan_set:
        lines.append(f"        iifname {lan_set} accept")
    lines.append("        ct status dnat accept")

    for r in cfg.get("custom_rules", []):
        if not r.get("enabled", True) or r.get("chain") != "forward":
            continue
        rule_str = _build_custom_rule(r)
        if rule_str:
            lines.append(f"        {rule_str}")

    lines.append("    }")
    lines.append("")

    # Output chain
    lines += [
        "    chain output {",
        "        type filter hook output priority filter; policy accept;",
        "    }",
        "}",
        "",
        "table ip er2_nat {",
        "    chain prerouting {",
        "        type nat hook prerouting priority dstnat; policy accept;",
    ]

    # Port forwards (DNAT)
    for pf in cfg.get("port_forwards", []):
        if not pf.get("enabled", True):
            continue
        ext_port = str(pf.get("ext_port", "")).strip()
        dst_ip = str(pf.get("dest_ip", "")).strip()
        dst_port = str(pf.get("dest_port", ext_port)).strip()
        proto = pf.get("proto", "tcp").lower()
        iface = pf.get("in_iface", "any").strip()
        if not (_valid_port(ext_port) and _valid_ip(dst_ip) and _valid_port(dst_port)):
            continue
        if ":" in dst_ip:
            continue  # IPv4 DNAT table
        if_clause = ""
        if iface == "any" and wan_set:
            if_clause = f"iifname {wan_set} "
        elif iface != "any" and _valid_iface(iface):
            if_clause = f'iifname "{iface}" '
        protos = ["tcp", "udp"] if proto in ("both", "tcp+udp", "tcp/udp") else [proto]
        for pr in protos:
            if pr not in ("tcp", "udp"):
                continue
            target = f"{dst_ip}:{dst_port}" if "-" not in dst_port else dst_ip
            lines.append(f"        {if_clause}{pr} dport {ext_port} dnat to {target}")

    lines += [
        "    }",
        "",
        "    chain postrouting {",
        "        type nat hook postrouting priority srcnat; policy accept;",
    ]
    if cfg.get("nat_enabled", True) and wan_set:
        lines.append(f"        oifname {wan_set} masquerade")
    lines += [
        "    }",
        "}",
        "",
    ]
    return "\n".join(lines)


def _build_custom_rule(r: dict) -> str:
    action = r.get("action", "accept").lower()
    if action not in ("accept", "drop", "reject"):
        return ""
    parts = []
    iface = str(r.get("in_iface", "")).strip()
    if iface and iface != "any" and _valid_iface(iface):
        parts.append(f'iifname "{iface}"')
    src_ip = str(r.get("src_ip", "")).strip()
    if src_ip and _valid_ip(src_ip):
        fam = "ip6" if ":" in src_ip else "ip"
        parts.append(f"{fam} saddr {src_ip}")
    dst_ip = str(r.get("dst_ip", "")).strip()
    if dst_ip and _valid_ip(dst_ip):
        fam = "ip6" if ":" in dst_ip else "ip"
        parts.append(f"{fam} daddr {dst_ip}")
    proto = str(r.get("proto", "any")).lower().strip()
    dport = str(r.get("dst_port", "")).strip()
    if proto in ("tcp", "udp"):
        if dport and _valid_port(dport):
            parts.append(f"{proto} dport {dport}")
        else:
            parts.append(f"meta l4proto {proto}")
    elif proto in ("tcp+udp", "both") and dport and _valid_port(dport):
        parts.append(f"meta l4proto {{ tcp, udp }} th dport {dport}")
    elif proto == "icmp":
        parts.append("meta l4proto { icmp, ipv6-icmp }")
    parts.append(action)
    return " ".join(parts)


def apply_firewall(cfg: dict) -> dict:
    nft_text = render_nftables(cfg)
    tmp_path = Path("/tmp/er2-nftables-check.conf")
    tmp_path.write_text(nft_text, encoding="utf-8")

    # Validate syntax first
    chk = subprocess.run(["nft", "-c", "-f", str(tmp_path)], capture_output=True, text=True)
    if chk.returncode != 0:
        return {"ok": False, "error": chk.stderr.strip() or chk.stdout.strip(), "nft": nft_text}

    NFT_CONF_FILE.write_text(nft_text, encoding="utf-8")
    res = subprocess.run(["nft", "-f", str(NFT_CONF_FILE)], capture_output=True, text=True)
    if res.returncode != 0:
        return {"ok": False, "error": res.stderr.strip() or res.stdout.strip(), "nft": nft_text}

    subprocess.run(["systemctl", "enable", "nftables.service"], capture_output=True)
    return {"ok": True, "nft": nft_text}


def save_firewall_config(cfg: dict, apply_now: bool = True) -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    FW_CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    if apply_now:
        return apply_firewall(cfg)
    return {"ok": True}


def get_live_ruleset() -> str:
    res = subprocess.run(["nft", "list", "ruleset"], capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else res.stderr
