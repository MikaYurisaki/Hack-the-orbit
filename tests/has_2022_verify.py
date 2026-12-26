# -*- coding: utf-8 -*-
"""End-to-end verification for the 3 unmodified HaaS 3 2022 qualifier challenges.

Run on the server (needs docker for dijkstar's upstream binary):
    cd /home/ubuntu/space-cyber-range
    ./.venv/bin/python tests/has_2022_verify.py [BASE_URL]

It registers one temporary team, opens each challenge, runs its reference client
against the bridge port, submits the returned SATCTF flag, and checks solved.
No real flag is printed.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080").rstrip("/")
ROOT = Path(os.environ.get("RANGE_ROOT", "/home/ubuntu/space-cyber-range"))
PY = ROOT / ".venv" / "bin" / "python"
TARGETS = ROOT / "targets" / "has-2022"
FLAG_RE = re.compile(r"SATCTF\{[0-9a-f]{20}\}")

passed = failed = 0


def check(name: str, ok: bool, detail="") -> None:
    global passed, failed
    if ok:
        passed += 1
        print("PASS " + name)
    else:
        failed += 1
        print("FAIL " + name + ((" :: " + str(detail)) if detail else ""))


def post(path: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read().decode())
        except Exception:
            data = {"raw": str(e)}
        return e.code, data


def get(path: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(BASE + path, timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {"raw": str(e)}


def tcp_port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            return True
    except OSError:
        return False


def main() -> None:
    name = "has2022-" + time.strftime("%H%M%S")
    code, reg = post("/api/register", {"name": name, "password": "test1234"})
    check("register temp team", code == 200 and bool(reg.get("token")), code)
    token = reg.get("token", "")
    if not token:
        print(f"==== HAS2022 VERIFY: {passed} PASS / {failed} FAIL ====")
        raise SystemExit(1)

    specs = [
        ("black_hole", 17236),
        ("sunfun", 17237),
        ("dijkstar", 17238),
    ]
    for slug, port in specs:
        code, info = post("/api/has/open", {"token": token, "slug": slug})
        check(
            f"{slug} open deployed nc port {port}",
            code == 200 and info.get("deployed") is True and info.get("kind") == "nc"
            and info.get("port") == port and not info.get("node"),
            {"code": code, "info": {k: info.get(k) for k in ("deployed", "kind", "port", "node", "error")}},
        )
        # Independent题走 has_map 之外的 DEPLOYED 放行；端口必须由 bridge 监听。
        check(f"{slug} bridge port {port} listening", tcp_port_open(port))

        script = TARGETS / slug / "solve_ref.py"
        check(f"{slug} reference client exists", script.is_file(), str(script))
        if not script.is_file():
            continue
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        try:
            proc = subprocess.run(
                [str(PY), "-X", "utf8", str(script), "--host", "127.0.0.1",
                 "--port", str(port), "--token", token],
                cwd=str(TARGETS / slug), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180,
            )
        except subprocess.TimeoutExpired:
            check(f"{slug} reference client solves", False, "timeout")
            continue
        found = FLAG_RE.findall(proc.stdout or "")
        flag = found[-1] if found else ""
        check(
            f"{slug} reference client solves",
            proc.returncode == 0 and bool(flag),
            (proc.stderr or proc.stdout or "")[-240:],
        )
        if not flag:
            continue
        code, result = post("/api/has/submit", {"token": token, "slug": slug, "flag": flag})
        check(f"{slug} submits SATCTF flag", code == 200 and result.get("ok") is True, {"code": code, "result": result})
        code, st = get("/api/has/status?" + urllib.parse.urlencode({"token": token, "slug": slug}))
        check(f"{slug} status solved", code == 200 and st.get("solved") is True, st)
        code, info2 = post("/api/has/open", {"token": token, "slug": slug})
        check(f"{slug} reopen shows solved", code == 200 and info2.get("solved") is True, info2.get("solved"))

    # 原 32 个节点映射与 3 道新独立题互不混淆
    code, nodes = get("/api/has/nodes?token=" + urllib.parse.quote(token))
    items = (nodes.get("items") or {}) if code == 200 else {}
    check("old node map still 32 entries", len(nodes.get("map") or {}) == 32, len(nodes.get("map") or {}))
    check("new slugs are independent (not in node items)",
          all(slug not in items for slug, _ in specs), [s for s, _ in specs if s in items])
    check("old pending cards remain mapped/pending",
          all(s in items for s in ("vaxthesat", "spacedb", "spacerace")) is False
          and "vaxthesat" in items,
          {s: s in items for s in ("vaxthesat", "spacedb", "spacerace")})

    print(f"==== HAS2022 VERIFY: {passed} PASS / {failed} FAIL ====")
    raise SystemExit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
