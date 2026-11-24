"""真实主机靶机（G05 / 地面段运维网关）的链路验证。

与 integration_test.py 不同，这个用例要求代理后面真的挂着一台靶机，
因此只在部署了 ground-ops 容器的环境里跑：

    RANGE_BASE=http://127.0.0.1:18080 python tests/target_test.py

验证三件事：
1. G05 的连接命令是 ssh，而不是 nc；
2. 经链路代理能读到真实 OpenSSH banner（说明字节流是透传的）；
3. 靶机给出的 flag 能在平台判分通过。
"""

from __future__ import annotations

import json
import os
import socket
import sys
import urllib.request

BASE = os.environ.get("RANGE_BASE", "http://127.0.0.1:18080")
FLAG = os.environ.get("RANGE_OPS_FLAG", "SATCTF{0ps_console_bootstrap_2026}")


def api(path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def main() -> None:
    team = api("/api/team", {"name": "ops-link-test"})
    swapped = api("/api/challenge", {"token": team["token"], "slug": "G05"})
    assert swapped["active_challenge"] == "G05", swapped
    assert swapped["backend"] == "tcp", swapped
    assert swapped["nc_command"].startswith("ssh "), swapped["nc_command"]
    print("[PASS] G05 access: ssh over the satellite link")

    host = BASE.split("//", 1)[1].split(":")[0]
    sock = socket.create_connection((host, team["proxy_port"]), timeout=15)
    banner = sock.recv(80)
    sock.close()
    assert banner.startswith(b"SSH-2.0-"), banner
    print(f"[PASS] transparent passthrough: {banner.decode().strip()}")

    result = api("/api/submit", {"token": team["token"], "challenge": "G05", "flag": FLAG})
    assert result["correct"], result
    print(f"[PASS] scoring: {result['message']}")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"[FAIL] {exc}")
        sys.exit(1)
