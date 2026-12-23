"""Hack-a-Sat 2020 再部署 5 题端到端验证 + 独立端口校验。

覆盖：myspace(17213) / filter(17214) / beckley(17215) / modem(17216) /
major_tom(仅附件)。
同时校验 /api/has/open 返回的 port / connect_command 每题独立（不再全是 17200）。

用法：
  HAS_TOKEN=<team token> .venv/bin/python tests/has_play10_verify.py [base_url]
"""
import hashlib
import json
import os
import re
import socket
import sys
import tarfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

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


def get_bytes(path, timeout=120):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return r.read()


def open_ch(slug):
    return post("/api/has/open", {"token": TOKEN, "slug": slug})


def submit(slug, flag):
    return post("/api/has/submit", {"token": TOKEN, "flag": flag, "slug": slug})


class Conn:
    def __init__(self, port, timeout=20):
        self.s = socket.create_connection((HOST, port), timeout=timeout)
        self.s.sendall((f"TEAM {TOKEN}\n").encode())
        self.buf = b""
        self.flag = None

    def send(self, text):
        self.s.sendall(text.encode() if isinstance(text, str) else text)

    def _pump(self, timeout=1.0):
        self.s.settimeout(timeout)
        try:
            d = self.s.recv(65536)
            if d:
                self.buf += d
            return d
        except socket.timeout:
            return b""

    def wait(self, needle, timeout=30.0):
        needle_b = needle.encode() if isinstance(needle, str) else needle
        end = time.time() + timeout
        while needle_b not in self.buf:
            if time.time() > end:
                raise TimeoutError(f"wait {needle!r} buf={self.buf[-200:]!r}")
            self._pump(0.5)
        return self.buf

    def read_line(self, timeout=30.0):
        end = time.time() + timeout
        while b"\n" not in self.buf:
            if time.time() > end:
                raise TimeoutError("line timeout")
            self._pump(0.5)
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode("utf-8", "replace").rstrip("\r")

    def wait_flag(self, timeout=90.0):
        end = time.time() + timeout
        while time.time() < end:
            m = re.search(rb"SATCTF\{[^}\r\n]+\}", self.buf)
            if m:
                return m.group(0).decode()
            self._pump(0.5)
        return None

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


def test_ports():
    expected = {
        "antenna": 17200, "attitude": 17202, "basic-service": 17203, "basic-handoff": 17204,
        "verizon": 17205, "spacebook": 17206, "centroids": 17207, "jackson": 17208,
        "goose": 17209, "mission": 17210, "bus": 17211, "tweet": 17212,
        "myspace": 17213, "filter": 17214, "beckley": 17215, "modem": 17216,
    }
    infos = {}
    for slug, port in expected.items():
        info = open_ch(slug)
        infos[slug] = info
        ok = info.get("port") == port and f" {port}" in info.get("connect_command", "") and info.get("first_line") == f"TEAM {TOKEN}"
        check(f"独立端口 {slug} -> {port}", ok, {k: info.get(k) for k in ("port", "connect_command", "first_line")})
    file_infos = {s: open_ch(s) for s in ("basic-file", "phasor", "phasor2", "major_tom")}
    check("仅附件题不带端口", all(i.get("port") is None and i.get("kind") == "file" for i in file_infos.values()))
    return infos


def test_myspace(port):
    info = open_ch("myspace")
    check("myspace 有附件", "slug=myspace" in info.get("attachment", ""))
    blob = get_bytes(info["attachment"])
    stars = []
    for line in blob.decode().splitlines():
        line = line.strip()
        if line:
            stars.append([float(x) for x in line.split(",")])
    check("myspace 星表 2500 颗", len(stars) == 2500, len(stars))
    sys.path.insert(0, str(HAS_DIR / "myspace" / "solver"))
    sys.path.insert(0, str(HAS_DIR / "myspace" / "challenge"))
    import starSolve  # noqa: E402
    arr = np.array(stars, dtype="float64")
    tri, idx = starSolve.genCatalog(arr)
    c = Conn(port, timeout=30)
    c.wait(b"Index Guesses")
    trials = 0
    flag = None
    end = time.time() + 150
    while time.time() < end and not flag and trials < 5:
        # 解析当前一轮的视场向量（从 buf 开头到空行）
        while b"\n\n" not in c.buf and b"\r\n\r\n" not in c.buf:
            if not c._pump(0.5):
                break
        text = c.buf.decode("utf-8", "replace")
        # 找到 "Index Guesses" 之前的视场向量
        m_prompt = re.search(r"Index Guesses \(Comma Delimited\):\s*\n", text)
        if not m_prompt:
            if time.time() > end:
                break
            continue
        head = text[:m_prompt.start()]
        c.buf = text[m_prompt.end():].encode("utf-8", "replace")
        view = []
        for line in head.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                vals = [float(x) for x in line.split(",")]
            except ValueError:
                continue
            if len(vals) == 4:
                view.append(vals)
        if not view:
            check("myspace 轮次解析", False, head[-120:])
            break
        try:
            guess = starSolve.makeGuess(tri, idx, np.array(view, dtype="float64"))
        except Exception as e:
            check("myspace 匹配计算", False, repr(e))
            break
        c.send(",".join(map(str, guess)) + "\n")
        # 等响应行：可能是 "N Left..." 或 flag
        line = ""
        try:
            line = c.read_line(timeout=60)
        except Exception:
            pass
        if "Left" in line:
            trials += 1
            continue
        # 可能直接输出了 flag
        flag = c.wait_flag(timeout=10)
        if not flag:
            line2 = c.read_line(timeout=20)
            m = re.search(r"SATCTF\{[^}]+\}", line + line2)
            if m:
                flag = m.group(0)
            trials += 1
    if not flag:
        flag = c.wait_flag(timeout=5)
    c.close()
    check("myspace 拿到 flag", bool(flag), flag)
    res = submit("myspace", flag or "X")
    check("myspace 判分通过", res.get("ok") is True, res)


def test_major_tom():
    info = open_ch("major_tom")
    check("major_tom 附件是 wav", info.get("attach_name") == "challenge.wav" and "slug=major_tom" in info.get("attachment", ""))
    blob = get_bytes(info["attachment"])
    check("major_tom wav 头", blob[:4] == b"RIFF" and blob[8:12] == b"WAVE", blob[:12])
    import io
    with wave.open(io.BytesIO(blob), "rb") as w:
        nch, sr, sw, n = w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    check("major_tom 参数 32k/双声道/16bit", (nch, sr, sw) == (2, 32000, 2), (nch, sr, sw))
    a = np.frombuffer(raw, dtype="<i2").astype(float) / 32768.0
    a = a.reshape(-1, 2)
    y = a[:, 0] + 1j * a[:, 1]
    sys.path.insert(0, str(HAS_DIR / "major_tom"))
    sys.path.insert(0, str(HAS_DIR / "major_tom" / "generator"))
    sys.path.insert(0, str(HAS_DIR / "major_tom" / "generator" / "utils"))
    sys.path.insert(0, str(HAS_DIR / "major_tom" / "generator" / "utils" / "ccsds"))
    import gen_wav  # noqa: E402
    from ccsds.model.TCChannelCoding import CLTUDecoder  # noqa: E402
    from ccsds.model.TCDataLinkPacket import TCDataLinkProtocolDecoder  # noqa: E402
    from ccsds.model.SpacePacket import SpacePacketProtocolDecoder  # noqa: E402
    h = gen_wav.rrc_taps(8, 0.35, 11)
    mf = np.convolve(y, h)
    inv = np.array([0, 1, 3, 2])
    delay = (len(h) - 1) // 2
    flag = None
    for off in range(0, 8):
        if flag:
            break
        s = mf[delay + off::8]
        ang = np.angle(s) % (2 * np.pi)
        sym = np.round((ang - np.pi / 4) / (np.pi / 2)).astype(int) % 4
        prev = 0
        dib = []
        for p in sym:
            delta = (int(p) - prev) % 4
            prev = int(p)
            d = int(inv[delta])
            dib.extend([d // 2, d % 2])
        arr = np.array(dib, dtype=np.uint8)
        for bitoff in range(8):
            by = np.packbits(arr[bitoff:]).tobytes()
            pos = by.find(b"\xde\xad")
            if pos < 0:
                continue
            try:
                frames = CLTUDecoder(start_sequence=b"\xde\xad", tail_sequence=b"\xbe\xef").decode_to_tc_datalink_packets(by[pos:])
                spp = TCDataLinkProtocolDecoder(spacecraft_id=80, virtual_channel_id=33, map_id=20).decode_to_spp_packets(frames)
                res = SpacePacketProtocolDecoder(apid=1337).decode(spp)
                m = re.search(rb"SATCTF\{[^}]+\}", res)
                if m:
                    flag = m.group(0).decode()
                    break
            except Exception:
                pass
    check("major_tom 解调并解 CCSDS 拿到 flag", bool(flag), flag)
    res = submit("major_tom", flag or "X")
    check("major_tom 判分通过", res.get("ok") is True, res)


def test_filter(port):
    from pyquaternion import Quaternion as Q
    c = Conn(port, timeout=30)
    t = 0.0
    flag = None
    end = time.time() + 100
    while time.time() < end and not flag:
        try:
            line = c.read_line(timeout=15)
        except Exception:
            break
        m = re.search(r"SATCTF\{[^}]+\}", line)
        if m:
            flag = m.group(0)
            break
        if "Error" in line:
            check("filter 意外失败", False, line)
            break
        fl = re.findall(r"[-+]?\d*\.\d+(?:[eE][-+]?\d+)?|[-+]?\d+", line)
        if len(fl) >= 4:
            qa = Q(*map(float, fl[:4]))
            a = min(np.pi, 1.0 * np.pi / 180 * t)
            qr = Q(0, 0, -a, 0)
            out = ",".join(map(str, list(Q.exp(qr / 2) * qa)))
            c.send(out + "\n")
            t += 0.05
    c.close()
    check("filter 拿到 flag", bool(flag), flag)
    res = submit("filter", flag or "X")
    check("filter 判分通过", res.get("ok") is True, res)


def test_beckley(port):
    info = open_ch("beckley")
    seed = info.get("seed", "")
    sys.path.insert(0, str(HAS_DIR / "beckley"))
    os.environ["SEED"] = seed
    import importlib
    import challenge as bk
    importlib.reload(bk)
    (_, _, _, _, mi, se), hd, tl = bk.expected_angles(seed)
    c = Conn(port, timeout=30)
    c.wait("heading,tilt", timeout=20)
    c.send(f"{hd:.6f},{tl:.6f}\n")
    flag = c.wait_flag(timeout=15)
    c.close()
    check("beckley 计算 heading/tilt 拿到 flag", bool(flag), f"21:{mi:02d}:{se:02d} hd={hd:.2f} tl={tl:.2f}")
    # 错误输入必须拒绝
    c2 = Conn(port, timeout=30)
    c2.wait("heading,tilt", timeout=20)
    c2.send("1.0,1.0\n")
    c2.wait("Keep Looking", timeout=15)
    check("beckley 错误角度被拒", b"SATCTF{" not in c2.buf)
    c2.close()
    res = submit("beckley", flag or "X")
    check("beckley 判分通过", res.get("ok") is True, res)


def test_modem(port):
    from Crypto.Cipher import DES
    from Crypto.Hash import MD4
    info = open_ch("modem")
    check("modem 有附件", "slug=modem" in info.get("attachment", ""))
    blob = get_bytes(info["attachment"])
    tf = tarfile.open(fileobj=__import__("io").BytesIO(blob), mode="r:gz")
    names = tf.getnames()
    my_note = tf.extractfile("my_note.txt").read().decode()
    rec = tf.extractfile("recording.txt").read().decode()
    check("modem 附件两文件", set(names) == {"my_note.txt", "recording.txt"}, names)
    m = re.search(r"Phone #:\s*([0-9\-]+)", my_note)
    my_number = re.sub(r"\D", "", m.group(1)) if m else ""
    sol_number = re.search(r"Dialed number[^:]*:\s*(\d+)", rec).group(1)
    sol_user = re.search(r"Login username:\s*(\S+)", rec).group(1)
    ch = bytes.fromhex(re.search(r"challenge[^:]*:\s*([0-9a-f]+)", rec).group(1))
    resp = re.search(r"response[^:]*:\s*([0-9a-f]+)", rec).group(1)

    def ntlmv1(pw, chal):
        nt = MD4.new(pw.encode("utf-16-le")).digest() + b"\x00" * 5
        out = b""
        for i in range(3):
            k7 = nt[i * 7:(i + 1) * 7]
            bits = "".join(f"{b:08b}" for b in k7)
            kb = bytearray()
            for j in range(8):
                byte = int(bits[j * 7:(j + 1) * 7], 2) << 1
                if bin(byte).count("1") % 2 == 0:
                    byte |= 1
                kb.append(byte)
            out += DES.new(bytes(kb), DES.MODE_ECB).encrypt(chal)
        return out.hex()

    pw = None
    for i in range(10000):
        g = f"{i:04d}"
        if ntlmv1(g, ch) == resp:
            pw = g
            break
    check("modem 离线爆破出 4 位密码", pw is not None, pw)

    c = Conn(port, timeout=30)
    c.wait("Connected to /dev/ttyACM0", timeout=20)
    c.send(f"ATD{my_number}\n")
    c.wait("Username: ", timeout=25)
    c.send("hax\n")
    c.wait("Password: ", timeout=15)
    c.send("hunter2\n")
    c.wait("fakesh-4.4$ ", timeout=15)
    c.send("ping -p 2B2B2B415448300D 93.184.216.34\n")
    # 等第二次提示（ping 超时模拟 2s）
    t0 = len(c.buf)
    end = time.time() + 20
    while time.time() < end:
        idx = c.buf.find(b"fakesh-4.4$ ", t0 + 1)
        if idx > 0 and c.buf.count(b"fakesh-4.4$ ") >= 2:
            break
        c._pump(0.5)
    c.send("exit\n")
    c.wait("NO CARRIER", timeout=15)
    c.buf = b""
    c.send(f"ATD{sol_number}\n")
    c.wait("Username: ", timeout=45)
    c.send(sol_user[: -4] if False else sol_user + "\n")
    c.wait("Password: ", timeout=15)
    c.send(pw + "\n")
    c.wait("satnet> ", timeout=20)
    c.send("flag\n")
    flag = c.wait_flag(timeout=20)
    c.close()
    check("modem 拿 flag", bool(flag), flag)
    res = submit("modem", flag or "X")
    check("modem 判分通过", res.get("ok") is True, res)


def main():
    if not TOKEN:
        print("HAS_TOKEN required", file=sys.stderr)
        return 2
    infos = test_ports()
    if infos.get("myspace", {}).get("seed"):
        test_myspace(17213)
        test_filter(17214)
        test_beckley(17215)
        test_modem(17216)
        test_major_tom()
    print(f"\n=== {passed} passed, {failed} failed ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
