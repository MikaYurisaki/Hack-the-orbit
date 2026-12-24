#!/usr/bin/env python3
"""Bytes Away! (patch) 会话入口（监听 17222）。

选手连上后先发首行 `TEAM <token>`；本脚本按该队 SEED 取 cFS 运行包（首次构建并缓存），
起一份独立的 cFS（core-cpu1 + 改造后的 cfs-wrapper，内部 UDP 端口按队分配），
然后把 `tcp:<PUBLIC_HOST>:<port>` 告诉选手——与官方题面一致：
选手用第二个 TCP 连接连到 cFS 的 CCSDS 命令/遥测通道，发 KIT_TO/MM 命令拿 flag。
"""
import hashlib
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_patch  # noqa: E402

TIMEOUT = int(os.getenv("TIMEOUT", "300"))
FLAG = os.getenv("FLAG", "SATCTF{patch_placeholder}")
SEED = os.getenv("SEED", "1234567890")
PUBLIC_HOST = os.getenv("RANGE_PUBLIC_HOST", "119.45.187.186")
PORT_MIN = int(os.getenv("RANGE_PATCH_PORT_MIN", "17243"))
PORT_MAX = int(os.getenv("RANGE_PATCH_PORT_MAX", "17252"))


def out(data: bytes) -> None:
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except (BrokenPipeError, OSError):
        pass


def pick_port() -> int:
    n = PORT_MAX - PORT_MIN + 1
    start = int(hashlib.sha256(SEED.encode()).hexdigest()[:8], 16) % n
    for i in range(n):
        p = PORT_MIN + (start + i) % n
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("no free patch wrapper port")


def main() -> None:
    workdir = None
    procs = []
    t0 = time.monotonic()
    try:
        try:
            m = gen_patch.ensure_bundle(SEED)
        except Exception as e:  # noqa: BLE001
            out(f"Error: cFS bundle unavailable: {e}\r\n".encode())
            return
        try:
            tcp_port = pick_port()
        except Exception as e:  # noqa: BLE001
            out(f"Error: {e}\r\n".encode())
            return

        base = "/dev/shm" if os.access("/dev/shm", os.W_OK) else None
        workdir = tempfile.mkdtemp(prefix="patch-", dir=base)
        run = Path(workdir) / "run"
        run.mkdir()
        bundle = Path(m["bundle"])
        shutil.copy2(bundle / "core-cpu1", run / "core-cpu1")
        shutil.copy2(bundle / "cfs-wrapper", run / "cfs-wrapper")
        shutil.copytree(bundle / "cf", run / "cf")

        env = dict(os.environ)
        env.update({
            "FLAG": FLAG, "SEED": SEED,
            "CFS_TCP_PORT": str(tcp_port),
            "CFS_TLM_PORT": str(int(m["tlm_port"])),
            "CFS_CMD_PORT": str(int(m["cmd_port"])),
            "TIMEOUT": str(TIMEOUT),
        })
        wlog = open(Path(workdir) / "wrapper.log", "wb")
        wrapper = subprocess.Popen(["./cfs-wrapper"], cwd=str(run), env=env,
                                   stdout=wlog, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        procs.append(wrapper)

        out(f"Starting up CFS UDP Forwarding Service on tcp:{PUBLIC_HOST}:{tcp_port}\r\n".encode())
        out(b"Booting...\r\n")
        core = subprocess.Popen(["./core-cpu1"], cwd=str(run), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True)
        procs.append(core)
        cfd = core.stdout.fileno()

        deadline = t0 + TIMEOUT
        while time.monotonic() < deadline:
            if core.poll() is not None or wrapper.poll() is not None:
                break
            try:
                r, _, _ = select.select([0, cfd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if cfd in r:
                chunk = os.read(cfd, 4096)
                if chunk:
                    out(chunk)
            if 0 in r:
                try:
                    chunk = os.read(0, 4096)
                except OSError:
                    break
                if not chunk:
                    break  # 选手关闭了入口连接
    except (KeyboardInterrupt, SystemExit):
        pass
    except Exception as e:  # noqa: BLE001
        out(f"Error: {e}\r\n".encode())
    finally:
        for p in reversed(procs):
            try:
                os.killpg(os.getpgid(p.pid), 9)
            except Exception:
                pass
            try:
                p.wait(timeout=2)
            except Exception:
                pass
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
