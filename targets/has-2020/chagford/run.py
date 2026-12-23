#!/usr/bin/env python3
"""chagford(Monkey in the Middle) 会话包装：bridge 起本进程，本进程起官方 challenge。

流程（对齐官方 ticket-taker + challenge 两段式）：
  1. bridge 已读走 TEAM <token>，把本队 SEED/FLAG 放进 env；
  2. 本脚本生成 hash.txt=sha256(SEED)（官方 makeHash.py 同款），挑一个空闲端口
     起 challenge，让它自己把 "Satellite listening on tcp:<host>:<port>" 打到 stdout；
  3. 选手随后直连那个临时端口做协议交互；
  4. 入口连接断开（stdin EOF）或超时后杀掉 challenge 并清理临时目录。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE / "bin" / "challenge"
PORT_MIN = int(os.getenv("CHAGFORD_PORT_MIN", "17220"))
PORT_MAX = int(os.getenv("CHAGFORD_PORT_MAX", "17249"))


def pick_port() -> int:
    for p in range(PORT_MIN, PORT_MAX + 1):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("chagford: no free port")


def main() -> int:
    seed = os.getenv("SEED", "0")
    flag = os.getenv("FLAG", "SATCTF{chagford_placeholder}")
    host = os.getenv("PUBLIC_HOST", "119.45.187.186")
    timeout = int(os.getenv("TIMEOUT", "420"))
    if not BIN.exists():
        print("challenge binary missing (run build.sh)", file=sys.stderr)
        return 1
    port = pick_port()
    work = Path(tempfile.mkdtemp(prefix="chagford_sess_"))
    try:
        (work / "hash.txt").write_bytes(hashlib.sha256(str(seed).encode()).digest())
        env = dict(os.environ)
        env.update({
            "SEED": str(seed), "FLAG": flag,
            "LISTEN_PORT": str(port), "SERVICE_HOST": host, "SERVICE_PORT": str(port),
        })
        proc = subprocess.Popen([str(BIN)], cwd=str(work), env=env,
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        eof = threading.Event()

        def watch_stdin() -> None:
            try:
                while sys.stdin.buffer.read(4096):
                    pass
            except Exception:
                pass
            eof.set()

        threading.Thread(target=watch_stdin, daemon=True).start()
        start = time.time()
        while proc.poll() is None and not eof.is_set() and time.time() - start < timeout:
            time.sleep(0.2)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
