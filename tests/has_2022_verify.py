# -*- coding: utf-8 -*-
"""End-to-end verification for the 3 unmodified HaaS 3 2022 qualifier challenges.

Run on the server (needs docker for dijkstar's upstream binary):
    cd /home/ubuntu/space-cyber-range
    ./.venv/bin/python tests/has_2022_verify.py [BASE_URL]

It registers one temporary team, opens each challenge (if a bound LEO node is out
of contact it writes a same-node prerequisite capture row, like a player who has
already solved the other challenge on that node), runs each reference client
against the bridge port, submits the returned flag, and checks solved.
No real flag is printed.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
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

# slug -> (bridge port, bound satellite node)
SPECS = [
    ("black_hole", 17236, "G08"),
    ("sunfun", 17237, "G10"),
    ("dijkstar", 17238, "G09"),
]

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


def ensure_reachable(reg: dict, token: str, slug: str) -> dict:
    """目标星此刻不在直连/中继窗口时，写入同节点前置攻破记录（等价于解出该节点另一题）。"""
    q = urllib.parse.urlencode({"token": token})
    code, nodes = get("/api/has/nodes?" + q)
    item = ((nodes.get("items") or {}).get(slug) or {}) if code == 200 else {}
    if item and item.get("state") == "OUT":
        node = item.get("node") or ""
        db = sqlite3.connect(str(ROOT / "data" / "range.db"))
        db.execute(
            "INSERT OR IGNORE INTO has_node_capture(team_id,slug,node,solved_at) VALUES(?,?,?,?)",
            (reg["id"], "prereq-" + node, node, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        )
        db.commit()
        db.close()
        code, nodes = get("/api/has/nodes?" + q)
        item = ((nodes.get("items") or {}).get(slug) or {}) if code == 200 else {}
    return item


def main() -> None:
    name = "has2022-" + time.strftime("%H%M%S")
    code, reg = post("/api/register", {"name": name, "password": "test1234"})
    check("register temp team", code == 200 and bool(reg.get("token")), code)
    token = reg.get("token", "")
    if not token:
        print(f"==== HAS2022 VERIFY: {passed} PASS / {failed} FAIL ====")
        raise SystemExit(1)

    for slug, port, node in SPECS:
        item = ensure_reachable(reg, token, slug)
        check(
            f"{slug} bound to satellite node {node}",
            item.get("node") == node and item.get("node_kind") == "satellite",
            item,
        )
        code, info = post("/api/has/open", {"token": token, "slug": slug})
        check(
            f"{slug} open deployed nc port {port}",
            code == 200 and info.get("deployed") is True and info.get("kind") == "nc"
            and info.get("port") == port and info.get("node") == node,
            {"code": code, "info": {k: info.get(k) for k in ("deployed", "kind", "port", "node", "error")}},
        )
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

    # 2022 三题挂在新增的专属 GEO 中继节点，不与 2020 题共用卫星
    code, nodes = get("/api/has/nodes?token=" + urllib.parse.quote(token))
    items = (nodes.get("items") or {}) if code == 200 else {}
    mp = (nodes.get("map") or {}) if code == 200 else {}
    check("node map covers 35 entries (32 + 3 HaaS 2022)", len(mp) == 35, len(mp))
    check("HaaS 2022 slugs are in node items",
          all(s in items for s, _, _ in SPECS), [s for s, _, _ in SPECS if s not in items])
    check("black_hole on dedicated G08 (not basic-service's G02)",
          mp.get("black_hole") == "G08" and mp.get("basic-service") != "G08", mp.get("black_hole"))
    check("dijkstar on dedicated G09 (not basic-handoff's G03)",
          mp.get("dijkstar") == "G09" and mp.get("basic-handoff") != "G09", mp.get("dijkstar"))
    check("sunfun on dedicated G10 (not bus's L01-01)",
          mp.get("sunfun") == "G10" and mp.get("bus") != "G10", mp.get("sunfun"))
    check("all 35 node bindings are unique (no satellite shared)",
          len(set(mp.values())) == len(mp) == 35, len(set(mp.values())))
    # 同星多题：解出 black_hole 不会把同节点的 basic-service 连带标成已解
    bs = items.get("basic-service") or {}
    check("solving black_hole does not mark basic-service solved",
          bs.get("solved") is not True and bs.get("state") != "SOLVED", bs.get("state"))
    check("old pending cards remain mapped/pending",
          "vaxthesat" in items and "spacedb" not in items and "spacerace" not in items,
          {s: s in items for s in ("vaxthesat", "spacedb", "spacerace")})

    print(f"==== HAS2022 VERIFY: {passed} PASS / {failed} FAIL ====")
    raise SystemExit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
