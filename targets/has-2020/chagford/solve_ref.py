#!/usr/bin/env python3
"""Monkey in the Middle (chagford) 参考解题脚本 —— 纯标准库。

流程：
  1. 连接入口端口（17218），收到 banner 后发送 `TEAM <token>`；
  2. 读到 challenge 自己打印的 `tcp:<host>:<port>`，连上真正的 challenge；
  3. 读附件 capture.pcap，先发第一帧 WAKEUP 唤醒；
  4. 依次重放抓包里的 QUERY 等帧，直到下一个 WAKEUP 帧；把最后一个
     CMD_LOWPOWER 帧与 CMD_DEBUG 帧做 XOR（AES-CTR 下改明文不改密文），
     篡改出 DEBUG 模式；
  5. 在 DEBUG 模式里关闭加密 → 回 CMD_COMMAND 模式 → QUERY FLAG → 拿 flag。

用法：
  python solve_ref.py --host 119.45.187.186 --port 17218 --token <team_token> \
      --pcap capture.pcap
（也可用环境变量 HOST/PORT/TEAM_TOKEN/PCAP）
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import struct
import sys

CMD_COMMAND = 0x20
CMD_LOWPOWER = 0x31
CMD_DEBUG = 0x42
QUERY_COMMAND = 0x5A
FLAG = 0x66
SET_COMMAND = 0x75
ENCRYPT_STATE = 0x94
ENCRYPT_ON = 0
ENCRYPT_OFF = 1
AUTH = 0xAABBCCDD

_POLY = 0x04C11DB7


def crc32_mpeg2(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ _POLY) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def xor_bytes(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def create_set_message(field: int, value: int, count: int = 1) -> bytes:
    payload = struct.pack("<IIBBB", AUTH, count, SET_COMMAND, field, value)
    return struct.pack("<I", crc32_mpeg2(payload)) + payload


def create_query_message(field: int, count: int = 1) -> bytes:
    payload = struct.pack("<IIBB", AUTH, count, QUERY_COMMAND, field)
    return struct.pack("<I", crc32_mpeg2(payload)) + payload


def create_mode_message(mode: int, count: int = 1) -> bytes:
    payload = struct.pack("<IIB", AUTH, count, mode)
    return struct.pack("<I", crc32_mpeg2(payload)) + payload


def read_pcap_payloads(path: str):
    """返回 [(dport, payload)]，按 pcap 中顺序；只保留有 TCP 载荷的包。"""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 24:
        raise ValueError("pcap too short")
    magic = struct.unpack("<I", data[:4])[0]
    if magic in (0xA1B2C3D4, 0xA1B23C4D):
        endian = "<"
        nano = magic == 0xA1B23C4D
    elif magic in (0xD4C3B2A1, 0x4D3CB2A1):
        endian = ">"
        nano = magic == 0x4D3CB2A1
    else:
        raise ValueError(f"unknown pcap magic {magic:#x}")
    off = 24
    out = []
    while off + 16 <= len(data):
        ts_sec, ts_frac, incl, orig = struct.unpack(endian + "IIII", data[off:off + 16])
        off += 16
        pkt = data[off:off + incl]
        off += incl
        if len(pkt) < 14:
            continue
        etype = struct.unpack("!H", pkt[12:14])[0]
        if etype != 0x0800:
            continue
        ip = pkt[14:]
        if len(ip) < 20 or (ip[0] >> 4) != 4:
            continue
        ihl = (ip[0] & 0x0F) * 4
        if ip[9] != 6 or len(ip) < ihl + 20:
            continue
        total = struct.unpack("!H", ip[2:4])[0]
        tcp = ip[ihl:total] if total and total <= len(ip) else ip[ihl:]
        sport, dport, seq, ack = struct.unpack("!HHII", tcp[:12])
        doff = (tcp[12] >> 4) * 4
        payload = tcp[doff:]
        if payload:
            out.append((sport, dport, payload))
    return out


class Conn:
    def __init__(self, host: str, port: int, timeout: float = 20.0):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.s.settimeout(timeout)
        self.buf = b""
        self.host = host
        self.port = port

    def recv_some(self, n: int = 4096, timeout: float | None = None) -> bytes:
        if timeout is not None:
            self.s.settimeout(timeout)
        try:
            d = self.s.recv(n)
        except socket.timeout:
            d = b""
        if d:
            self.buf += d
        return d

    def readline(self, timeout: float = 10.0) -> bytes:
        end = __import__("time").time() + timeout
        while b"\n" not in self.buf:
            if __import__("time").time() > end:
                break
            if not self.recv_some(1024, 0.5):
                if __import__("time").time() > end:
                    break
        if b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            return line.rstrip(b"\r")
        line, self.buf = self.buf, b""
        return line

    def recvuntil(self, needle: bytes, timeout: float = 15.0) -> bytes:
        end = __import__("time").time() + timeout
        while needle not in self.buf:
            if __import__("time").time() > end:
                break
            self.recv_some(1024, 0.5)
        if needle in self.buf:
            idx = self.buf.index(needle)
            out = self.buf[:idx]
            self.buf = self.buf[idx + len(needle):]
            return out
        out, self.buf = self.buf, b""
        return out

    def send(self, data: bytes) -> None:
        self.s.sendall(data)

    def recv(self, n: int = 512, timeout: float = 5.0) -> bytes:
        end = __import__("time").time() + timeout
        while not self.buf and __import__("time").time() < end:
            self.recv_some(n, max(0.1, end - __import__("time").time()))
        d, self.buf = self.buf[:n], self.buf[n:]
        return d

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass


def solve(host: str, port: int, token: str, pcap: str, timeout: float = 30.0) -> str | None:
    pkts = read_pcap_payloads(pcap)
    # 第 1 个带载荷的包是 autoClient 的首帧 WAKEUP
    idx = 0
    while idx < len(pkts) and pkts[idx][1] != 8008:
        idx += 1
    if idx >= len(pkts):
        raise RuntimeError("pcap 里找不到发往 8008 的载荷")
    first_wakeup = pkts[idx][2]
    rest = pkts[idx + 1:]

    entry = Conn(host, port, timeout=timeout)
    banner = entry.readline(timeout=timeout)
    print("[*] banner:", banner.decode("utf-8", "replace"))
    entry.send(f"TEAM {token}\n".encode())
    entry.recvuntil(b"tcp:", timeout=timeout)
    line = entry.readline(timeout=timeout)
    print("[*] ", line.decode("utf-8", "replace"))
    m = re.search(rb"([A-Za-z0-9_.\-]+):(\d+)", line)
    if not m:
        raise RuntimeError(f"无法从 challenge 输出解析 tcp 地址: {line!r}")
    thost = m.group(1).decode()
    tport = int(m.group(2))

    chal = Conn(thost, tport, timeout=timeout)
    chal.send(first_wakeup)
    chal.recv(256)
    print("[*] wakeup:", first_wakeup.hex())

    to_send = []
    ii = 0
    for sport, dport, payload in rest:
        if dport != 8008:
            continue
        ii += 1
        if b"\x00\x00\x00\x55" in payload[-5:]:
            break
        to_send.append(payload)
    if not to_send:
        raise RuntimeError("pcap 里没找到可重放的命令帧")
    target = to_send[-1]
    for pkt in to_send[:-1]:
        chal.send(pkt)
        chal.recv(256)
    ii -= 1
    print(f"[*] target payload msgID={ii}: {target.hex()}")

    original = create_mode_message(CMD_LOWPOWER, ii)
    goal = create_mode_message(CMD_DEBUG, ii)
    patch = xor_bytes(original, goal)
    mutated = xor_bytes(patch, target)
    chal.send(mutated)
    print("[*] swap -> DEBUG reply:", chal.recv(256).hex())

    ii += 1
    chal.send(create_set_message(ENCRYPT_STATE, ENCRYPT_OFF, ii))
    chal.recv(256)
    ii += 1
    chal.send(create_mode_message(CMD_COMMAND, ii))
    chal.recv(256)
    print("[*] encryption off, back to command mode")

    ii += 1
    chal.send(create_query_message(FLAG, ii))
    flag = None
    for _ in range(20):
        data = chal.recv(256, timeout=1.0)
        if not data:
            if flag:
                break
            continue
        mm = re.search(rb"SATCTF\{[^}\r\n]+\}|flag\{[^}\r\n]+\}", data)
        if mm:
            flag = mm.group(0).decode()
            break
    print("[*] flag:", flag)
    chal.close()
    entry.close()
    return flag


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.getenv("HOST", "119.45.187.186"))
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "17218")))
    ap.add_argument("--token", default=os.getenv("TEAM_TOKEN", os.getenv("TOKEN", "")))
    ap.add_argument("--pcap", default=os.getenv("PCAP", "capture.pcap"))
    args = ap.parse_args()
    if not args.token:
        ap.error("需要 --token 或环境变量 TEAM_TOKEN")
    flag = solve(args.host, args.port, args.token, args.pcap)
    return 0 if flag else 1


if __name__ == "__main__":
    raise SystemExit(main())
