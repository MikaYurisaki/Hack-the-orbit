#!/usr/bin/env python3
"""rogue 接入本星座 7 颗 GEO + 地面站真值表后的端到端回归（服务器上运行）。"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

BASE = "http://127.0.0.1:18080"
ROOT = Path(os.environ.get("RANGE_ROOT", "/home/ubuntu/space-cyber-range"))
HAS = ROOT / "targets" / "has-2020"


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def main():
    name = "rogue-verify-" + time.strftime("%H%M%S")
    reg = post("/api/register", {"name": name, "password": "test1234"})
    token = reg["token"]
    # rogue 绑定 M02-05，此刻不在 GS-01 直视范围，需先攻破其 ISL 邻星 M02-04（sparc2）
    # 才能以 RELAY 访问；这里写入前置攻破记录，等价于已完成 sparc2。
    import sqlite3
    db = sqlite3.connect(str(ROOT / "data" / "range.db"))
    db.execute("INSERT OR IGNORE INTO has_node_capture(team_id,slug,node,solved_at) VALUES(?,?,?,?)",
               (reg["id"], "sparc2", "M02-04", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    db.commit()
    db.close()
    info = post("/api/has/open", {"token": token, "slug": "rogue"})
    with urllib.request.urlopen(BASE + "/api/has/attachment?token=" + token + "&slug=rogue", timeout=60) as r:
        blob = r.read()
    print(f"attachment bytes={len(blob)}")
    with tempfile.TemporaryDirectory(prefix="rogue_verify_") as tmp:
        zp = Path(tmp) / "rogue.zip"
        zp.write_bytes(blob)
        with zipfile.ZipFile(zp) as zf:
            names = zf.namelist()
            zf.extractall(Path(tmp) / "extract")
        print("zip entries:", names)
        assert sum(1 for n in names if re.match(r"sat_\d+\.wav$", n)) == 7
        p = subprocess.run([sys.executable, str(HAS / "rogue" / "solve_ref.py"),
                            "--host", "127.0.0.1", "--port", "17219",
                            "--token", token, "--dir", str(Path(tmp) / "extract"),
                            "--rx-wav", str(HAS / "rogue" / "solver_tool" / "rx_wav")],
                           capture_output=True, text=True, timeout=180)
        print(p.stdout[-1200:])
        print(p.stderr[-600:])
        m = re.search(r"SATCTF\{[0-9a-f]{20}\}", p.stdout + p.stderr)
        if not m:
            print("ROGUE FAIL: no flag")
            return 1
        res = post("/api/has/submit", {"token": token, "slug": "rogue", "flag": m.group(0)})
        print("submit:", res)
        return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
