#!/usr/bin/env python3
"""Hack-a-Sat 2020 antenna 题的 TCP 桥：把 nc 连接接到官方题容器。

官方 challenge.py 是 stdin/stdout 服务（打印题面 → 读解法 → 判对错 → 打印 flag）。
本桥为每个 TCP 连接起一个一次性容器（--rm -i），注入该队的 SEED/FLAG，
把 socket 与容器的 stdin/stdout 双向转发。等价于官方 ticket-taker 的会话部分。

用法：
  python has_bridge.py --listen 17200 --image has2020/antenna:challenge \
      --seed-map /path/seed_map.json --host 0.0.0.0
seed_map.json: {"<team_token>": {"seed": "123", "flag": "SATCTF{...}"}}
没有映射时用一个默认 seed（演示用）。
"""
import argparse
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

SEED_MAP = {}
SEED_MAP_PATH = ""
DEFAULT_SEED = "28600234639240994175"
DEFAULT_FLAG = "SATCTF{has2020_antenna_demo}"
IMAGE = "has2020/antenna:challenge"
ACTIVE = {}          # token -> set(writer)
LOCK = threading.Lock()


def issue_for(token):
    # 每次连接都重读 seed map：FastAPI 开题时会动态写入新队伍的 token。
    m = dict(SEED_MAP)
    if SEED_MAP_PATH and os.path.exists(SEED_MAP_PATH):
        try:
            with open(SEED_MAP_PATH, encoding="utf-8") as f:
                m = json.load(f)
        except Exception:
            pass
    entry = m.get(token or "", {})
    return str(entry.get("seed", DEFAULT_SEED)), str(entry.get("flag", DEFAULT_FLAG))


async def pipe_reader(reader, writer, label):
    try:
        while True:
            data = await reader.read(4096)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def handle_client(client_r, client_w):
    peer = client_w.get_extra_info("peername")
    token = ""
    try:
        first = await asyncio.wait_for(client_r.read(4096), timeout=5)
        text = first.decode("utf-8", "replace")
        lines = text.split("\n", 1)
        head = lines[0].strip()
        rest = lines[1].encode() if len(lines) > 1 else b""
        if head.upper().startswith("TEAM "):
            token = head[5:].strip()
        else:
            # 没有 TEAM 首行：整段都是数据，回退给容器
            rest = first
        seed, flag = issue_for(token)
        print(f"[bridge] {peer} token={token!r} seed={seed}", flush=True)

        # 直接用官方 challenge.py（服务器 venv 已装 skyfield/attrs/numpy1.x），
        # 不依赖 Docker 镜像；等价于官方容器里跑同一份源码。
        here = os.path.dirname(os.path.abspath(__file__))
        cmd = [
            sys.executable, "-u", os.path.join(here, "challenge.py"),
            "--tle-file", os.path.join(here, "active.txt"),
            "--groundstation-file", os.path.join(here, "worldcities_agg.csv"),
        ]
        env = dict(os.environ, SEED=seed, FLAG=flag)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env, cwd=here,
        )
        assert proc.stdin and proc.stdout and proc.stderr
        if rest:
            proc.stdin.write(rest)
            await proc.stdin.drain()
        t1 = asyncio.create_task(pipe_reader(client_r, proc.stdin, "c2p"))
        t2 = asyncio.create_task(pipe_reader(proc.stdout, client_w, "p2c"))
        async def drain_err():
            try:
                async for line in proc.stderr:
                    print(f"[bridge] stderr: {line.decode('utf-8','replace').rstrip()}", flush=True)
            except Exception:
                pass
        t3 = asyncio.create_task(drain_err())
        await asyncio.gather(t1, t2, return_exceptions=True)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3)
        except asyncio.TimeoutError:
            proc.kill()
        t3.cancel()
    except Exception as e:
        print(f"[bridge] error {peer}: {e!r}", flush=True)
    finally:
        try:
            client_w.close()
        except Exception:
            pass


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "image": IMAGE, "active": len(ACTIVE)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


async def main():
    global IMAGE, SEED_MAP, SEED_MAP_PATH
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, default=17200)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--image", default=IMAGE)
    ap.add_argument("--seed-map", default="")
    ap.add_argument("--health", type=int, default=17201)
    args = ap.parse_args()

    IMAGE = args.image
    SEED_MAP_PATH = args.seed_map
    if args.seed_map and os.path.exists(args.seed_map):
        with open(args.seed_map, encoding="utf-8") as f:
            SEED_MAP = json.load(f)

    srv = ThreadingHTTPServer(("0.0.0.0", args.health), HealthHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    server = await asyncio.start_server(handle_client, args.host, args.listen)
    print(f"[bridge] listening on {args.host}:{args.listen} image={IMAGE} health={args.health}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
