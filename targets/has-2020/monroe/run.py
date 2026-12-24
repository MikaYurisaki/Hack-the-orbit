#!/usr/bin/env python3
"""monroe（That's not on my calendar）会话入口 —— 官方 cFS 的单连接协议包装。

官方形态：challenge 启动 core-cpu1（cFS 飞行软件）+ cfs-wrapper。cfs-wrapper 开
TCP:54321 供选手连接，选手连上后发的字节被转成 UDP 发往 cFS 命令口 1234；cFS
kit_to 的遥测 UDP 发到 127.0.0.1:1235，再由 cfs-wrapper 原样回写 TCP。选手的入口
stdio 只负责打印 "tcp:<host>:<port>" 与 cFS 启动日志，官方 solver 需再连第二个端口。

当前 bridge 每题只暴露一个公网 TCP 端口（17235），故本包装把两个逻辑通道并到同一条
stdio 连接：
  - cFS core-cpu1 的 stdout（启动日志）与遥测 UDP 1235 的原始字节都写到选手连接；
  - 选手发来的原始字节（CCSDS 命令包，与官方 solver 完全一致）直接 sendto 到本机
    127.0.0.1:1234 的 cFS 命令口；
  - 遥测接收 socket 仅 bind 127.0.0.1:1235（不新增任何公网监听）。
cFS 预编译运行包固定使用 UDP 1234/1235，因此用 /tmp/monroe_cfs.lock 文件锁把并发
会话串行化（同一时刻只跑一份 cFS，退出即释放）；每次连接使用独立临时目录，退出时
kill core-cpu1 并清理目录。FLAG 通过环境变量传给 core-cpu1 的 kit_to（getenv("FLAG")），
完整攻击路径不变：EnableTlm → 调度 msg 42 → cFS 遥测回包含 flag 的包。
"""
from __future__ import annotations

import fcntl
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CFS_SRC = os.path.join(HERE, "cfs")
LOCK_PATH = "/tmp/monroe_cfs.lock"
UDP_CMD_PORT = 1234
UDP_TLM_PORT = 1235


def out(data: bytes) -> None:
    try:
        os.write(1, data)
    except OSError:
        pass


def main() -> int:
    flag = os.getenv("FLAG")
    seed = os.getenv("SEED", "0")
    timeout_s = int(os.getenv("TIMEOUT", "300"))
    if not flag:
        sys.stderr.write("Error: no FLAG environment variable provided\n")
        return 1

    t0 = time.monotonic()
    lockf = None
    udp = None
    proc = None
    work = None
    try:
        lockf = open(LOCK_PATH, "w")
        fcntl.flock(lockf.fileno(), fcntl.LOCK_EX)

        # 遥测接收口：仅回环
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        udp.bind(("127.0.0.1", UDP_TLM_PORT))
        udp.setblocking(False)

        base = "/dev/shm" if os.access("/dev/shm", os.W_OK) else None
        work = tempfile.mkdtemp(prefix="monroe_", dir=base)
        run = os.path.join(work, "run")
        os.makedirs(run)
        shutil.copy2(os.path.join(CFS_SRC, "core-cpu1"), os.path.join(run, "core-cpu1"))
        shutil.copytree(os.path.join(CFS_SRC, "cf"), os.path.join(run, "cf"))
        os.chmod(os.path.join(run, "core-cpu1"), 0o755)
        for fn in os.listdir(os.path.join(run, "cf")):
            if fn.endswith(".so"):
                os.chmod(os.path.join(run, "cf", fn), 0o755)

        env = dict(os.environ, FLAG=flag, SEED=str(seed), TIMEOUT=str(timeout_s))
        proc = subprocess.Popen(["./core-cpu1"], cwd=run, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        cfd = proc.stdout.fileno()

        out(b"Starting up CFS UDP Forwarding Service on this connection (cFS UDP bridge)\r\n")
        out(b"Booting...\r\n")

        deadline = t0 + timeout_s
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                rlist, _, _ = select.select([0, cfd, udp], [], [], 0.2)
            except (OSError, ValueError):
                break
            if cfd in rlist:
                try:
                    chunk = os.read(cfd, 65536)
                except OSError:
                    chunk = b""
                if chunk:
                    out(chunk)
            if udp in rlist:
                while True:
                    try:
                        data, _addr = udp.recvfrom(65535)
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                    if not data:
                        break
                    out(data)
            if 0 in rlist:
                try:
                    chunk = os.read(0, 65535)
                except OSError:
                    break
                if not chunk:
                    break
                try:
                    udp.sendto(chunk, ("127.0.0.1", UDP_CMD_PORT))
                except OSError as e:
                    sys.stderr.write("[monroe] udp send error: %r\n" % (e,))
    except Exception as e:
        sys.stderr.write("[monroe] error: %r\n" % (e,))
    finally:
        try:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        except Exception:
            pass
        try:
            if udp:
                udp.close()
        except Exception:
            pass
        if work:
            shutil.rmtree(work, ignore_errors=True)
        try:
            if lockf:
                fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
                lockf.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
