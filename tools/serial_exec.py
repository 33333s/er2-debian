#!/usr/bin/env python3
"""Simple helper to execute shell commands on JDCloud ER2 via TTL serial port."""
import argparse
import sys
import time
import serial


def run_serial_cmd(port: str, baud: int, cmd: str, timeout: float = 5.0) -> str:
    marker = f"__END_{int(time.time() * 1000)}__"
    lines = [line for line in cmd.splitlines() if line.strip()]
    lines.append(f"echo {marker}")
    with serial.Serial(port, baud, timeout=0.2) as ser:
        ser.reset_input_buffer()
        ser.write(b"\r\n")
        time.sleep(0.15)
        ser.reset_input_buffer()
        out = bytearray()
        for line in lines:
            # Pace writes in small chunks to avoid overflowing UART RX FIFO
            data = (line + "\n").encode("utf-8")
            for i in range(0, len(data), 32):
                ser.write(data[i:i + 32])
                ser.flush()
                time.sleep(0.015)
            time.sleep(0.05)
            out.extend(ser.read(4096))
        deadline = time.time() + timeout
        while time.time() < deadline:
            if marker.encode("utf-8") in out:
                break
            chunk = ser.read(4096)
            if chunk:
                out.extend(chunk)
            else:
                time.sleep(0.03)
    text = out.decode("utf-8", errors="replace")
    idx = text.rfind(marker)
    if idx != -1:
        # Cut before the marker output line
        text = text[:idx]
    return text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd", help="Shell command to execute on target")
    parser.add_argument("-p", "--port", default="COM3")
    parser.add_argument("-b", "--baud", type=int, default=115200)
    parser.add_argument("-t", "--timeout", type=float, default=10.0)
    args = parser.parse_args()
    sys.stdout.write(run_serial_cmd(args.port, args.baud, args.cmd, args.timeout))


if __name__ == "__main__":
    main()
