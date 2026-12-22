"""Hack-a-Sat 2020 新部署 5 题端到端验证。

流程与真实选手一致：注册/用现有队伍 -> POST /api/has/open -> 按首行 TEAM 连
bridge -> 用官方题解逻辑交互拿到 flag -> POST /api/has/submit 判分。
覆盖：basic-handoff / verizon / spacebook / centroids / jackson。

用法：
  python tests/has_play5_verify.py [base_url] [token]
默认 base_url=http://127.0.0.1:18080，bridge=127.0.0.1:17200。
"""
import io
import json
import os
import re
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("HAS_BASE", "http://127.0.0.1:18080")).rstrip("/")
TOKEN = sys.argv[2] if len(sys.argv) > 2 else os.getenv("HAS_TOKEN", "")
BRIDGE_HOST = os.getenv("HAS_BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.getenv("HAS_BRIDGE_PORT", "17200"))
ROOT = Path(__file__).resolve().parent.parent

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""), flush=True)


def post(path, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        return json.load(urllib.request.urlopen(req, timeout=20))
    except urllib.error.HTTPError as e:
        return {"_status": e.code, "_body": e.read().decode("utf-8", "replace")}


def get_bytes(path, timeout=60):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return r.read()


def open_challenge(slug):
    return post("/api/has/open", {"token": TOKEN, "slug": slug})


def submit(slug, flag):
    return post("/api/has/submit", {"token": TOKEN, "flag": flag, "slug": slug})


class Conn:
    def __init__(self, first_line):
        self.s = socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=20)
        self.s.sendall((first_line + "\n").encode())
        self.s.settimeout(60)
        self.f = self.s.makefile("rb")

    def line(self, timeout=60):
        self.s.settimeout(timeout)
        raw = self.f.readline()
        if not raw:
            raise EOFError("connection closed")
        return raw.decode("utf-8", "replace").rstrip("\r\n")

    def send(self, text):
        self.s.sendall(text.encode())

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass
        try:
            self.s.close()
        except Exception:
            pass


def http_get_local(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
        return r.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- basic-handoff
def solve_basic_handoff():
    info = open_challenge("basic-handoff")
    check("basic-handoff 开题可连", info.get("deployed") and info.get("kind") == "nc", info.get("connect_command"))
    conn = Conn(info["first_line"])
    try:
        url = ""
        deadline = time.time() + 15
        while time.time() < deadline:
            line = conn.line(10)
            m = re.search(r"http://[A-Za-z0-9.\-]+:(\d+)/", line)
            if m:
                url = line.strip()
                port = int(m.group(1))
                break
        check("basic-handoff 返回 http 落地页地址", bool(url), url)
        if not url:
            return None
        check("basic-handoff 端口在放行段 17250-17299", 17250 <= port <= 17299, port)
        index = http_get_local(port, "/")
        check("basic-handoff index.html 指向 flag.html", "flag.html" in index and "This is the way" in index)
        flag_page = http_get_local(port, "/flag.html")
        flag = flag_page.strip()
        check("basic-handoff flag.html 返回 SATCTF flag", flag.startswith("SATCTF{") and flag.endswith("}"), flag)
        res = submit("basic-handoff", flag)
        check("basic-handoff 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        conn.close()


# ---------------------------------------------------------------- verizon
def solve_verizon():
    info = open_challenge("verizon")
    check("verizon 开题可连", info.get("deployed") and info.get("kind") == "nc", info.get("connect_command"))
    xtce = get_bytes(info["attachment"]).decode("utf-8", "replace")
    check("verizon 附件 telemetry.xtce 可下载", "SpaceSystem" in xtce or "TelemetryMetaData" in xtce, len(xtce))
    check("verizon 附件含 APID 102 定义", "102" in xtce and "XTCE" in xtce.upper())

    s = socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=20)
    s.sendall((info["first_line"] + "\n").encode())
    s.settimeout(5)
    buf = b""
    flag = None
    deadline = time.time() + 40
    apids = []
    while time.time() < deadline and flag is None:
        try:
            data = s.recv(4096)
        except socket.timeout:
            continue
        if not data:
            break
        buf += data
        while len(buf) >= 6:
            n = int.from_bytes(buf[:6], "big")
            apid = (n >> 32) & 0x7FF
            dl = n & 0xFFFF
            total = 6 + dl + 1
            if len(buf) < total:
                break
            payload = buf[6:total]
            buf = buf[total:]
            apids.append(apid)
            if apid == 102:
                m = int.from_bytes(payload, "big")
                nb = len(payload) * 8
                out = ""
                for k in range(nb // 7):
                    shift = nb - (k + 1) * 7
                    c = (m >> shift) & 0x7F
                    if c == 0:
                        continue
                    out += chr(c)
                    if c == ord("}"):
                        break
                flag = out
                break
    s.close()
    check("verizon 遥测流持续输出 CCSDS 包", len(apids) >= 3, apids[:12])
    check("verizon 解出 SATCTF flag", bool(flag and flag.startswith("SATCTF{")), flag)
    if flag:
        check("verizon 错误 flag 被拒", submit("verizon", "SATCTF{definitely_wrong}").get("ok") is False)
        res = submit("verizon", flag)
        check("verizon 提交 flag 判分通过", res.get("ok") is True, res)
    return flag


# ---------------------------------------------------------------- spacebook
def solve_spacebook():
    info = open_challenge("spacebook")
    check("spacebook 开题可连", info.get("deployed") and info.get("kind") == "nc", info.get("connect_command"))
    catalog_raw = get_bytes(info["attachment"], timeout=120).decode("utf-8", "replace")
    catalog = []
    for ln in catalog_raw.splitlines():
        ln = ln.strip()
        if ln:
            catalog.append(list(map(float, ln.split(","))))
    check("spacebook 附件星表约 2500 颗星", len(catalog) == 2500, len(catalog))
    check("spacebook 星表每行四元组 (x,y,z,mag)", all(len(r) == 4 for r in catalog[:50]))

    conn = Conn(info["first_line"])
    flag = None
    try:
        for trial in range(5):
            rows = []
            while True:
                line = conn.line(180)
                if not line.strip():
                    break
                rows.append(list(map(float, line.split(","))))
            prompt = conn.line(10)
            check(f"spacebook 第{trial + 1}轮题面含星向量与提交提示",
                  len(rows) >= 5 and "Index Guesses" in prompt, f"rows={len(rows)}")
            mags = [c[3] for c in catalog]
            guesses = []
            for row in rows:
                m = row[3]
                cands = [i for i, cm in enumerate(mags) if abs(cm - m) < 2e-5]
                if len(cands) == 1 and cands[0] not in guesses:
                    guesses.append(cands[0])
            check(f"spacebook 第{trial + 1}轮按星等唯一匹配到 >=5 颗星", len(guesses) >= 5, len(guesses))
            conn.send(",".join(map(str, guesses)) + "\n")
            while True:
                resp = conn.line(60)
                if "Left..." in resp:
                    left = int(resp.split()[0])
                    if left == 0:
                        flag = conn.line(10).strip()
                    break
                if "More stars" in resp or "Too many" in resp or "Not enough" in resp or "duplicates" in resp:
                    raise RuntimeError("spacebook rejected guesses: " + resp)
            if left == 0:
                break
        check("spacebook 五轮通过并拿到 flag", bool(flag and flag.startswith("SATCTF{")), flag)
        if flag:
            res = submit("spacebook", flag)
            check("spacebook 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        conn.close()


# ---------------------------------------------------------------- centroids
def solve_centroids():
    info = open_challenge("centroids")
    check("centroids 开题可连", info.get("deployed") and info.get("kind") == "nc", info.get("connect_command"))
    sys.path.insert(0, str(ROOT / "targets" / "has-2020" / "centroids" / "solver"))
    import solve as csolve  # 官方 solver 的过滤/连通域/质心函数

    conn = Conn(info["first_line"])
    flag = None
    try:
        for trial in range(5):
            rows = []
            while True:
                line = conn.line(60)
                if not line.strip():
                    break
                rows.append([float(x) for x in line.split(",")])
            # 随后是两行作答提示
            p1 = conn.line(10)
            p2 = conn.line(10)
            check(f"centroids 第{trial + 1}轮图像 128x128",
                  len(rows) == 128 and len(rows[0]) == 128 and "answers" in p1.lower(),
                  f"{len(rows)}x{len(rows[0]) if rows else 0}")
            image = np.array(rows, dtype="float64")
            F = csolve.filterImage2(image)
            blocks = csolve.calcBlocks(F)
            cents = csolve.calcCents(F, blocks)
            payload = "".join("%d, %d\n" % (round(c[0]), round(c[1])) for c in cents) + "\n"
            conn.send(payload)
            while True:
                resp = conn.line(60)
                if "Left..." in resp:
                    left = int(resp.split()[0])
                    if left == 0:
                        flag = conn.line(10).strip()
                    break
                if "Failed" in resp or "Short Count" in resp or "Too many" in resp:
                    raise RuntimeError("centroids rejected: " + resp)
            if left == 0:
                break
        check("centroids 五轮通过并拿到 flag", bool(flag and flag.startswith("SATCTF{")), flag)
        if flag:
            res = submit("centroids", flag)
            check("centroids 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        conn.close()


# ---------------------------------------------------------------- jackson
def solve_jackson():
    from skyfield.api import load

    info = open_challenge("jackson")
    check("jackson 开题可连", info.get("deployed") and info.get("kind") == "nc", info.get("connect_command"))
    tle_raw = get_bytes(info["attachment"]).decode("utf-8", "replace")
    check("jackson 附件 stations.txt 为 TLE 列表", "1 " in tle_raw and "2 " in tle_raw, len(tle_raw))
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".txt")
    tmp.write(tle_raw.encode())
    tmp.close()
    sats = load.tle_file(tmp.name)
    check("jackson TLE 可解析出卫星", len(sats) > 50, len(sats))
    ts = load.timescale(builtin=True)

    conn = Conn(info["first_line"])
    flag = None
    try:
        line1 = conn.line(30)
        m = re.search(r"\((2020), (3), (18), (\d+), (\d+), (\d+)\.0\)", line1)
        check("jackson 首行给出观测时刻", bool(m), line1)
        line2 = conn.line(10)
        m2 = re.search(r"\[([-0-9.eE]+), ([-0-9.eE]+), ([-0-9.eE]+)\]", line2)
        check("jackson 给出地心坐标", bool(m2), line2)
        h, mi, se = int(m.group(4)), int(m.group(5)), int(m.group(6))
        target = np.array([float(m2.group(1)), float(m2.group(2)), float(m2.group(3))])
        t0 = ts.utc(2020, 3, 18, h, mi, se)
        target_sat = None
        for sat in sats:
            p = np.array(sat.at(t0).position.km)
            if np.linalg.norm(p - target) < 5.0:
                target_sat = sat
                break
        check("jackson 由 TLE 反查到目标卫星", target_sat is not None, str(target_sat))
        if target_sat is None:
            return None
        idx = {"X": 0, "Y": 1, "Z": 2}
        asked = 0
        while True:
            line = conn.line(120)
            s = line.strip()
            if s.startswith("SATCTF{"):
                flag = s
                break
            for axis in "XYZ":
                if f"What is the {axis} coordinate at the time of:" in line:
                    mt = re.search(r"\((2020), (3), (18), (\d+), (\d+), (\d+)\.0\)", line)
                    if mt:
                        tq = ts.utc(2020, 3, 18, int(mt.group(4)), int(mt.group(5)), int(mt.group(6)))
                        coord = float(target_sat.at(tq).position.km[idx[axis]])
                        conn.send(f"{coord}\n")
                        asked += 1
                    break
            if "incorrect" in line or "Please try again" in line:
                raise RuntimeError("jackson rejected coordinate: " + line)
        check("jackson 正确回答 3 个时刻坐标", asked >= 9, asked)
        check("jackson 拿到 flag", bool(flag and flag.startswith("SATCTF{")), flag)
        if flag:
            res = submit("jackson", flag)
            check("jackson 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        conn.close()
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


def main():
    global TOKEN
    if not TOKEN:
        name = "has5" + time.strftime("%H%M%S")
        r = post("/api/register", {"name": name, "password": "test1234"})
        if "_status" in r:
            print("register failed", r)
            return 1
        TOKEN = r["token"]
        print("registered", name, r.get("id"))
    check("base 服务健康", urllib.request.urlopen(BASE + "/api/health", timeout=5).status == 200)
    for fn in (solve_basic_handoff, solve_verizon, solve_spacebook, solve_centroids, solve_jackson):
        print("\n---", fn.__name__[6:], flush=True)
        try:
            fn()
        except Exception as e:
            check(fn.__name__ + " 无异常", False, repr(e))
    print(f"\n=== {passed} passed, {failed} failed ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
