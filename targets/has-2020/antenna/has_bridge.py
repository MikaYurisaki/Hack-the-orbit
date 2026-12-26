#!/usr/bin/env python3
"""Hack-a-Sat 2020 真题靶场的 TCP 桥：按端口路由到各题的官方 challenge。

每题一个监听端口（见 ROUTES），选手 nc 连接后首行发 `TEAM <token>`，
桥按 token 从 data/has_seed_map.json 查该队该题的 SEED/FLAG 并起官方题进程，
把 socket 与子进程 stdin/stdout 双向转发。等价于官方 ticket-taker 的会话部分。

用法（systemd 里就是这么起的）：
  python has_bridge.py --listen 17200 --health 17201 \
      --seed-map /path/data/has_seed_map.json
seed_map.json: {"<team_token>": {"<slug>": {"seed": "...", "flag": "..."}}}
（兼容旧的 {"<token>": {"seed","flag"}} 写法，按 antenna 处理）
"""
import argparse
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)  # targets/has-2020
ROOT = os.path.dirname(os.path.dirname(BASE))  # 项目根（BASE=targets/has-2020）
BASE2022 = os.path.join(ROOT, "targets", "has-2022")
DATA = os.path.join(ROOT, "data")
# 全星座统一真值源：题容器与选手附件、服务端轨道引擎读同一份文件
TLE_FILE = os.environ.get("HAS_TLE_FILE", os.path.join(DATA, "constellation.tle"))
GS_FILE = os.environ.get("HAS_GS_FILE", os.path.join(DATA, "groundstations.csv"))
SIM_EPOCH = os.environ.get("HAS_SIM_EPOCH", "2026-11-23T01:30:00Z")
# 我方西安站（与 app/config.py GROUND_STATIONS[0] 一致）
OWN_GS_LAT = "34.3416 N"
OWN_GS_LON = "108.9398 E"


def _prepare_sunfun_dir() -> str:
    """官方 sunfun 从 cwd 读 sat.tle/de440s.bsp；用隔离目录注入本星座 TLE，
    官方 39 个文件与 SHA256SUMS.upstream 保持逐字节不变。"""
    d = os.path.join(DATA, "has_sunfun_run")
    os.makedirs(d, exist_ok=True)
    bsp = os.path.join(BASE2022, "sunfun", "static", "de440s.bsp")
    link = os.path.join(d, "de440s.bsp")
    if not os.path.exists(link):
        os.symlink(bsp, link)
    with open(TLE_FILE, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    with open(os.path.join(d, "sat.tle"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines[:3]) + "\n")
    return d

SEED_MAP = {}
SEED_MAP_PATH = ""
DEFAULT_SEED = "1234567890"
DEFAULT_FLAG = "SATCTF{has2020_antenna_demo}"


def build_routes(antenna_port: int):
    """slug -> {port, cwd, cmd}。端口与 app/has.py DEPLOYED 保持一致。"""
    py = sys.executable
    return {
        "antenna": {
            "port": antenna_port,
            "cwd": HERE,
            "cmd": [py, "-u", os.path.join(HERE, "challenge.py"),
                    "--tle-file", TLE_FILE,
                    "--groundstation-file", GS_FILE],
        },
        "attitude": {
            "port": 17202,
            "cwd": os.path.join(BASE, "attitude", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
        },
        "basic-service": {
            "port": 17203,
            "cwd": os.path.join(BASE, "basic-service", "challenge"),
            "cmd": [os.path.join(BASE, "basic-service", "challenge", "challenge")],
        },
        "basic-handoff": {
            "port": 17204,
            "cwd": os.path.join(BASE, "basic-handoff"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {
                # 临时 HTTP 落地页走 Lighthouse 已放行的 17200-17300 段（17264-17299 给 handoff）
                "PUBLIC_HOST": os.environ.get("RANGE_PUBLIC_HOST", "119.45.187.186"),
                "HANDOFF_PORT_MIN": "17264",
                "HANDOFF_PORT_MAX": "17299",
                "HANDOFF_TIMEOUT": os.environ.get("RANGE_HANDOFF_TIMEOUT", "180"),
            },
        },
        "verizon": {
            "port": 17205,
            "cwd": os.path.join(BASE, "verizon"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {"TIMEOUT": "600"},
        },
        "spacebook": {
            "port": 17206,
            "cwd": os.path.join(BASE, "spacebook", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {"TIMEOUT": "300"},
        },
        "centroids": {
            "port": 17207,
            "cwd": os.path.join(BASE, "centroids", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {"TIMEOUT": "300"},
        },
        "jackson": {
            "port": 17208,
            "cwd": os.path.join(BASE, "jackson", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {
                "TIMEOUT": "600",
                "HAS_TLE_FILE": TLE_FILE,
                "HAS_JACKSON_TIME": SIM_EPOCH,
                "HAS_JACKSON_GS": f"{OWN_GS_LAT}|{OWN_GS_LON}",
            },
        },
        "goose": {
            "port": 17209,
            "cwd": os.path.join(BASE, "goose"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {"TIMEOUT": "180"},
        },
        "mission": {
            "port": 17210,
            "cwd": os.path.join(BASE, "mission", "challenge"),
            "cmd": [py, "-u", "run.py"],
            "env": {
                "TIMEOUT": "300",
                "HAS_TLE_FILE": TLE_FILE,
                "HAS_GS_FILE": GS_FILE,
                "HAS_MISSION_T0": SIM_EPOCH,
            },
        },
        "bus": {
            "port": 17211,
            "cwd": os.path.join(BASE, "bus"),
            "cmd": [os.path.join(BASE, "bus", "challenge", "bin", "hts_bus_challenge")],
            "env": {"TIMEOUT": "120"},
        },
        "tweet": {
            "port": 17212,
            "cwd": os.path.join(BASE, "tweet", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {"TIMEOUT": "120"},
        },
        "myspace": {
            "port": 17213,
            "cwd": os.path.join(BASE, "myspace", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {"TIMEOUT": "300"},
        },
        "filter": {
            "port": 17214,
            "cwd": os.path.join(BASE, "filter", "challenge"),
            "cmd": [py, "-u", "run.py"],
            "env": {"TIMEOUT": "300"},
        },
        "beckley": {
            "port": 17215,
            "cwd": os.path.join(BASE, "beckley"),
            "cmd": [py, "-u", "challenge.py"],
            "env": {
                "TIMEOUT": "300",
                "HAS_TLE_FILE": TLE_FILE,
                "HAS_GS_FILE": GS_FILE,
                "HAS_BECKLEY_TIME": SIM_EPOCH,
            },
        },
        "modem": {
            "port": 17216,
            "cwd": os.path.join(BASE, "modem", "src"),
            "cmd": [py, "-u", "run_challenge.py"],
            "env": {"TIMEOUT": "300"},
        },
        "rfmagic": {
            "port": 17217,
            "cwd": os.path.join(BASE, "rfmagic"),
            # 定制 vmips 从环境变量 FLAG 读本队 flag 放进 Flag Device；固件通过 UART 交互
            "cmd": [os.path.join(BASE, "rfmagic", "vmips"), "-o", "memsize=2097152", "firmware.bin"],
        },
        "chagford": {
            "port": 17218,
            "cwd": os.path.join(BASE, "chagford"),
            "cmd": [py, "-u", "run.py"],
            "env": {
                "PUBLIC_HOST": os.environ.get("RANGE_PUBLIC_HOST", "119.45.187.186"),
                "CHAGFORD_PORT_MIN": "17223",
                "CHAGFORD_PORT_MAX": "17232",
                "TIMEOUT": "420",
            },
            "banner": "Ticket please:\r\n",
        },
        "rogue": {
            "port": 17219,
            "cwd": os.path.join(BASE, "rogue", "challenge"),
            "cmd": [py, "-u", "challenge.py"],
            # 与本星座 7 颗 GEO 星和地面站真值表对齐
            "env": {"TIMEOUT": "600", "NUM_SATS": "7", "HAS_GS_FILE": GS_FILE},
            "banner": "Ticket please:\r\n",
        },
        "sparc1": {
            "port": 17220,
            "cwd": os.path.join(BASE, "sparc1"),
            "cmd": [py, "-u", "run.py"],
            "env": {"TIMEOUT": "120"},
        },
        "sparc2": {
            "port": 17221,
            "cwd": os.path.join(BASE, "sparc2"),
            "cmd": [py, "-u", "run.py"],
            "env": {"TIMEOUT": "300"},
        },
        "patch": {
            "port": 17222,
            "cwd": os.path.join(BASE, "patch"),
            "cmd": [py, "-u", "run.py"],
            "env": {
                "PUBLIC_HOST": os.environ.get("RANGE_PUBLIC_HOST", "119.45.187.186"),
                "TIMEOUT": "300",
            },
        },
        "rbs_m2": {
            "port": 17233,
            "cwd": os.path.join(BASE, "rbs_m2"),
            "cmd": [py, "-u", os.path.join(BASE, "rbs_m2", "challenge.py"),
                    "--tle-file", TLE_FILE,
                    "--groundstation-file", GS_FILE],
            "env": {"TIMEOUT": "300"},
        },
        "apollo_gcm": {
            "port": 17234,
            "cwd": os.path.join(BASE, "apollo_gcm"),
            "cmd": [py, "-u", "run.py"],
            "env": {"TIMEOUT": "300"},
        },
        "monroe": {
            "port": 17235,
            "cwd": os.path.join(BASE, "monroe"),
            "cmd": [py, "-u", "run.py"],
            "env": {"TIMEOUT": "300"},
        },
        # HaaS 3 2022 资格赛官方公开题（官方目录/源码未改动）
        "black_hole": {
            "port": 17236,
            "cwd": os.path.join(BASE2022, "black_hole", "challenge"),
            "cmd": [py, "-u", os.path.join(BASE2022, "black_hole", "challenge", "chal.py")],
            "env": {"TIMEOUT": "300"},
        },
        "sunfun": {
            "port": 17237,
            # 隔离运行目录：sat.tle 注入本星座 TLE，de440s.bsp 软链到官方文件；
            # 官方 challenge/ 源码与 SHA256SUMS.upstream 保持逐字节不变。
            "cwd": _prepare_sunfun_dir(),
            "cmd": [py, "-u", os.path.join(BASE2022, "sunfun", "challenge", "challenge.py")],
            "env": {
                "TIMEOUT": "120",
                # 项目主环境 skyfield 1.18 过旧；用隔离的官方 PyPI skyfield 1.49。
                "PYTHONPATH": os.path.join(BASE2022, "runtime", "skyfield149"),
            },
        },
        "dijkstar": {
            "port": 17238,
            # 官方 challenge.py 通过 /challenge/test.sh 调用随题二进制；
            # 只读挂载到 /challenge + 已有 python:3.12-slim 基础镜像，保持原始路径与源码。
            "cwd": BASE2022,
            "cmd": [
                "docker", "run", "--rm", "-i",
                "-v", os.path.join(BASE2022, "dijkstar", "challenge") + ":/challenge:ro",
                "-w", "/challenge",
                "-e", "SEED", "-e", "FLAG", "-e", "TIMEOUT",
                "python:3.12-slim", "python3", "-u", "challenge.py",
            ],
            "env": {"TIMEOUT": "120"},
        },
    }


def issue_for(token, slug):
    # 每次连接都重读 seed map：FastAPI 开题时会动态写入新队伍的 token。
    m = dict(SEED_MAP)
    if SEED_MAP_PATH and os.path.exists(SEED_MAP_PATH):
        try:
            with open(SEED_MAP_PATH, encoding="utf-8") as f:
                m = json.load(f)
        except Exception:
            pass
    entry = m.get(token or "", {})
    if slug == "antenna" and "seed" in entry:  # 旧格式
        sub = entry
    elif isinstance(entry, dict):
        sub = entry.get(slug, {}) if isinstance(entry.get(slug), dict) else {}
    else:
        sub = {}
    return str(sub.get("seed", DEFAULT_SEED)), str(sub.get("flag", DEFAULT_FLAG))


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


async def handle_client(route, client_r, client_w):
    peer = client_w.get_extra_info("peername")
    token = ""
    slug = None
    try:
        banner = route.get("banner")
        if banner:
            client_w.write(banner.encode())
            await client_w.drain()
        first = await asyncio.wait_for(client_r.read(4096), timeout=20)
        if not first:
            return
        text = first.decode("utf-8", "replace")
        lines = text.split("\n", 1)
        head = lines[0].strip()
        rest = lines[1].encode() if len(lines) > 1 else b""
        if head.upper().startswith("TEAM "):
            parts = head.split()
            token = parts[1] if len(parts) > 1 else ""
            # 单端口复用：首行可写 "TEAM <token> <slug>" 指定题目；
            # 只写 "TEAM <token>" 时按该监听端口对应的默认题（port 17200 = antenna）。
            if len(parts) > 2 and parts[2] in ROUTES:
                slug = parts[2]
                route = ROUTES[slug]
        else:
            rest = first
        if slug is None:
            slug = route["slug"]
        seed, flag = issue_for(token, slug)
        print(f"[bridge:{slug}] {peer} token={token!r} seed={seed}", flush=True)

        cmd = [c.replace("{PY}", sys.executable) for c in route["cmd"]]
        # 所有 HaaS 题容器统一拿到本星座真值源（TLE / 地面站 / 仿真历元），
        # 题面数据与容器里可读取的环境同源；各题的 route.env 仍可覆盖。
        env = dict(os.environ, SEED=seed, FLAG=flag,
                   HAS_TLE_FILE=TLE_FILE, HAS_GS_FILE=GS_FILE, HAS_SIM_EPOCH=SIM_EPOCH)
        env.update(route.get("env") or {})
        env.pop("TRAILS", None)  # attitude/spacebook/centroids 要求缺省轮数
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env, cwd=route["cwd"],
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
                    print(f"[bridge:{slug}] stderr: {line.decode('utf-8','replace').rstrip()}", flush=True)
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
        print(f"[bridge:{slug}] error {peer}: {e!r}", flush=True)
    finally:
        try:
            client_w.close()
        except Exception:
            pass


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "routes": ROUTE_SUMMARY, "active": len(ACTIVE)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


ACTIVE = {}
ROUTE_SUMMARY = []
ROUTES = {}


async def main():
    global SEED_MAP, SEED_MAP_PATH, ROUTE_SUMMARY
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, default=17200, help="antenna 题监听端口")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--seed-map", default="")
    ap.add_argument("--health", type=int, default=17201)
    args = ap.parse_args()

    SEED_MAP_PATH = args.seed_map
    if args.seed_map and os.path.exists(args.seed_map):
        with open(args.seed_map, encoding="utf-8") as f:
            SEED_MAP = json.load(f)

    global ROUTES
    routes = build_routes(args.listen)
    ROUTES = {}
    for sl, rt in routes.items():
        ROUTES[sl] = dict(rt, slug=sl)
    ROUTE_SUMMARY = [{"slug": s, "port": r["port"]} for s, r in routes.items()]

    srv = ThreadingHTTPServer(("0.0.0.0", args.health), HealthHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    servers = []
    for sname, route in routes.items():
        def make_handler(sl):
            async def _h(r, w):
                ACTIVE[sl] = ACTIVE.get(sl, 0) + 1
                try:
                    await handle_client(ROUTES[sl], r, w)
                finally:
                    ACTIVE[sl] = ACTIVE.get(sl, 1) - 1
            return _h
        s = await asyncio.start_server(make_handler(sname), args.host, route["port"])
        servers.append(s)
        print(f"[bridge] {sname} listening on {args.host}:{route['port']} cwd={route['cwd']}", flush=True)

    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
