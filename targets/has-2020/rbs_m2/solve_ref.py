#!/usr/bin/env python3
"""rbs_m2（I see what you did there）参考解题脚本。

端口 17233：连接后首行发送 `TEAM <token>`，读取 challenge 打印的地面站/观测时间；
开题接口会返回本队 SEED，按官方 randomize_challenge 同一逻辑（seed >> 2）即可
重现该 seed 下的三颗被跟踪卫星；依次提交卫星名（每行一个 + 空行）后拿到 flag。

用法：
  python solve_ref.py --host 119.45.187.186 --port 17233 --token <team_token> --seed <seed>
（也可用环境变量 HOST / PORT / TEAM_TOKEN / SEED）
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from randomize_challenge import RandomChallengeFactory  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.getenv("HOST", "119.45.187.186"))
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "17233")))
    ap.add_argument("--token", default=os.getenv("TEAM_TOKEN", ""))
    ap.add_argument("--seed", default=os.getenv("SEED", ""))
    ap.add_argument("--timeout", type=float, default=120.0)
    args = ap.parse_args()
    if not args.token or not args.seed:
        print("需要 --token 与 --seed（或环境变量 TEAM_TOKEN / SEED）", file=sys.stderr)
        return 2

    # 与本星座真值源、题容器使用同一份 TLE/站址；默认 official 文件仅在脱离靶场时兜底
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))  # 项目根
    tle = os.environ.get("HAS_TLE_FILE", os.path.join(root, "data", "constellation.tle"))
    gs = os.environ.get("HAS_GS_FILE", os.path.join(root, "data", "groundstations.csv"))
    if not os.path.exists(tle):
        tle, gs = os.path.join(HERE, "active.txt"), os.path.join(HERE, "worldcities_agg.csv")
    rcf = RandomChallengeFactory(tle, gs)
    challenge = rcf.create_random_challenge(int(args.seed) >> 2, num_sats=2)
    names = [sat.name for sat in challenge.satellites]
    print(f"[solve_ref] seed->sats: {names}", file=sys.stderr)

    sock = socket.create_connection((args.host, args.port), timeout=20)
    sock.settimeout(args.timeout)
    sock.sendall(f"TEAM {args.token}\n".encode())

    buf = b""
    while b"Please submit" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    text = buf.decode("utf-8", "replace")
    print(text, end="", file=sys.stderr)
    if "Please submit" not in text:
        print("未收到题目提示", file=sys.stderr)
        return 1

    sock.sendall(("\n".join(names) + "\n\n").encode())
    out = b""
    while True:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        out += chunk
        if b"Flag:" in out or b"Incorrect" in out:
            break
    sock.close()
    result = out.decode("utf-8", "replace")
    print(result, end="")
    m = re.search(r"SATCTF\{[0-9a-f]{20}\}", result)
    if not m:
        print("\n[solve_ref] 未拿到 flag", file=sys.stderr)
        return 1
    print(f"\n[solve_ref] FLAG={m.group(0)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
