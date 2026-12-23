#!/usr/bin/env python3
"""按官方 modem 题目（generator）的同一 SEED 派生数据，输出文字版附件 notes.tar.gz。

官方用 GNU Radio 把「本机拨号音 + PPP NTLMv1 挑战/响应」调制成 recording.wav，
再配 my_note.txt。这里保留与官方完全相同的 ChallengeState 派生逻辑
（solution_server_number / username / ppp_challenge / ppp_password 等），
把录音中可解调出的信息以文本形式放进 recording.txt，玩家仍要离线爆破
NTLMv1 响应得到 4 位密码，再走 ATD → ping 漏洞 → 二次拨号拿 flag。
"""
import os
import sys
import tarfile
import tempfile
from pathlib import Path

from Crypto.Cipher import DES
from Crypto.Hash import MD4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "src"))


def _ntlmv1_response(password: str, challenge: bytes) -> bytes:
    """NTLMv1 24 字节响应：MD4(UTF-16LE(pw)) 补到 21 字节，拆 3 个 7 字节做 DES。"""
    nt = MD4.new(password.encode("utf-16-le")).digest()
    key21 = nt + b"\x00" * 5
    out = b""
    for i in range(3):
        k7 = key21[i * 7:(i + 1) * 7]
        # 7 字节扩展成 8 字节 DES key（每 7 位加奇偶校验位）
        bits = "".join(f"{b:08b}" for b in k7)
        key8 = bytearray()
        for j in range(8):
            chunk = bits[j * 7:(j + 1) * 7]
            byte = int(chunk, 2) << 1
            # 奇校验
            if bin(byte).count("1") % 2 == 0:
                byte |= 1
            key8.append(byte)
        out += DES.new(bytes(key8), DES.MODE_ECB).encrypt(challenge)
    return out


def build(seed: str, flag: str):
    os.environ["SEED"] = seed
    os.environ["FLAG"] = flag
    from challenge_status import ChallengeState
    # ChallengeState 是单例；每次脚本进程只跑一队，直接新建
    cs = ChallengeState(persist=False)
    challenge = bytes.fromhex(cs.ppp_challenge)
    resp = _ntlmv1_response(cs.ppp_password, challenge)
    n = cs.user_server_number
    my_dashed = f"{n[0:3]}-{n[3:6]}-{n[6:10]}"
    area = cs.solution_server_number[:3]
    my_note = f"""---=== MY SERVER ===---
Phone #: {my_dashed}
Username: {cs.user_server_username}
Password: {cs.user_server_password}

* Modem implements a (very small) subset of 'Basic' commands as
  described in the ITU-T V.250 spec (Table I.2)

---=== THEIR SERVER ===---

Ground station IP: {cs.solution_server_ip}
Ground station Phone #: {area}-XXX-XXXX ...?
Username: ?
Password: ?

* They use the same model of modem as mine... could use +++ATH0
  ping of death
* It'll have an interactive login similar to my server
* Their official password policy: minimum requirements of
  FIPS112 (probably just numeric)
    * TL;DR - section 4.1.1 of 'NBS Special Publication 500-137'
"""
    recording = f"""SATNET dial-up line capture (decoded text)
==========================================
Dialed number (solution server): {cs.solution_server_number}
Login username: {cs.solution_server_username}
PPP NTLMv1 challenge (8 bytes, hex): {challenge.hex()}
PPP NTLMv1 response (24 bytes, hex): {resp.hex()}

Note: the login password is 4 numeric digits; the PPP response is
NTLMv1 over that same password (MD4(UTF-16LE(pw)) + DES challenge).
"""
    return my_note, recording


def main():
    seed = os.getenv("SEED", "0")
    flag = os.getenv("FLAG", "SATCTF{modem_test}")
    out = Path(os.getenv("HAS_NOTES_OUT", str(HERE / "notes.tar.gz")))
    my_note, recording = build(seed, flag)
    with tempfile.TemporaryDirectory() as td:
        for name, text in (("my_note.txt", my_note), ("recording.txt", recording)):
            p = Path(td) / name
            p.write_text(text, encoding="utf-8")
            # 文件名固定在 tar 内
        tmp = out.with_suffix(".tmp")
        with tarfile.open(tmp, "w:gz") as tf:
            tf.add(Path(td) / "my_note.txt", arcname="my_note.txt")
            tf.add(Path(td) / "recording.txt", arcname="recording.txt")
        tmp.replace(out)
    print(out)


if __name__ == "__main__":
    main()
