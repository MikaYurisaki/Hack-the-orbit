#!/usr/bin/env python3
"""nena（Something's Out There）参考解题脚本。

纯附件题：challenge.wav 是 44.1kHz 立体声 16-bit 采样，左/右声道为加了 8kHz
载波、多径与噪声的差分 QPSK 遥测信号。解题链与官方 solver 一致（在本地镜像
has2020/nena-gen:local 内跑官方 GNU Radio demod.py → convert.py → CCSDS 解码）：

  1. 解调出差分 QPSK 比特流，扫描 CLTU 开始序列 1ACFFC1D；
  2. TM / TC Data Link / Space Packet（APID 1337）逐层解码，取出 gzip 压缩的
     TLE 伪装列表；
  3. 官方生成器把 flag 切成 24 字符一段塞进 TLE 卫星名并随机打乱；按 NORAD
     编号排序后把卫星名拼接，即恢复出 flag_pad，正则提取 SATCTF{...}。

用法：
  python solve_ref.py --wav /path/to/challenge.wav
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", default=os.getenv("NENA_WAV", "challenge.wav"))
    args = ap.parse_args()
    if not os.path.exists(args.wav):
        print(f"找不到附件: {args.wav}", file=sys.stderr)
        return 2

    tmp = tempfile.mkdtemp(prefix="nena_solve_")
    try:
        shutil.copyfile(args.wav, os.path.join(tmp, "challenge.wav"))
        solver = os.path.join(HERE, "solver")
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{tmp}:/mnt", "-v", f"{solver}:/solver:ro",
            "has2020/nena-gen:local", "bash", "-c",
            "mkdir -p /work && cp -r /solver/. /work/ && "
            "cd /work/utils && python3 setup.py install >/tmp/setup.log 2>&1 && "
            "cd /work && DIR=/mnt python3 solve.py >/tmp/solve.log 2>&1 || true; "
            "tail -n 3 /tmp/solve.log >&2",
        ]
        r = subprocess.run(cmd, timeout=180, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        flag_file = os.path.join(tmp, "flag")
        if not os.path.exists(flag_file):
            print("官方解码管线未产出 flag 文件:\n" + (r.stderr or "")[-1000:], file=sys.stderr)
            return 1
        res = open(flag_file, "rb").read()
        lines = res.splitlines()
        tle_dict = {}
        for i in range(0, len(lines) - 2, 3):
            name = lines[i]
            norad = lines[i + 1][9:17]
            tle_dict[norad] = name
        flag_file_bytes = b"".join(tle_dict[k] for k in sorted(tle_dict))
        m = re.search(rb"SATCTF\{[0-9a-f]{20}\}", flag_file_bytes)
        if not m:
            print("排序后的卫星名中未找到 SATCTF{...}", file=sys.stderr)
            return 1
        flag = m.group(0).decode()
        print(f"[solve_ref] FLAG={flag}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
