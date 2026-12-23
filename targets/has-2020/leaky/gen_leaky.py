#!/usr/bin/env python3
"""Leaky Crypto 按队附件生成器（等价官方 leaky generator）。

输入环境变量：
  SEED            队伍 seed
  FLAG            队伍 flag
  HAS_LEAKY_OUT   输出的 zip 路径（Readme.txt + test.txt）
  LEAKY_COUNT     计时样本数（默认 100000，与官方一致）

流程与官方一致：
  key = sha256(SALT + SEED)[:16]
  把 key 写进 chal.c 的 0xdeadbeef*4 占位
  对 i in range(COUNT): plain = sha256(SEED + struct.pack("Q", i))[:16]
  用同一套 aes.c/cache.c 计时模型算 hits + 25*misses
  flag 用 AES-128-ECB(key) 加密写进 Readme.txt，前 6 字节 key 也给出

优化：官方是每个样本 fork 一次 chal.exe；这里用 batch.c 在单进程里循环读
16 字节明文，调用完全相同的 aesInit/aesEncryptBlock/cache 计数函数，
结果逐样本一致，但 10 万样本从 ~40 秒降到 ~1 秒。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path

from Crypto.Cipher import AES

HERE = Path(__file__).resolve().parent
SALT = ("Salting isn't really needed, just doing it on the off-chance "
        "seeds are leaked by accident")
COUNT = int(os.getenv("LEAKY_COUNT", "100000"))

_README = """
Hello, fellow space enthusiasts!

I have been tracking a specific satellite and managed to intercept an interesting 
piece of data. Unfortunately, the data is encrypted using an AES-128 key with ECB-Mode.

Encrypted Data: %s

Using proprietary documentation, I have learned that the process of generating the 
AES key always produces the same first 6 bytes, while the remaining bytes are random:

Key Bytes 0..5: %s

The communication protocol hashes every message into a 128bit digest, which is encrypted
with the satellite key, and sent back as an authenticated ACK. This process fortunately 
happens BEFORE the satellite attempts to decrypt and process my message, which it will
immediately drop my message as I cannot encrypt it properly without the key.

I have read about "side channel attacks" on crypto but don't really understand them,
so I'm reaching out to you for help. I know timing data could be important so I've 
already used this vulnerability to collect a large data set of encryption times for
various hash values. Please take a look!
\r\n"""


def build_batch(tmpdir: Path, key: bytes) -> Path:
    src = tmpdir / "src"
    src.mkdir()
    for name in ("aes.c", "aes.h", "cache.c", "cache.h", "batch.c"):
        shutil.copy2(HERE / name, src / name)
    exe = src / "batch.exe"
    subprocess.run(["gcc", "-O2", "-o", str(exe), "aes.c", "cache.c", "batch.c"],
                   cwd=str(src), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    data = exe.read_bytes().replace(b"\xde\xad\xbe\xef" * 4, key)
    out = tmpdir / "batch_patched.exe"
    out.write_bytes(data)
    out.chmod(0o755)
    return out


def generate(seed: str, flag: str, out_path: Path) -> Path:
    seed_bytes = str(seed).encode()
    h = hashlib.sha256()
    h.update(SALT.encode())
    h.update(seed_bytes)
    key = h.digest()[:16]

    length = 16 - (len(flag) % 16)
    plain = flag.encode() + bytes([length]) * length
    ctext = AES.new(key, AES.MODE_ECB).encrypt(plain)

    plains = [hashlib.sha256(seed_bytes + struct.pack("Q", i)).digest()[:16]
              for i in range(COUNT)]

    with tempfile.TemporaryDirectory(prefix="leaky_") as td:
        exe = build_batch(Path(td), key)
        p = subprocess.run([str(exe)], input=b"".join(plains),
                           stdout=subprocess.PIPE, check=True)
        timings = p.stdout.decode().split()
    if len(timings) != COUNT:
        raise RuntimeError(f"batch produced {len(timings)} samples, want {COUNT}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    readme = _README % (ctext.hex(), key[:6].hex())
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("Readme.txt", readme)
        zf.writestr("test.txt", "".join(
            f"{pl.hex()},{t}\n" for pl, t in zip(plains, timings)))
    tmp.replace(out_path)
    return out_path


if __name__ == "__main__":
    seed = os.getenv("SEED", "0")
    flag = os.getenv("FLAG", "flag{placeholder}")
    out = Path(os.getenv("HAS_LEAKY_OUT", str(HERE / "leaky.zip")))
    generate(seed, flag, out)
    print(out)
