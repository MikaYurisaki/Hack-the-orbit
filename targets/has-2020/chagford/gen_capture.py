#!/usr/bin/env python3
"""按 官方 generator 同一逻辑，为某队 SEED 生成 capture.pcap 附件。

官方流程：hash.txt=sha256(SEED)，起 challenge(low power) → autoClient 正常走完
唤醒/查询/休眠流程 → tcpdump 抓 lo:8008。这里不依赖 tcpdump/root：
用一个本地 TCP 代理把 autoClient 的每次 send 记下来，再按 pcap 格式写出
（Ethernet/IPv4/TCP/Raw，前 3 个包为握手 SYN/SYN-ACK/ACK，之后是真实报文）。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE / "bin"


def pick_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def csum16(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    s = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def eth_ip_tcp(src: str, dst: str, sport: int, dport: int, seq: int, ack: int,
               flags: int, payload: bytes) -> bytes:
    sip = socket.inet_aton(src)
    dip = socket.inet_aton(dst)
    tcp_hdr = struct.pack("!HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF,
                          5 << 4, flags, 0xFFFF, 0, 0)
    tcp_len = len(tcp_hdr) + len(payload)
    pseudo = sip + dip + struct.pack("!BBH", 0, 6, tcp_len)
    tcp_ck = csum16(pseudo + tcp_hdr + payload)
    tcp_hdr = struct.pack("!HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF,
                          5 << 4, flags, 0xFFFF, tcp_ck, 0)
    ip_hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + tcp_len, 0x1234, 0x4000, 64, 6, 0, sip, dip)
    ip_ck = csum16(ip_hdr)
    ip_hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + tcp_len, 0x1234, 0x4000, 64, 6, ip_ck, sip, dip)
    eth = b"\x02\x00\x00\x00\x00\x02" + b"\x02\x00\x00\x00\x00\x01" + b"\x08\x00"
    return eth + ip_hdr + tcp_hdr + payload


def write_pcap(path: Path, events: list[tuple[str, bytes]]) -> None:
    c_ip, c_port = "127.0.0.1", 41412
    s_ip, s_port = "127.0.0.1", 8008
    c_seq, s_seq = 1000, 2000
    pkts: list[tuple[int, bytes]] = []
    pkts.append((0x02, eth_ip_tcp(c_ip, s_ip, c_port, s_port, c_seq, 0, 0x02, b"")))
    c_seq += 1
    pkts.append((0x12, eth_ip_tcp(s_ip, c_ip, s_port, c_port, s_seq, c_seq, 0x12, b"")))
    s_seq += 1
    pkts.append((0x10, eth_ip_tcp(c_ip, s_ip, c_port, s_port, c_seq, s_seq, 0x10, b"")))
    for direction, payload in events:
        if not payload:
            continue
        if direction == "c2s":
            pkts.append((0x18, eth_ip_tcp(c_ip, s_ip, c_port, s_port, c_seq, s_seq, 0x18, payload)))
            c_seq += len(payload)
        else:
            pkts.append((0x18, eth_ip_tcp(s_ip, c_ip, s_port, c_port, s_seq, c_seq, 0x18, payload)))
            s_seq += len(payload)
    base_t = 1700000000
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for i, (_, raw) in enumerate(pkts):
            f.write(struct.pack("<IIII", base_t + i // 1000, (i % 1000) * 1000, len(raw), len(raw)))
            f.write(raw)


def main() -> int:
    seed = os.getenv("HAS_CHAGFORD_SEED", os.getenv("SEED", "0"))
    out = os.getenv("HAS_CHAGFORD_OUT", "")
    flag = os.getenv("FLAG", "SATCTF{chagford_capture_dummy}")
    if not out:
        print("HAS_CHAGFORD_OUT required", file=sys.stderr)
        return 2
    chal_bin, client_bin = BIN / "challenge", BIN / "autoClient"
    if not chal_bin.exists() or not client_bin.exists():
        print("chagford binaries missing (run build.sh)", file=sys.stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="chagford_gen_"))
    chal_running = False
    events: list[tuple[str, bytes]] = []
    lock = threading.Lock()
    proxy_sock = None
    chal = None
    try:
        (work / "hash.txt").write_bytes(hashlib.sha256(str(seed).encode()).digest())
        cport = pick_port()
        cenv = dict(os.environ, SEED=str(seed), FLAG=flag, LISTEN_PORT=str(cport),
                    SERVICE_HOST="127.0.0.1", SERVICE_PORT=str(cport))
        chal = subprocess.Popen([str(chal_bin)], cwd=str(work), env=cenv,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        time.sleep(0.15)

        proxy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        proxy_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        proxy_sock.bind(("127.0.0.1", 0))
        proxy_sock.listen(1)
        pport = proxy_sock.getsockname()[1]

        client_err = []

        def serve_proxy() -> None:
            try:
                conn, _ = proxy_sock.accept()
                srv = None
                for _ in range(50):
                    try:
                        srv = socket.create_connection(("127.0.0.1", cport), timeout=1)
                        break
                    except OSError:
                        time.sleep(0.05)
                if srv is None:
                    conn.close()
                    return

                def pump(a: socket.socket, b: socket.socket, direction: str) -> None:
                    try:
                        while True:
                            d = a.recv(4096)
                            if not d:
                                break
                            with lock:
                                events.append((direction, d))
                            b.sendall(d)
                    except OSError:
                        pass
                    finally:
                        try:
                            b.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        try:
                            a.close()
                        except OSError:
                            pass

                t = threading.Thread(target=pump, args=(srv, conn, "s2c"), daemon=True)
                t.start()
                pump(conn, srv, "c2s")
                t.join(timeout=3)
            except Exception as e:  # noqa: BLE001
                client_err.append(repr(e))

        pt = threading.Thread(target=serve_proxy, daemon=True)
        pt.start()

        cl = subprocess.Popen([str(client_bin), "127.0.0.1", str(pport)], cwd=str(work),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            cl.wait(timeout=60)
        except subprocess.TimeoutExpired:
            cl.kill()
            cl.wait()
        pt.join(timeout=5)
        if not events:
            print("chagford capture: no traffic captured %s" % client_err, file=sys.stderr)
            return 1
        outp = Path(out)
        outp.parent.mkdir(parents=True, exist_ok=True)
        tmp = outp.with_suffix(outp.suffix + ".tmp")
        write_pcap(tmp, events)
        tmp.replace(outp)
        print(f"capture {len(events)} chunks -> {outp} ({outp.stat().st_size} bytes)")
        return 0
    finally:
        for p in (chal,):
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()
        if proxy_sock is not None:
            try:
                proxy_sock.close()
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
