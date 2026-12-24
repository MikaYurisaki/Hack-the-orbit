"""Hack-a-Sat 2020 剩余 7 题部署验证（rbs_m2 / apollo_gcm / monroe / nena /
spacerace / spacedb / vaxthesat）。

对已上线题目做端到端：POST /api/has/open → 下载附件（如有）→ 调用对应
solve_ref.py 走题目正常攻击路径拿 flag → 提交正确/错误 flag → 查询 status。
对尚未上线题目如实记为 BLOCKED（不计 PASS）。

建议在服务器仓库目录运行（需要 skyfield/numpy 与本地 docker 镜像）：
  HAS_TOKEN=<测试队 token> .venv/bin/python tests/has_play12_verify.py [base_url]
可选环境变量：
  HAS_BRIDGE_HOST  连 nc 的主机（默认 127.0.0.1）
  HAS_TOKEN        固定测试队 token
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("HAS_BASE", "http://127.0.0.1:18080")).rstrip("/")
TOKEN = os.getenv("HAS_TOKEN", "")
HOST = os.getenv("HAS_BRIDGE_HOST", "127.0.0.1")
ROOT = Path(__file__).resolve().parent.parent
HAS_DIR = ROOT / "targets" / "has-2020"

passed = failed = blocked = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""), flush=True)


def blocked_item(slug, reason):
    global blocked
    blocked += 1
    print(f"BLOCKED {slug} :: {reason}", flush=True)


def post(path, body, timeout=180):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=timeout))
    except urllib.error.HTTPError as e:
        return {"_status": e.code, "_body": e.read().decode("utf-8", "replace")}


def open_ch(slug):
    return post("/api/has/open", {"token": TOKEN, "slug": slug})


def submit(slug, flag):
    return post("/api/has/submit", {"token": TOKEN, "flag": flag, "slug": slug})


def status(slug):
    q = urllib.parse.urlencode({"token": TOKEN, "slug": slug})
    return json.load(urllib.request.urlopen(BASE + "/api/has/status?" + q, timeout=30))


def fetch(path, timeout=240):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return r.status, dict(r.headers), r.read()


def run_solve(script: Path, args, timeout=280):
    env = dict(os.environ)
    r = subprocess.run([sys.executable, str(script)] + args, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    m = re.search(r"SATCTF\{[0-9a-f]{20}\}", r.stdout or "")
    return r.returncode, (m.group(0) if m else ""), (r.stdout or "")[-300:] + "\n" + (r.stderr or "")[-300:]


def verify_submit(slug, flag):
    if not flag:
        check(f"{slug} 拿到 flag", False, "solve_ref 未输出 SATCTF{...}")
        return
    check(f"{slug} 拿到 flag 且格式正确", bool(re.fullmatch(r"SATCTF\{[0-9a-f]{20}\}", flag)))
    good = submit(slug, flag)
    check(f"{slug} 正确 flag 判分", good.get("ok") is True and good.get("solved") is True, good)
    bad = submit(slug, "SATCTF{00000000000000000000}")
    check(f"{slug} 错误 flag 判分", bad.get("ok") is False, bad)
    st = status(slug)
    check(f"{slug} status 已解", st.get("opened") is True and st.get("solved") is True, st)


def test_rbs_m2():
    slug = "rbs_m2"
    info = open_ch(slug)
    check("rbs_m2 开题 200/deployed", info.get("deployed") is True and info.get("_status") is None, info.get("error"))
    check("rbs_m2 nc 17233", info.get("kind") == "nc" and info.get("port") == 17233
          and info.get("first_line") == f"TEAM {TOKEN}", {k: info.get(k) for k in ("kind", "port", "connect_command")})
    check("rbs_m2 附件名", info.get("attach_name") == "rbs_m2_signals.zip" and "slug=rbs_m2" in info.get("attachment", ""))
    st, hdr, blob = fetch(info["attachment"])
    check("rbs_m2 附件下载 200 且为 zip", st == 200 and blob[:2] == b"PK" and len(blob) > 100000,
          f"{len(blob)} bytes {hdr.get('content-disposition')}")
    okzip = False
    sizes = []
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
            tf.write(blob)
            zp = tf.name
        with zipfile.ZipFile(zp) as zf:
            infos = zf.infolist()
            sizes = [(i.filename, i.file_size) for i in infos]
            okzip = [i.filename for i in infos] == ["signal_0.bin", "signal_1.bin", "signal_2.bin"] \
                and all(i.file_size == 98304000 for i in infos) and zf.testzip() is None
        os.unlink(zp)
    except Exception as e:
        check("rbs_m2 zip 结构", False, repr(e))
    check("rbs_m2 zip 含三路 120s 采样", okzip, sizes)
    rc, flag, out = run_solve(HAS_DIR / slug / "solve_ref.py",
                              ["--host", HOST, "--port", str(info["port"]), "--token", TOKEN, "--seed", str(info["seed"])])
    check("rbs_m2 solve_ref 走通三卫星名提交", rc == 0, out)
    verify_submit(slug, flag)


def test_apollo_gcm():
    slug = "apollo_gcm"
    info = open_ch(slug)
    check("apollo_gcm 开题 200/deployed", info.get("deployed") is True and info.get("_status") is None, info.get("error"))
    check("apollo_gcm 实际形态 nc 17234 无附件", info.get("kind") == "nc" and info.get("port") == 17234
          and info.get("attach_name") == "" and info.get("first_line") == f"TEAM {TOKEN}",
          {k: info.get(k) for k in ("kind", "port", "attach_name")})
    rc, flag, out = run_solve(HAS_DIR / slug / "solve_ref.py",
                              ["--host", HOST, "--port", str(info["port"]), "--token", TOKEN])
    check("apollo_gcm solve_ref DSKY 读出 PI 并作答", rc == 0, out)
    verify_submit(slug, flag)


def test_monroe():
    slug = "monroe"
    info = open_ch(slug)
    check("monroe 开题 200/deployed", info.get("deployed") is True and info.get("_status") is None, info.get("error"))
    check("monroe nc 17235 + cosmos 附件", info.get("kind") == "nc" and info.get("port") == 17235
          and info.get("attach_name") == "cosmos.tar.gz", {k: info.get(k) for k in ("kind", "port", "attach_name")})
    st, hdr, blob = fetch(info["attachment"])
    # 官方静态文件名为 cosmos.tar.gz，实际是 POSIX tar（文件头 257 字节处为 ustar）
    check("monroe 附件下载 200 且 tar 大小正确", st == 200 and blob[257:262] == b"ustar" and len(blob) == 24176640,
          f"{len(blob)} bytes {hdr.get('content-disposition')}")
    rc, flag, out = run_solve(HAS_DIR / slug / "solve_ref.py",
                              ["--host", HOST, "--port", str(info["port"]), "--token", TOKEN])
    check("monroe solve_ref EnableTlm+调度取遥测 flag", rc == 0, out)
    verify_submit(slug, flag)


def test_nena():
    slug = "nena"
    info = open_ch(slug)
    check("nena 开题 200/deployed", info.get("deployed") is True and info.get("_status") is None, info.get("error"))
    check("nena 纯附件 kind=file 无端口", info.get("kind") == "file" and "port" not in info
          and info.get("attach_name") == "challenge.wav", {k: info.get(k) for k in ("kind", "attach_name", "first_line")})
    st, hdr, blob = fetch(info["attachment"])
    check("nena challenge.wav 下载 200/RIFF/大小合理", st == 200 and blob[:4] == b"RIFF" and len(blob) > 1000000,
          f"{len(blob)} bytes {hdr.get('content-disposition')}")
    fd, path = tempfile.mkstemp(suffix="_challenge.wav")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        rc, flag, out = run_solve(HAS_DIR / slug / "solve_ref.py", ["--wav", path], timeout=240)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    check("nena solve_ref 解调+DQPSK+CCSDS 恢复 TLE 藏 flag", rc == 0, out)
    verify_submit(slug, flag)


def test_not_deployed(slug, reason):
    info = open_ch(slug)
    if info.get("deployed") is True:
        blocked_item(slug, f"已开题但本期未提供端到端 solve_ref：{reason}")
    else:
        blocked_item(slug, f"{reason}；open={info.get('_status')} {info.get('error', '')}")


def main():
    global passed, failed
    if not TOKEN:
        print("需要环境变量 HAS_TOKEN（固定测试队 token）", file=sys.stderr)
        return 2
    for fn in (test_rbs_m2, test_apollo_gcm, test_monroe, test_nena):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            check(f"{fn.__name__} 异常", False, repr(e))
    test_not_deployed("spacerace", "镜像尚在构建/未完成端到端验证")
    test_not_deployed("spacedb", "官方为常驻 HTTP + 多 KubOS 微服务，非单连接 nc 形态，待验收方决策入口方案")
    test_not_deployed("vaxthesat", "官方依赖 SIMH VAX + OpenBSD 镜像资产与 vde 虚拟网络，本轮未完成")
    print(f"\n=== {passed} passed, {failed} failed, {blocked} blocked ===", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    import urllib.parse  # noqa: F401
    sys.exit(main())
