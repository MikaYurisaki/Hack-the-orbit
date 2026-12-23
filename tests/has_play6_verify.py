"""Hack-a-Sat 2020 再部署 6 题端到端验证。

覆盖：goose / mission / bus / tweet / phasor / phasor2。
流程：POST /api/has/open 开题 -> 下载附件 / 经 17200 bridge 首行 TEAM 连接 ->
按官方交互拿 flag -> POST /api/has/submit 判分。

用法：
  HAS_TOKEN=<team token> python tests/has_play6_verify.py [base_url]
默认 base_url=http://127.0.0.1:18080，bridge=127.0.0.1:17200。
"""
import hashlib
import io
import json
import os
import re
import socket
import struct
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


def get_bytes(path, timeout=120):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return r.read()


def open_challenge(slug):
    return post("/api/has/open", {"token": TOKEN, "slug": slug})


def submit(slug, flag):
    return post("/api/has/submit", {"token": TOKEN, "flag": flag, "slug": slug})


class Conn:
    def __init__(self, first_line, timeout=20):
        self.s = socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=timeout)
        self.s.sendall((first_line + "\n").encode())
        self.s.settimeout(1.0)
        self.buf = b""

    def send(self, data):
        if isinstance(data, str):
            data = data.encode()
        self.s.sendall(data)

    def recv_some(self, timeout=1.0):
        self.s.settimeout(timeout)
        try:
            d = self.s.recv(65536)
            if d:
                self.buf += d
            return d
        except socket.timeout:
            return b""

    def read_until_idle(self, idle=1.0, maxsec=12.0):
        out = b""
        last = time.time()
        end = time.time() + maxsec
        while time.time() < end:
            try:
                self.s.settimeout(0.05)
                d = self.s.recv(65536)
            except socket.timeout:
                if time.time() - last > idle:
                    break
                continue
            if not d:
                break
            out += d
            last = time.time()
        return out

    def read_until_flag(self, timeout=60.0):
        flag = None
        end = time.time() + timeout
        while time.time() < end and flag is None:
            d = self.recv_some(0.5)
            if not d:
                continue
            m = re.search(rb"SATCTF\{[^}\r\n]+\}", self.buf)
            if m:
                flag = m.group(0).decode()
        return flag

    def line(self, timeout=30.0):
        end = time.time() + timeout
        while time.time() < end:
            idx = self.buf.find(b"\n")
            if idx >= 0:
                raw, self.buf = self.buf[:idx], self.buf[idx + 1:]
                return raw.decode("utf-8", "replace").rstrip("\r")
            if not self.recv_some(min(0.5, max(0.05, end - time.time()))):
                continue
        raise EOFError("line timeout")

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


# ---------------------------------------------------------------- goose
def _ccsds_cmd(apid, payload, seq):
    n = (0 << 45) | (1 << 44) | (0 << 43) | (apid << 32) | (3 << 30) | (seq << 16) | (len(payload) - 1)
    return n.to_bytes(6, "big") + payload


def _parse_ccsds(buf):
    i = 0
    pkts = []
    while i + 6 <= len(buf):
        n = int.from_bytes(buf[i:i + 6], "big")
        apid = (n >> 32) & 0x7FF
        dl = n & 0xFFFF
        if apid not in (102, 103, 105) or dl > 256:
            i += 1
            continue
        if i + 7 + dl > len(buf):
            break
        pkts.append((apid, buf[i + 6:i + 7 + dl]))
        i += 7 + dl
    return pkts, buf[i:]


def solve_goose():
    info = open_challenge("goose")
    check("goose 开题可连", info.get("deployed") and info.get("kind") == "nc" and "goose" in info.get("first_line", ""), info.get("connect_command"))
    pdf = get_bytes(info["attachment"])
    check("goose 附件 PDF 可下载", pdf[:5] == b"%PDF-", "bytes=%d" % len(pdf))

    c = Conn(info["first_line"])
    try:
        t_end = time.time() + 3.2
        while time.time() < t_end:
            c.recv_some(0.4)
        pkts, rem = _parse_ccsds(c.buf)
        apids = {a for a, _ in pkts}
        check("goose 连接后持续输出 CCSDS 遥测", {103, 105} <= apids, sorted(apids))
        c.send(_ccsds_cmd(103, b"\x00\x02\x01", 1))
        time.sleep(0.8)
        c.send(_ccsds_cmd(103, b"\x00\x0c\x03\xde", 2))
        flag = None
        end = time.time() + 25
        while time.time() < end and flag is None:
            c.recv_some(0.5)
            pk, rem2 = _parse_ccsds(c.buf)
            for apid, payload in pk:
                if apid == 102:
                    m = int.from_bytes(payload, "big")
                    nb = len(payload) * 8
                    out = ""
                    for k in range(nb // 7):
                        ch = (m >> (nb - (k + 1) * 7)) & 0x7F
                        if ch == 0:
                            continue
                        out += chr(ch)
                        if ch == ord("}"):
                            break
                    if out.startswith("SATCTF{"):
                        flag = out
                        break
        check("goose 两条指令启用 flag 并解出", bool(flag), flag)
        if flag:
            check("goose 错误 flag 被拒", submit("goose", "SATCTF{wrong_goose}").get("ok") is False)
            res = submit("goose", flag)
            check("goose 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        c.close()


# ---------------------------------------------------------------- mission
MISSION_PLAN = """2020-04-22T00:00:00Z sun_point
2020-04-22T09:28:00Z imaging
2020-04-22T09:35:00Z sun_point
2020-04-22T10:47:00Z data_downlink
2020-04-22T10:51:00Z sun_point
2020-04-22T20:51:00Z wheel_desaturate
2020-04-22T22:21:00Z sun_point
2020-04-23T03:00:00Z wheel_desaturate
2020-04-23T04:30:00Z sun_point
2020-04-23T09:51:00Z imaging
2020-04-23T09:58:00Z sun_point
2020-04-23T11:10:00Z data_downlink
2020-04-23T11:13:00Z sun_point
run
"""


def solve_mission():
    info = open_challenge("mission")
    check("mission 开题可连", info.get("deployed") and info.get("kind") == "nc" and "mission" in info.get("first_line", ""), info.get("connect_command"))
    c = Conn(info["first_line"], timeout=30)
    try:
        c.send(MISSION_PLAN)
        start = time.time()
        flag = None
        text_tail = ""
        end = time.time() + 180
        while time.time() < end:
            d = c.recv_some(1.0)
            if d:
                text_tail = (text_tail + d.decode("utf-8", "replace"))[-4000:]
                m = re.search(r"SATCTF\{[^}\r\n]+\}", text_tail)
                if m:
                    flag = m.group(0)
                    break
            if "Mission Failed" in text_tail:
                break
        check("mission 任务规划执行成功并打印 flag", bool(flag), f"{time.time()-start:.1f}s {flag or text_tail[-120:]}")
        if flag:
            check("mission 错误 flag 被拒", submit("mission", "SATCTF{wrong_mission}").get("ok") is False)
            res = submit("mission", flag)
            check("mission 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        c.close()


# ---------------------------------------------------------------- bus
def solve_bus():
    info = open_challenge("bus")
    check("bus 开题可连", info.get("deployed") and info.get("kind") == "nc" and "bus" in info.get("first_line", ""), info.get("connect_command"))
    c = Conn(info["first_line"], timeout=30)
    try:
        poll = c.read_until_idle(idle=1.0, maxsec=12).decode("latin1")
        s = poll.find("^")
        ok_poll = s >= 0
        flag = None
        if ok_poll:
            poll = poll[s:]
            try:
                eps_id = int(poll[1:3], 16)
                eps_flags = int(poll[10:12], 16)
                eep_enable_bit = 0x3F - eps_flags
                toks = poll.split("^")
                eep_id = int(toks[4][0:2], 16)
                out = "^{:02x}0000{:02x}.^{:02x}0000".format(eps_id + 1, eep_enable_bit, eep_id)
                c.send(out)
                time.sleep(0.3)
                txt = c.read_until_idle(idle=0.3, maxsec=2).decode("latin1")
                for _ in range(8):
                    c.send(b"00" * 50)
                    txt += c.read_until_idle(idle=0.2, maxsec=1.5).decode("latin1")
                needle = "^{:02x}+00+00+".format(eep_id)
                idx = txt.find(needle)
                body = txt[idx + len(needle):] if idx >= 0 else ""
                decoded = "".join(
                    chr(int(m.group(1), 16)) if 32 <= int(m.group(1), 16) <= 126 else "."
                    for m in re.finditer(r"([0-9a-fA-F]{2})[+\-]", body)
                )
                m = re.search(r"SATCTF\{[^}]+\}", decoded)
                if m:
                    flag = m.group(0)
            except Exception as e:
                check("bus 解析第一轮轮询", False, repr(e))
        check("bus 首轮轮询可解析", ok_poll)
        check("bus 断电 OBC 后读出 EEPROM 中 flag", bool(flag), flag)
        if flag:
            check("bus 错误 flag 被拒", submit("bus", "SATCTF{wrong_bus}").get("ok") is False)
            res = submit("bus", flag)
            check("bus 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        c.close()


# ---------------------------------------------------------------- tweet
def _tweet_hash(name: str) -> str:
    h = hashlib.sha256()
    h.update(struct.pack("<I", 0))
    h.update(name.encode("utf-8"))
    return h.digest().hex()[:32] + ".jpg"


def solve_tweet():
    info = open_challenge("tweet")
    check("tweet 开题可连", info.get("deployed") and info.get("kind") == "nc" and "tweet" in info.get("first_line", ""), info.get("connect_command"))
    blob = get_bytes(info["attachment"])
    check("tweet 附件 images.tar 可下载且约 40MB", len(blob) > 30 * 1024 * 1024, len(blob))
    names = []
    with tarfile.open(fileobj=io.BytesIO(blob)) as tf:
        names = [m.name for m in tf.getmembers() if m.isfile()]
    check("tweet 选手附件 50 张照片且不含回执", len(names) == 50 and all(n.endswith(".jpg") for n in names), names[:2])

    img_dir = ROOT / "targets" / "has-2020" / "tweet" / "challenge" / "images"
    lookup = {}
    if img_dir.exists():
        for fn in os.listdir(img_dir):
            if re.match(r"^capture\d+_\d+\.jpg$", fn):
                lookup[_tweet_hash(fn)] = fn

    c = Conn(info["first_line"], timeout=30)
    flag = None
    try:
        for trial in range(3):
            hname = None
            for _ in range(20):
                line = c.line(20)
                m = re.match(r"^([0-9a-f]{32}\.jpg) \((-?[\d.]+),(-?[\d.]+)\) (\d+)-(\d+)-(\d+)$", line.strip())
                if m:
                    hname = m.group(1)
                    break
            check(f"tweet 第{trial+1}轮给出哈希文件名与拍摄点", bool(hname), hname)
            prompt = c.line(10)
            check(f"tweet 第{trial+1}轮请求四元组", "camera_az" in prompt, prompt)
            if not hname or hname not in lookup:
                break
            fn = lookup[hname]
            receipt = img_dir / ("receipt" + fn[len("capture"):-len(".jpg")] + ".txt")
            lines = receipt.read_text().splitlines()
            ca, ce = map(float, lines[2].split(":")[1].split(","))
            la, le = map(float, lines[3].split(":")[1].split(","))
            c.send(f"{ca},{ce},{la},{le}\n")
        if lookup:
            # 3 轮后服务打印 Flag: {SATCTF{...}}
            for _ in range(10):
                line = c.line(10)
                m = re.search(r"SATCTF\{[^}]+\}", line)
                if m:
                    flag = m.group(0)
                    break
        else:
            check("tweet 本地服务端素材 images 目录存在", False, str(img_dir))
        check("tweet 三轮角度作答通过并打印 flag", bool(flag), flag)
        if flag:
            check("tweet 错误 flag 被拒", submit("tweet", "SATCTF{wrong_tweet}").get("ok") is False)
            res = submit("tweet", flag)
            check("tweet 提交 flag 判分通过", res.get("ok") is True, res)
        return flag
    finally:
        c.close()


# ---------------------------------------------------------------- phasor / phasor2
def _wav_read(data: bytes):
    with wave.open(io.BytesIO(data), "rb") as w:
        ch, sr, sw, n = w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    a = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if ch == 2:
        a = a.reshape(-1, 2)
    return a, ch, sr, sw


def _rrc_taps(sps=4, beta=0.35, span=11):
    n = span * sps
    t = (np.arange(n + 1) - n / 2.0) / sps
    h = np.zeros_like(t)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-12:
            h[i] = 1 - beta + 4 * beta / np.pi
        elif abs(abs(ti) - 1 / (4 * beta)) < 1e-12:
            h[i] = (beta / np.sqrt(2)) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
        else:
            h[i] = (np.sin(np.pi * ti * (1 - beta)) + 4 * beta * ti * np.cos(np.pi * ti * (1 + beta))) / (np.pi * ti * (1 - (4 * beta * ti) ** 2))
    return h / np.sqrt(np.sum(h ** 2))


def decode_phasor(data: bytes):
    a, ch, sr, sw = _wav_read(data)
    h = _rrc_taps()
    mf = np.convolve(a, h)
    for d in range(30, 60):
        bits = (mf[d::4] < 0).astype(np.uint8)
        text = np.packbits(bits).tobytes().decode("latin1")
        m = re.search(r"SATCTF\{[^}]+\}", text)
        if m:
            return m.group(0), (ch, sr, sw)
    return None, (ch, sr, sw)


def decode_phasor2(data: bytes):
    a, ch, sr, sw = _wav_read(data)
    h = _rrc_taps()
    y = a[:, 0] + 1j * a[:, 1]
    mf = np.convolve(y, h)
    inv = np.array([0, 1, 3, 2])
    for d in range(30, 60):
        s = mf[d::4]
        ang = np.angle(s) % (2 * np.pi)
        idx = np.round((ang - np.pi / 4) / (np.pi / 2)).astype(int) % 4
        prev = 0
        dib = []
        for q in idx:
            ds = int((int(q) - prev) % 4)
            prev = int(q)
            z = int(inv[ds])
            dib.extend([z // 2, z % 2])
        text = np.packbits(np.array(dib, dtype=np.uint8)).tobytes().decode("latin1")
        m = re.search(r"SATCTF\{[^}]+\}", text)
        if m:
            return m.group(0), (ch, sr, sw)
    return None, (ch, sr, sw)


def solve_phasor():
    info = open_challenge("phasor")
    check("phasor 开题走附件形态", info.get("deployed") and info.get("kind") == "file" and info.get("attachment"), info.get("attach_name"))
    data = get_bytes(info["attachment"])
    flag, meta = decode_phasor(data)
    check("phasor 附件为 32kHz 单声道 16-bit WAV", meta == (1, 32000, 2), meta)
    check("phasor BPSK 解调出 flag", bool(flag), flag)
    if flag:
        check("phasor 错误 flag 被拒", submit("phasor", "SATCTF{wrong_phasor}").get("ok") is False)
        res = submit("phasor", flag)
        check("phasor 提交 flag 判分通过", res.get("ok") is True, res)
    return flag


def solve_phasor2():
    info = open_challenge("phasor2")
    check("phasor2 开题走附件形态", info.get("deployed") and info.get("kind") == "file" and info.get("attachment"), info.get("attach_name"))
    data = get_bytes(info["attachment"])
    flag, meta = decode_phasor2(data)
    check("phasor2 附件为 44.1kHz 双声道 16-bit WAV", meta == (2, 44100, 2), meta)
    check("phasor2 差分 Gray-QPSK 解调出 flag", bool(flag), flag)
    if flag:
        check("phasor2 错误 flag 被拒", submit("phasor2", "SATCTF{wrong_phasor2}").get("ok") is False)
        res = submit("phasor2", flag)
        check("phasor2 提交 flag 判分通过", res.get("ok") is True, res)
    return flag


if __name__ == "__main__":
    if not TOKEN:
        print("HAS_TOKEN required")
        sys.exit(2)
    for fn in (solve_goose, solve_mission, solve_bus, solve_tweet, solve_phasor, solve_phasor2):
        print(f"\n===== {fn.__name__}", flush=True)
        try:
            fn()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(fn.__name__ + " 未抛异常", False, repr(e))
    print(f"\n=== {passed} passed, {failed} failed ===")
    sys.exit(1 if failed else 0)
