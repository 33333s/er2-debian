#!/usr/bin/env python3
"""Minimal RFC 1350 + RFC 2348 (blksize/tsize) read-only TFTP server for U-Boot RAM boot testing."""
import argparse
import os
import socket
import struct
import threading


def serve_rrq(root_dir: str, client_addr, filename: str, blksize: int, send_oack: bool, want_tsize: bool):
    safe_name = os.path.basename(filename.lstrip("/"))
    full_path = os.path.join(root_dir, safe_name)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(3.0)
    try:
        if not os.path.isfile(full_path):
            err = struct.pack("!HH", 5, 1) + b"File not found\x00"
            sock.sendto(err, client_addr)
            print(f"[TFTP] 404 {safe_name} for {client_addr}", flush=True)
            return
        file_size = os.path.getsize(full_path)
        print(f"[TFTP] Serving {safe_name} ({file_size} bytes, blksize={blksize}) to {client_addr}", flush=True)

        if send_oack:
            opts = bytearray(struct.pack("!H", 6))
            opts.extend(b"blksize\x00" + str(blksize).encode() + b"\x00")
            if want_tsize:
                opts.extend(b"tsize\x00" + str(file_size).encode() + b"\x00")
            for _ in range(5):
                sock.sendto(opts, client_addr)
                try:
                    pkt, addr = sock.recvfrom(512)
                    if addr == client_addr and len(pkt) >= 4:
                        op, blk = struct.unpack("!HH", pkt[:4])
                        if op == 4 and blk == 0:
                            break
                except socket.timeout:
                    continue

        with open(full_path, "rb") as f:
            block = 1
            sent_bytes = 0
            while True:
                chunk = f.read(blksize)
                pkt = struct.pack("!HH", 3, block & 0xFFFF) + chunk
                acked = False
                for _ in range(8):
                    sock.sendto(pkt, client_addr)
                    try:
                        resp, addr = sock.recvfrom(512)
                        if addr == client_addr and len(resp) >= 4:
                            op, ack_blk = struct.unpack("!HH", resp[:4])
                            if op == 4 and ack_blk == (block & 0xFFFF):
                                acked = True
                                break
                            elif op == 5:
                                print(f"[TFTP] Client error: {resp[4:]}", flush=True)
                                return
                    except socket.timeout:
                        continue
                if not acked:
                    print(f"[TFTP] Timeout at block {block}", flush=True)
                    return
                sent_bytes += len(chunk)
                if block % 512 == 0 or len(chunk) < blksize:
                    pct = (sent_bytes * 100.0 / file_size) if file_size else 100.0
                    print(f"[TFTP] {safe_name}: {sent_bytes}/{file_size} ({pct:.1f}%)", flush=True)
                if len(chunk) < blksize:
                    break
                block += 1
        print(f"[TFTP] Done serving {safe_name}", flush=True)
    finally:
        sock.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root_dir", help="Directory containing files to serve")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=69)
    args = p.parse_args()

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((args.bind, args.port))
    print(f"[TFTP] Listening on {args.bind}:{args.port} serving {args.root_dir}", flush=True)
    while True:
        data, addr = s.recvfrom(1500)
        if len(data) < 4:
            continue
        opcode = struct.unpack("!H", data[:2])[0]
        if opcode != 1:
            continue
        parts = data[2:].split(b"\x00")
        filename = parts[0].decode("utf-8", errors="ignore")
        blksize = 512
        send_oack = False
        want_tsize = False
        i = 2
        while i + 1 < len(parts) and parts[i]:
            k = parts[i].decode("ascii", errors="ignore").lower()
            v = parts[i + 1].decode("ascii", errors="ignore")
            if k == "blksize":
                blksize = max(512, min(1468, int(v)))
                send_oack = True
            elif k == "tsize":
                want_tsize = True
                send_oack = True
            i += 2
        threading.Thread(
            target=serve_rrq,
            args=(args.root_dir, addr, filename, blksize, send_oack, want_tsize),
            daemon=True,
        ).start()


if __name__ == "__main__":
    main()
