#!/usr/bin/env python3
"""Serial helper for U-Boot interruption and live boot log capture on JDCloud ER2."""
import argparse
import sys
import time
import serial


def main():
    p = argparse.ArgumentParser()
    p.add_argument("-p", "--port", default="COM3")
    p.add_argument("-b", "--baud", type=int, default=115200)
    p.add_argument("--log", help="Optional path to save captured serial output")
    p.add_argument("--reboot-to-uboot", action="store_true", help="Send reboot to Linux and catch U-Boot prompt")
    p.add_argument("--uboot-cmd", action="append", default=[], help="Command(s) to send after catching prompt")
    p.add_argument("--watch", type=float, default=30.0, help="Seconds to watch serial output after commands")
    p.add_argument("--stop-on", default="", help="Stop watching early when this substring appears")
    args = p.parse_args()

    logf = open(args.log, "wb") if args.log else None
    try:
        with serial.Serial(args.port, args.baud, timeout=0.05) as ser:
            ser.reset_input_buffer()
            if args.reboot_to_uboot:
                print("[SERIAL] Sending reboot to Linux...", flush=True)
                ser.write(b"\r\nreboot; sleep 1; reboot -f\r\n")
                ser.flush()
                buf = bytearray()
                deadline = time.time() + 30.0
                caught = False
                last_spam = 0.0
                while time.time() < deadline:
                    chunk = ser.read(4096)
                    if chunk:
                        buf.extend(chunk)
                        if logf:
                            logf.write(chunk)
                            logf.flush()
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()
                        tail = buf[-512:]
                        if b"Hit any key to stop autoboot" in tail or b"U-Boot 2016.01" in tail:
                            ser.write(b"\r\n\r\n")
                            ser.flush()
                        if b"(IPQ5332) #" in tail or b"IPQ5332#" in tail or b"=> " in tail:
                            caught = True
                            break
                    elif b"U-Boot" in buf[-1024:] and time.time() - last_spam > 0.15:
                        ser.write(b"\r")
                        ser.flush()
                        last_spam = time.time()
                if not caught:
                    print("\n[SERIAL] WARNING: Did not confirm U-Boot prompt within 30s", flush=True)

            for cmd in args.uboot_cmd:
                time.sleep(0.25)
                print(f"\n[SERIAL] >>> {cmd}", flush=True)
                for i in range(0, len(cmd), 24):
                    ser.write(cmd[i:i + 24].encode("utf-8"))
                    ser.flush()
                    time.sleep(0.02)
                ser.write(b"\r")
                ser.flush()
                # Wait briefly for command echo/output
                t0 = time.time()
                while time.time() - t0 < 1.5:
                    chunk = ser.read(4096)
                    if chunk:
                        if logf:
                            logf.write(chunk)
                            logf.flush()
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()

            end = time.time() + args.watch
            seen = bytearray()
            while time.time() < end:
                chunk = ser.read(4096)
                if chunk:
                    seen.extend(chunk)
                    if logf:
                        logf.write(chunk)
                        logf.flush()
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                    if args.stop_on and args.stop_on.encode("utf-8") in seen:
                        break
    finally:
        if logf:
            logf.close()


if __name__ == "__main__":
    main()
