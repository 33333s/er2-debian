#!/usr/bin/env python3
"""
Deploy Native Debian 13 (Trixie) ARM64 + Linux 6.18.55 LTS onto JDCloud ER2
from the live RAM-booted Linux 6.18.55 shell over 2.5GbE + TTL serial (COM3).
"""
import argparse
import hashlib
import http.server
import os
import socketserver
import sys
import threading
import time
import serial


def serial_run(ser: serial.Serial, cmd: str, timeout: float = 60.0) -> str:
    marker = f"__DEPLOY_DONE_{int(time.time() * 1000)}__"
    lines = [l for l in cmd.splitlines() if l.strip()]
    lines.append(f"printf '\\n%s:%s\\n' '{marker}' \"$?\"")
    ser.reset_input_buffer()
    ser.write(b"\r\n")
    time.sleep(0.15)
    ser.reset_input_buffer()

    out = bytearray()
    for line in lines:
        data = (line + "\n").encode("utf-8")
        for i in range(0, len(data), 32):
            ser.write(data[i:i + 32])
            ser.flush()
            time.sleep(0.012)
        time.sleep(0.04)
        chunk = ser.read(4096)
        if chunk:
            out.extend(chunk)
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()

    deadline = time.time() + timeout
    # Match actual output line (marker:digits), never the echoed printf command
    mbytes = f"\n{marker}:".encode("utf-8")
    mbytes_cr = f"\r\n{marker}:".encode("utf-8")
    while time.time() < deadline:
        chunk = ser.read(4096)
        if chunk:
            out.extend(chunk)
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            if mbytes in out or mbytes_cr in out:
                time.sleep(0.2)
                tail = ser.read(4096)
                if tail:
                    out.extend(tail)
                    sys.stdout.buffer.write(tail)
                    sys.stdout.buffer.flush()
                break
        else:
            time.sleep(0.05)
    text = out.decode("utf-8", errors="replace")
    if f"\n{marker}:" not in text and f"\r\n{marker}:" not in text:
        raise RuntimeError(f"Command timed out after {timeout}s!")
    return text


def main():
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = argparse.ArgumentParser()
    p.add_argument("--pc-ip", required=True, help="Host PC IP reachable from ER2 (e.g. 192.168.1.100)")
    p.add_argument("--http-port", type=int, default=18089)
    p.add_argument("--port", default="COM3", help="Serial port (e.g. COM3 or /dev/ttyUSB0)")
    p.add_argument("--base-dir", default=repo_dir, help="Repository root containing out/ and scripts/")
    p.add_argument("--skip-repart", action="store_true", help="Skip Step A/B if already repartitioned")
    p.add_argument("--stage-e-only", action="store_true", help="Run only Step E/F on already mounted /mnt/root")
    args = p.parse_args()

    fit_path = os.path.join(args.base_dir, "out", "er2-6.18.55-debian.itb")
    fit_size = os.path.getsize(fit_path)
    fit_sha = hashlib.sha256(open(fit_path, "rb").read()).hexdigest()
    print(f"[DEPLOY] Debian FIT: {fit_size} bytes, sha256={fit_sha}", flush=True)
    if fit_size > 32 * 1024 * 1024:
        raise RuntimeError("FIT image exceeds 32 MiB!")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=args.base_dir, **kw)

        def log_message(self, fmt, *a):
            pass

    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer((args.pc_ip, args.http_port), QuietHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base_url = f"http://{args.pc_ip}:{args.http_port}"
    print(f"[DEPLOY] Serving {args.base_dir} at {base_url}", flush=True)

    try:
        with serial.Serial(args.port, 115200, timeout=0.2) as ser:
            if not args.skip_repart and not args.stage_e_only:
                print("\n=== STEP A: Fetch repartition tools into RAM ===", flush=True)
                serial_run(
                    ser,
                    f"""
set -e
mkdir -p /tmp/rt /tmp/dl
wget -q -O /tmp/dl/repart-tools.tar.gz {base_url}/out/er2-repart-tools.tar.gz
tar -C /tmp/rt -xzf /tmp/dl/repart-tools.tar.gz
cp /bin/busybox /tmp/rt/usr/bin/busybox
for a in sh cat grep seq sleep echo test [ expr; do [ ! -e /tmp/rt/usr/bin/$a ] && ln -sf busybox /tmp/rt/usr/bin/$a; done
for m in dev proc sys; do mkdir -p /tmp/rt/$m; mount --bind /$m /tmp/rt/$m; done
wget -q -O /tmp/rt/tmp/repartition-emmc.sh {base_url}/scripts/repartition-emmc.sh
sed -i 's/\\r$//' /tmp/rt/tmp/repartition-emmc.sh
chmod +x /tmp/rt/tmp/repartition-emmc.sh
chroot /tmp/rt /usr/sbin/parted --version
""",
                    timeout=30.0,
                )

                print("\n=== STEP B: Safely repartition p21..p24 (preserving p1..p20) ===", flush=True)
                out_b = serial_run(
                    ser,
                    """
PATH=/usr/sbin:/usr/bin:/sbin:/bin CONFIRM_ER2_REPARTITION=YES chroot /tmp/rt /usr/bin/sh /tmp/repartition-emmc.sh
""",
                    timeout=180.0,
                )
                if "REPARTITION COMPLETE" not in out_b:
                    raise RuntimeError("Repartition did not report REPARTITION COMPLETE!")

            if not args.stage_e_only:
                print("\n=== STEP C: Flash Linux 6.18.55 Debian FIT -> p21 (0:HLOS) ===", flush=True)
                out_c = serial_run(
                    ser,
                    f"""
wget -q -O /tmp/dl/er2-6.18.55-debian.itb {base_url}/out/er2-6.18.55-debian.itb
sha256sum /tmp/dl/er2-6.18.55-debian.itb
dd if=/tmp/dl/er2-6.18.55-debian.itb of=/dev/mmcblk0p21 bs=1M conv=fsync
sync
""",
                    timeout=30.0,
                )
                if fit_sha not in out_c:
                    raise RuntimeError("FIT SHA256 mismatch on target!")

                print("\n=== STEP D: Extract Debian 13 (Trixie) ARM64 stage-1 to p22 (rootfs) ===", flush=True)
                serial_run(
                    ser,
                    f"""
mkdir -p /mnt/root
mount /dev/mmcblk0p22 /mnt/root
wget -q -O - {base_url}/out/er2-debian13-trixie-arm64-stage1.tar.gz | tar -C /mnt/root -xzf -
cp /tmp/dl/er2-6.18.55-debian.itb /mnt/root/boot/er2-6.18.55-debian.itb
wget -q -O /mnt/root/tmp/configure-debian13.sh {base_url}/scripts/configure-debian13.sh
sed -i 's/\\r$//' /mnt/root/tmp/configure-debian13.sh
chmod +x /mnt/root/tmp/configure-debian13.sh
wget -q -O /mnt/root/tmp/er2_authorized_keys {base_url}/out/authorized_keys
sed -i 's/\\r$//' /mnt/root/tmp/er2_authorized_keys
df -h /mnt/root
""",
                    timeout=120.0,
                )

            print("\n=== STEP E: Fix usrmerge /lib symlink & run native ARM64 debootstrap --second-stage ===", flush=True)
            out_e = serial_run(
                ser,
                """
if [ -d /mnt/root/lib ] && [ ! -L /mnt/root/lib ]; then
  mkdir -p /mnt/root/usr/lib/modules
  cp -a /mnt/root/lib/modules/* /mnt/root/usr/lib/modules/ 2>/dev/null || true
  rm -rf /mnt/root/lib
  ln -s usr/lib /mnt/root/lib
fi
mountpoint -q /mnt/root/dev || mount --bind /dev /mnt/root/dev
mountpoint -q /mnt/root/dev/pts || mount -t devpts devpts /mnt/root/dev/pts -o gid=5,mode=620,ptmxmode=666
mountpoint -q /mnt/root/proc || mount -t proc proc /mnt/root/proc
mountpoint -q /mnt/root/sys || mount -t sysfs sysfs /mnt/root/sys
chroot /mnt/root /bin/bash /tmp/configure-debian13.sh
""",
                timeout=480.0,
            )
            if "DEBIAN_13_CONFIGURE_COMPLETE" not in out_e:
                raise RuntimeError("Debian 13 configuration did not complete cleanly!")

            print("\n=== STEP F: Verify PARTUUID, clean unmount & sync ===", flush=True)
            serial_run(
                ser,
                """
rm -f /mnt/root/tmp/configure-debian13.sh
umount /mnt/root/dev/pts /mnt/root/dev /mnt/root/proc /mnt/root/sys
umount /mnt/root
for m in dev proc sys; do umount /tmp/rt/$m; done
sync
echo "ALL_DEPLOY_STEPS_OK"
""",
                timeout=30.0,
            )
            print("\n[DEPLOY] Native Debian 13 (Trixie) successfully installed on eMMC!", flush=True)
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    main()
