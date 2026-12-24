#!/usr/bin/env python3
"""monroe（That's not on my calendar）参考解题脚本 —— 移植官方 solver 的 CCSDS 流程。

端口 17235：连接后首行发送 `TEAM <token>`，等待 cFS 启动日志出现
"CFE_ES_Main entering OPERATIONAL state"。本环境把官方 solver 的第二个 TCP
（cfs-wrapper 的 54321）合并进同一条连接：之后直接发送官方 solver 的两条
CCSDS 命令包（EnableTlm 指定遥测目的 127.0.0.1；addSchEntry 把 msg-id 0x2A
加入调度槽位 4/活动 5，连发两次），持续读取同一连接上的遥测/日志字节流，
匹配 SATCTF{...}。

用法：
  python solve_ref.py --host 119.45.187.186 --port 17235 --token <team_token>
（也可用环境变量 HOST / PORT / TEAM_TOKEN）
"""
from __future__ import annotations

import argparse
import binascii
import os
import re
import socket
import sys
import threading
import time

ENABLE_TLM = binascii.unhexlify("1880C0000011079A3132372E302E302E3100000000000000")
ADD_SCH_ENTRY = binascii.unhexlify("1895C000000D0591040005000100010000002A00")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.getenv("HOST", "119.45.187.186"))
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "17235")))
    ap.add_argument("--token", default=os.getenv("TEAM_TOKEN", ""))
    ap.add_argument("--timeout", type=float, default=120.0)
    args = ap.parse_args()
    if not args.token:
        print("需要 --token 或环境变量 TEAM_TOKEN", file=sys.stderr)
        return 2

    sock = socket.create_connection((args.host, args.port), timeout=20)
    sock.sendall(f"TEAM {args.token}\n".encode())

    state = {"buf": b"", "op": False, "done": threading.Event(), "flag": None}
    lock = threading.Lock()

    def reader():
        sock.settimeout(0.2)
        while not state["done"].is_set():
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            with lock:
                state["buf"] += chunk
                if b"CFE_ES_Main entering OPERATIONAL state" in state["buf"]:
                    state["op"] = True
                m = re.search(rb"SATCTF\{[0-9a-f]{20}\}", state["buf"])
                if m:
                    state["flag"] = m.group(0).decode()
                    state["done"].set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()

    t0 = time.time()
    while time.time() - t0 < args.timeout:
        with lock:
            if state["op"]:
                break
        if state["done"].is_set():
            break
        time.sleep(0.2)
    if not state["op"]:
        print("cFS 未进入 OPERATIONAL state", file=sys.stderr)
        state["done"].set()
        return 1
    print("[solve_ref] cFS operational", file=sys.stderr)

    time.sleep(1)
    sock.sendall(ENABLE_TLM)
    print("[solve_ref] sent EnableTlm", file=sys.stderr)
    time.sleep(3)
    sock.sendall(ADD_SCH_ENTRY)
    print("[solve_ref] sent addSchEntry #1", file=sys.stderr)
    time.sleep(3)
    sock.sendall(ADD_SCH_ENTRY)
    print("[solve_ref] sent addSchEntry #2", file=sys.stderr)

    state["done"].wait(timeout=20)
    flag = state["flag"]
    state["done"].set()
    try:
        sock.close()
    except Exception:
        pass
    if not flag:
        print("[solve_ref] 未在遥测流中发现 flag", file=sys.stderr)
        return 1
    print(f"[solve_ref] FLAG={flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
