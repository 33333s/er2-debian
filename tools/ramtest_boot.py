#!/usr/bin/env python3
"""Stage a FIT image to unused eMMC scratch slot (sector 0x6ea0800) and RAM-boot via U-Boot."""
import argparse
import hashlib
import http.server
import os
import socketserver
import subprocess
import sys
import threading


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    repo_dir = os.path.dirname(script_dir)
    p = argparse.ArgumentParser()
    p.add_argument("fit_path", help="Path to local FIT .itb file")
    p.add_argument("--pc-ip", required=True, help="Host PC IP reachable from ER2")
    p.add_argument("--http-port", type=int, default=18088)
    p.add_argument("--port", default="COM3", help="Serial port (e.g. COM3 or /dev/ttyUSB0)")
    p.add_argument("--log", default=os.path.join(repo_dir, "ramtest.log"))
    p.add_argument("--watch", type=float, default=35.0)
    p.add_argument("--bootargs", default="console=ttyMSM0,115200n8 earlycon")
    args = p.parse_args()

    img_dir = os.path.dirname(os.path.abspath(args.fit_path))
    img_name = os.path.basename(args.fit_path)
    expected_size = os.path.getsize(args.fit_path)
    expected_sha = hashlib.sha256(open(args.fit_path, "rb").read()).hexdigest()
    print(f"[STAGE] {img_name}: {expected_size} bytes, sha256={expected_sha[:16]}...", flush=True)

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=img_dir, **kw)

        def log_message(self, fmt, *a):
            pass

    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer((args.pc_ip, args.http_port), QuietHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        cmd = f"""
curl -fsS http://{args.pc_ip}:{args.http_port}/{img_name} -o /tmp/ramtest.itb
sha256sum /tmp/ramtest.itb
dd if=/tmp/ramtest.itb of=/dev/mmcblk0 bs=1M seek=56641 conv=fsync 2>&1
rm -f /tmp/ramtest.itb
"""
        res = subprocess.run(
            [sys.executable, os.path.join(script_dir, "serial_exec.py"), "-p", args.port, "-t", "25", cmd],
            capture_output=True,
            text=True,
        )
        print(res.stdout, flush=True)
        if expected_sha not in res.stdout:
            raise RuntimeError("SHA256 mismatch during staging!")
        print("[STAGE] Verified OK!", flush=True)
    finally:
        httpd.shutdown()

    blocks_hex = hex(((expected_size + 511) // 512) + 64)
    print(f"[BOOT] Rebooting to U-Boot and reading {blocks_hex} sectors from 0x6ea0800...", flush=True)
    subprocess.run(
        [
            sys.executable,
            os.path.join(script_dir, "serial_console.py"),
            "-p",
            args.port,
            "--reboot-to-uboot",
            "--log",
            args.log,
            "--uboot-cmd",
            f"setenv bootargs {args.bootargs}",
            "--uboot-cmd",
            f"mmc read 0x44000000 0x6ea0800 {blocks_hex}",
            "--uboot-cmd",
            "bootm 0x44000000",
            "--watch",
            str(args.watch),
            "--stop-on",
            "DROPPING TO ROOT SHELL",
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
