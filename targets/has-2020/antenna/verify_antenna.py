#!/usr/bin/env python3
"""端到端验证：官方 challenge 容器/进程 + 官方 solver 能否解出 flag。

启动一个 TCP 服务把 challenge.py 的 stdin/stdout 桥到 socket，
然后跑官方 solver.py（HOST/PORT 模式）连上来解题，最后确认拿到 flag。
"""
import asyncio
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
SEED = "28600234639240994175"
FLAG = "SATCTF{has2020_antenna_verified}"


async def handle(r, w):
    env = dict(os.environ, SEED=SEED, FLAG=FLAG)
    proc = await asyncio.create_subprocess_exec(
        PY, os.path.join(HERE, "challenge.py"),
        "--tle-file", os.path.join(HERE, "active.txt"),
        "--groundstation-file", os.path.join(HERE, "worldcities_agg.csv"),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env, cwd=HERE,
    )
    async def c2p():
        try:
            while True:
                d = await r.read(4096)
                if not d: break
                proc.stdin.write(d); await proc.stdin.drain()
        except Exception: pass
        try: proc.stdin.close()
        except Exception: pass
    async def p2c():
        try:
            while True:
                d = await proc.stdout.read(4096)
                if not d: break
                w.write(d); await w.drain()
        except Exception: pass
        try: w.close()
        except Exception: pass
    await asyncio.gather(c2p(), p2c(), return_exceptions=True)


async def main():
    srv = await asyncio.start_server(handle, "127.0.0.1", 31337)
    async with srv:
        env = dict(os.environ, HOST="127.0.0.1", PORT="31337", TICKET="")
        solver = await asyncio.create_subprocess_exec(
            PY, os.path.join(HERE, "solver.py"),
            "--tle-file", os.path.join(HERE, "active.txt"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env, cwd=HERE,
        )
        out, err = await asyncio.wait_for(solver.communicate(), timeout=120)
        print("=== solver stdout ===")
        print(out.decode("utf-8", "replace")[:2000])
        print("=== solver stderr ===")
        print(err.decode("utf-8", "replace")[:3000])
        ok = FLAG in (out + err).decode("utf-8", "replace")
        print("=== VERIFY:", "PASS flag recovered" if ok else "FAIL", "===")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
