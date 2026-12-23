#!/usr/bin/env python3
"""Rogue Base Station (rogue) 参考解题脚本。

用附件 ref.wav + sat_1..N.wav 经 rx_wav 做互相关得到各星到达时延差，
再结合服务端给出的地面天线与卫星坐标，最小二乘解出发射机位置。

依赖：numpy、rx_wav（由 solver_tool/ 编译，默认 ./solver_tool/rx_wav，可用 RX_WAV 覆盖）。

用法：
  python solve_ref.py --host 119.45.187.186 --port 17219 --token <team_token> \
      --dir <解压后的 rogue 目录>
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SPEED_OF_LIGHT_KM_NS = 0.000299792
GEO_ORBIT_KM = 42164
SEALEVEL_KM = 6371


def get_cart_xyz(lat, lon, alt=SEALEVEL_KM):
    lat, lon = np.deg2rad(lat), np.deg2rad(lon)
    return np.array([alt * np.cos(lat) * np.cos(lon),
                     alt * np.cos(lat) * np.sin(lon),
                     alt * np.sin(lat)])


def get_lat_lon(V):
    R = np.linalg.norm(V)
    return np.rad2deg(np.arcsin(V[2] / R)), np.rad2deg(np.arctan2(V[1], V[0]))


def F(Vi, Vj):
    return (Vi[0] ** 2 - Vj[0] ** 2) + (Vi[1] ** 2 - Vj[1] ** 2) + (Vi[2] ** 2 - Vj[2] ** 2)


def find_d(start_d, end_d, step_d, Vg, Vs, Rg, Rs):
    """与官方 findD 等价的数学，但把 C(d) 的线性关系向量化：速度从分钟级到毫秒级。

    C_row(d) = C0 + d * C1（d^2 项抵消），guess(d) = pinv(A) @ C(d) = g0 + d*g1。
    """
    n = len(Rs)
    rows = n * (n + 1) // 2
    A = np.zeros((rows, 3))
    C0 = np.zeros(rows)
    C1 = np.zeros(rows)
    kk = 0
    for ii in range(n - 1):
        A[kk, :] = [2 * (Vs[ii][0] - Vg[0]), 2 * (Vs[ii][1] - Vg[1]), 2 * (Vs[ii][2] - Vg[2])]
        C0[kk] = F(Vs[ii], Vg) - (Rs[ii] ** 2 - Rg ** 2)
        C1[kk] = -2 * (Rs[ii] - Rg)
        kk += 1
        for jj in range(ii + 1, n):
            A[kk, :] = [2 * (Vs[ii][0] - Vs[jj][0]), 2 * (Vs[ii][1] - Vs[jj][1]),
                        2 * (Vs[ii][2] - Vs[jj][2])]
            C0[kk] = F(Vs[ii], Vs[jj]) - (Rs[ii] ** 2 - Rs[jj] ** 2)
            C1[kk] = -2 * (Rs[ii] - Rs[jj])
            kk += 1
    P = np.linalg.pinv(A)
    g0 = P @ C0
    g1 = P @ C1
    count = max(1, int(np.ceil((end_d - start_d) / step_d)))
    ds = start_d + np.arange(count) * step_d
    guesses = g0[None, :] + ds[:, None] * g1[None, :]
    diffs = np.abs(np.linalg.norm(guesses, axis=1) - np.linalg.norm(Vg))
    idx = int(np.argmin(diffs))
    return guesses[idx], float(ds[idx])


def solve_wav(rx_wav: str, ref_wav: str, sat_wav: str, min_t: int, max_t: int) -> int:
    p = subprocess.run([rx_wav, str(min_t), str(max_t), ref_wav, sat_wav],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    return int(p.stdout.strip())


def readline_timeout(f, timeout=60.0) -> bytes:
    f._sock.settimeout(timeout)
    try:
        return f.readline()
    except socket.timeout:
        return b""


def solve(host: str, port: int, token: str, basedir: str, rx_wav: str,
          n_sats: int = 8, timeout: float = 120.0):
    ref = os.path.join(basedir, "ref.wav")
    Ts = []
    min_t = int(((GEO_ORBIT_KM - SEALEVEL_KM) * 0.98) / SPEED_OF_LIGHT_KM_NS)
    max_t = int(((GEO_ORBIT_KM - SEALEVEL_KM) * 1.06) / SPEED_OF_LIGHT_KM_NS)
    for ii in range(n_sats):
        wav = os.path.join(basedir, f"sat_{ii + 1}.wav")
        t = solve_wav(rx_wav, ref, wav, min_t, max_t)
        Ts.append(t)
        print(f"[*] sat_{ii + 1} delay={t} ns", flush=True)

    s = socket.create_connection((host, port), timeout=30)
    s.settimeout(timeout)
    f = s.makefile("rb")
    try:
        banner = f.readline().strip()  # 入口 banner（Ticket please:）
        print("[*] banner:", banner.decode("utf-8", "replace"))
        s.sendall(f"TEAM {token}\n".encode())

        prompt = f.readline().strip()
        print("[*]", prompt.decode("utf-8", "replace"))
        line = f.readline().strip()
        print("[*]", line.decode("utf-8", "replace"))
        Gll = list(map(float, line.split(b",")))

        print("[*]", f.readline().strip().decode("utf-8", "replace"))
        angles = []
        for _ in range(n_sats):
            parts = f.readline().strip().split(b",")
            angles.append([float(x) for x in parts])
        print("[*]", f.readline().strip().decode("utf-8", "replace"))

        Vg = get_cart_xyz(Gll[0], Gll[1], alt=SEALEVEL_KM)
        Vs = [get_cart_xyz(a[1], a[2], alt=GEO_ORBIT_KM) for a in angles]

        Rg = 0.0
        Rs = [T * SPEED_OF_LIGHT_KM_NS for T in Ts]
        guess, d = find_d(-5000, 5000, 1, Vg, Vs, Rg, Rs)
        for lo_span, steps in ((5, 0.01), (0.1, 0.0001), (0.0001, 1e-6), (1e-6, 1e-9), (1e-9, 1e-12)):
            guess, d = find_d(d - lo_span, d + lo_span, steps, Vg, Vs, Rg, Rs)
        lat, lon = get_lat_lon(guess)
        print(f"[*] guess lat={lat:.6f} lon={lon:.6f}", flush=True)
        s.sendall(f"{lat},{lon}\n".encode())

        flag = None
        end = time.time() + 15
        while time.time() < end:
            try:
                ln = f.readline()
            except socket.timeout:
                break
            if not ln:
                break
            text = ln.decode("utf-8", "replace")
            print("[*]", text.strip())
            m = re.search(r"SATCTF\{[^}\r\n]+\}|flag\{[^}\r\n]+\}", text)
            if m:
                flag = m.group(0)
                break
        return flag
    finally:
        try:
            f.close()
        except OSError:
            pass
        try:
            s.close()
        except OSError:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.getenv("HOST", "119.45.187.186"))
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "17219")))
    ap.add_argument("--token", default=os.getenv("TEAM_TOKEN", os.getenv("TOKEN", "")))
    ap.add_argument("--dir", default=os.getenv("DIR", "."))
    ap.add_argument("--zip", default=os.getenv("ZIP", ""))
    ap.add_argument("--rx-wav", default=os.getenv("RX_WAV", str(HERE / "solver_tool" / "rx_wav")))
    args = ap.parse_args()
    if args.zip:
        out = Path(args.dir)
        out.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(args.zip) as zf:
            zf.extractall(out)
    if not args.token:
        ap.error("需要 --token 或环境变量 TEAM_TOKEN")
    flag = solve(args.host, args.port, args.token, args.dir, args.rx_wav)
    return 0 if flag else 1


if __name__ == "__main__":
    raise SystemExit(main())
