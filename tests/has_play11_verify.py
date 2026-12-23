"""chagford(Monkey in the Middle) 端到端验证：独立端口 17218 + capture.pcap + 真解 flag + 判分。

用法：
  HAS_TOKEN=<team token> .venv/bin/python tests/has_play11_verify.py [base_url]
"""
import json
import os
import socket
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("HAS_BASE", "http://127.0.0.1:18080")).rstrip("/")
TOKEN = os.getenv("HAS_TOKEN", "")
HOST = os.getenv("HAS_BRIDGE_HOST", "127.0.0.1")
ROOT = Path(__file__).resolve().parent.parent
HAS_DIR = ROOT / "targets" / "has-2020"

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""), flush=True)


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e:
        return {"_status": e.code, "_body": e.read().decode("utf-8", "replace")}


def open_ch(slug):
    return post("/api/has/open", {"token": TOKEN, "slug": slug})


def main():
    sys.path.insert(0, str(HAS_DIR / "chagford"))
    import solve_ref  # noqa: E402

    info = open_ch("chagford")
    check("chagford 独立端口 17218", info.get("port") == 17218 and info.get("port") not in (17200,),
          {k: info.get(k) for k in ("port", "connect_command", "first_line", "attach_name")})
    check("chagford 首行只需 TEAM <token>", info.get("first_line") == f"TEAM {TOKEN}")
    check("chagford 附件 capture.pcap", info.get("attach_name") == "capture.pcap"
          and "slug=chagford" in info.get("attachment", ""))

    with urllib.request.urlopen(BASE + info["attachment"], timeout=120) as r:
        blob = r.read()
    check("capture.pcap 头与大小", blob[:4] == b"\xd4\xc3\xb2\xa1" or blob[:4] == b"\xa1\xb2\xc3\xd4",
          f"{len(blob)} bytes")
    tmp = Path(tempfile.mkdtemp(prefix="chag_verify_")) / "capture.pcap"
    tmp.write_bytes(blob)
    pkts = solve_ref.read_pcap_payloads(str(tmp))
    check("capture.pcap 含发往 8008 的命令流", sum(1 for _, d, _ in pkts if d == 8008) >= 7, len(pkts))

    flag = solve_ref.solve(HOST, 17218, TOKEN, str(tmp))
    check("chagford 真解拿到 flag", bool(flag) and flag.startswith("SATCTF{"), flag)
    res = post("/api/has/submit", {"token": TOKEN, "slug": "chagford", "flag": flag or "X"})
    check("chagford 判分通过", res.get("ok") is True, res)
    bad = post("/api/has/submit", {"token": TOKEN, "slug": "chagford", "flag": "SATCTF{wrong}"})
    check("chagford 错误 flag 被拒", bad.get("ok") is False, bad)

    # 入口 banner 对齐官方 ticket-taker：先给一行再收 ticket
    s = socket.create_connection((HOST, 17218), timeout=10)
    s.settimeout(10)
    banner = s.recv(200)
    check("chagford 入口 banner", b"Ticket please:" in banner, banner)
    s.close()

    # rogue 基础校验：独立端口 17219 + 90MB 附件；完整互相关解题耗时长，按需开启
    rinfo = open_ch("rogue")
    check("rogue 独立端口 17219", rinfo.get("port") == 17219 and rinfo.get("attach_name") == "rogue.zip",
          {k: rinfo.get(k) for k in ("port", "connect_command", "attach_name")})
    if os.getenv("ROGUE_FULL") == "1":
        import subprocess
        zb = Path(tempfile.mkdtemp(prefix="rogue_verify_"))
        with urllib.request.urlopen(BASE + rinfo["attachment"], timeout=300) as r:
            (zb / "rogue.zip").write_bytes(r.read())
        check("rogue 附件大小约 90MB", (zb / "rogue.zip").stat().st_size > 80_000_000, (zb / "rogue.zip").stat().st_size)
        out = subprocess.run([sys.executable, str(HAS_DIR / "rogue" / "solve_ref.py"),
                              "--host", HOST, "--port", "17219", "--token", TOKEN,
                              "--dir", str(zb / "extract"), "--zip", str(zb / "rogue.zip"),
                              "--rx-wav", str(HAS_DIR / "rogue" / "solver_tool" / "rx_wav")],
                             capture_output=True, text=True, timeout=900)
        m = __import__("re").search(r"SATCTF\{[0-9a-f]+\}", out.stdout)
        rflag = m.group(0) if m else None
        check("rogue 互相关定位拿到 flag", bool(rflag), rflag or out.stdout[-200:])
        if rflag:
            rres = post("/api/has/submit", {"token": TOKEN, "slug": "rogue", "flag": rflag})
            check("rogue 判分通过", rres.get("ok") is True, rres)

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
