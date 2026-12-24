#!/usr/bin/env python3
"""apollo_gcm（1201 Alarm）参考解题脚本 —— 移植官方 solver 的 DSKY 读取流程。

端口 17234：连接后首行发送 `TEAM <token>`，收到题面提示后在同一连接上：
  1. 发 4 字节 DSKY FormIoPacket（channel 015 按键码）执行 V27 N02 并逐地址读内存：
     V21 N02 E | 地址（八进制 573xx）E → 读 R1 得到该地址内容；
  2. 在 57345(八进制) 起 20 个地址中找到 RTMUM 填充区后面的两字 PI/16 浮点值
     （遇到 077777 哨兵终止），按 AGC 1's-complement 小数格式拼成双字 28 位小数，
     乘以 16 得到十进制浮点近似；
  3. 把该十进制数作为文本行发送，题面以 math.isclose(..., rel_tol=1e-6) 判定，
     正确返回 `You Got it!` 与 flag。

用法：
  python solve_ref.py --host 119.45.187.186 --port 17234 --token <team_token>
（也可用环境变量 HOST / PORT / TEAM_TOKEN）
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import struct
import sys
import threading
import time

numLookup = {
    0: " ", 3: "1", 15: "4", 19: "7", 21: "0", 25: "2", 27: "3",
    28: "6", 29: "8", 30: "5", 31: "9",
}
keys = {
    "0": 16, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
    "8": 8, "9": 9, "e": 28, "v": 17, "n": 31, "c": 30,
}

R1 = [0] * 5
R3 = [0] * 5
lock = threading.Lock()


def form_io_packet(chan: int, val: int) -> bytes:
    return struct.pack("BBBB",
                       0xFF & (chan >> 3),
                       0xFF & (0x40 | ((chan << 3) & 0x38) | ((val >> 12) & 0x7)),
                       0xFF & (0x80 | ((val >> 6) & 0x3F)),
                       0xFF & (0xC0 | (val & 0x3F)))


def send_key(key_code: int) -> bytes:
    return form_io_packet(0o15, key_code & 0o37)


def format_nums(nums) -> str:
    return "".join(numLookup.get(n, "?") for n in nums)


def handle_packet(bs: bytes) -> bytes:
    while len(bs) >= 4:
        b0, b1, b2, b3 = bs[:4]
        bs = bs[4:]
        chan = ((b0 & 0x1F) << 3) | ((b1 >> 3) & 7)
        val = ((b1 << 12) & 0x7000) | ((b2 << 6) & 0xFC0) | (b3 & 0x3F)
        if chan != 0o10:
            continue
        digit = 0x7800 & val
        vL = (val >> 5) & 0x1F
        vR = val & 0x1F
        with lock:
            if digit == 0x3800:
                R1[1] = vL; R3[1] = vL
            elif digit == 0x3000:
                R1[3] = vL; R3[3] = vL
            elif digit == 0x1000:
                R3[1] = vL
            elif digit == 0x800:
                R3[3] = vL
            if digit == 0x4000:
                R1[0] = vR
            elif digit == 0x3800:
                R1[2] = vR
            elif digit == 0x3000:
                R1[4] = vR
            elif digit == 0x1800:
                R3[0] = vR
            elif digit == 0x1000:
                R3[2] = vR
            elif digit == 0x800:
                R3[4] = vR
    return bs


class Reader(threading.Thread):
    def __init__(self, sock: socket.socket):
        super().__init__(daemon=True)
        self.sock = sock
        self.running = True

    def run(self):
        buf = b""
        self.sock.settimeout(0.1)
        while self.running:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            buf = handle_packet(buf)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.getenv("HOST", "119.45.187.186"))
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "17234")))
    ap.add_argument("--token", default=os.getenv("TEAM_TOKEN", ""))
    ap.add_argument("--timeout", type=float, default=280.0)
    args = ap.parse_args()
    if not args.token:
        print("需要 --token 或环境变量 TEAM_TOKEN", file=sys.stderr)
        return 2

    sock = socket.create_connection((args.host, args.port), timeout=20)
    sock.sendall(f"TEAM {args.token}\n".encode())

    buf = b""
    while b"floating point value of PI?:" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            print("连接在题面输出前关闭", file=sys.stderr)
            return 1
        buf += chunk
    print(buf.decode("utf-8", "replace")[-350:], file=sys.stderr)

    reader = Reader(sock)
    reader.start()

    for b in "v27n02":
        sock.sendall(send_key(keys[b]))
        time.sleep(0.1)
    time.sleep(1)

    start_count = 45
    nums = []
    for ii in range(20):
        sock.sendall(send_key(keys["e"]))
        time.sleep(0.9)

        command = "573" + oct(start_count + ii)[2:]
        for idx, b in enumerate(command):
            sock.sendall(send_key(keys[b]))
            deadline = time.time() + 20
            while True:
                time.sleep(0.3)
                with lock:
                    get = R3[idx]
                if numLookup.get(get) == b:
                    break
                if time.time() > deadline:
                    print(f"按键回显超时 idx={idx} b={b} R3={R3}", file=sys.stderr)
                    reader.running = False
                    return 1

        sock.sendall(send_key(keys["e"]))
        time.sleep(0.9)
        deadline = time.time() + 20
        while True:
            try:
                with lock:
                    num = int(format_nums(R1), 8)
                break
            except ValueError:
                if time.time() > deadline:
                    print(f"读取 R1 超时 R1={R1}", file=sys.stderr)
                    reader.running = False
                    return 1
                time.sleep(0.1)
        if num == 0o37777:
            break
        nums.append(num)

    hi, lo = nums[-2:]
    print(f"[solve_ref] nums={[oct(n) for n in nums]} PI/16 words={oct(hi)},{oct(lo)}", file=sys.stderr)

    reader.running = False
    reader.join(timeout=2)

    hi_b = bin(hi)[2:].zfill(14)
    lo_b = bin(lo)[2:].zfill(14)
    bits = hi_b + lo_b
    value = 0.0
    for idx, bit in enumerate(bits):
        if bit == "1":
            value += 2.0 ** (-1 - idx)
    pi_value = value * 16
    print(f"[solve_ref] decoded PI={pi_value:.9f}", file=sys.stderr)

    sock.settimeout(30)
    sock.sendall("{:1.09f}\n".format(pi_value).encode())
    out = b""
    while True:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        out += chunk
        if b"Flag:" in out or b"Wrong" in out:
            break
    sock.close()
    text = out.decode("utf-8", "replace")
    print(text, end="")
    m = re.search(r"SATCTF\{[0-9a-f]{20}\}", text)
    if not m:
        print("\n[solve_ref] 未拿到 flag", file=sys.stderr)
        return 1
    print(f"\n[solve_ref] FLAG={m.group(0)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
