#!/usr/bin/env python3
"""按官方 rogue(Rogue Base Station) generator 同一逻辑生成本队附件 rogue.zip。

产出：info.txt + ref.wav + sat_1.wav .. sat_8.wav（5 MSPS 16-bit 立体声，每段 ~10MB）。
create_wav 由 gen_tool/ 编译得到（gen_bin/create_wav）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SPEED_OF_LIGHT_KM_NS = 0.000299792
GEO_ORBIT_KM = 42164
SEALEVEL_KM = 6371
NUM_SATS = int(os.getenv("NUM_SATS", "7"))  # 与本星座 7 颗 GEO 星一致
MIN_A = np.deg2rad(15)
MAX_A = np.deg2rad(35)
MIN_DIST = 5
MAX_DIST = 15


def get_cart_xyz(lat, lon, alt=SEALEVEL_KM):
    lat, lon = list(map(np.deg2rad, [lat, lon]))
    return np.array([alt * np.cos(lat) * np.cos(lon),
                     alt * np.cos(lat) * np.sin(lon),
                     alt * np.sin(lat)])


def haversine_np(lon1, lat1, lon2, lat2):
    lon1, lat1, lon2, lat2 = map(np.radians, [lon1, lat1, lon2, lat2])
    dlon = lon2 - lon1
    dlat = lat2 - lat1
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
    return 6371 * 2 * np.arcsin(np.sqrt(a))


def ground_station():
    gs_file = os.getenv("HAS_GS_FILE")
    if gs_file and os.path.exists(gs_file):
        with open(gs_file, "r", encoding="utf-8") as f:
            rows = [ln.strip().split(",") for ln in f if ln.strip()]
        idx = int(os.getenv("HAS_ROGUE_SEED", os.getenv("SEED", "0"))) & 0xFFFFFFFF
        g = rows[idx % len(rows)]
        gll = [float(g[1]), float(g[2])]
    else:
        gll = [50 * np.random.rand() - 25.0, 300 * np.random.rand() - 150.0]
    return gll, get_cart_xyz(gll[0], gll[1])


def transmitter(gll, vg):
    while True:
        t_lat = gll[0] + 2 * np.random.rand() - 1
        t_lon = gll[1] + 2 * np.random.rand() - 1
        dist = haversine_np(gll[1], gll[0], t_lon, t_lat)
        if MIN_DIST < dist < MAX_DIST:
            break
    return (t_lat, t_lon), get_cart_xyz(t_lat, t_lon)


def satellites(gll, vg):
    slls, vs = [], []
    vg_norm = vg / np.linalg.norm(vg)
    while len(vs) < NUM_SATS:
        lat = gll[0] + 60 * np.random.rand() - 10
        lon = gll[1] + 60 * np.random.rand() - 10
        v = get_cart_xyz(lat, lon, alt=GEO_ORBIT_KM)
        v_norm = v / np.linalg.norm(v)
        diff = np.arccos(v_norm.dot(vg_norm))
        if diff < MIN_A or diff > MAX_A:
            continue
        hdop_good = True
        for vi in vs:
            vi = vi / np.linalg.norm(vi)
            if np.arccos(v_norm.dot(vi)) < np.deg2rad(1):
                hdop_good = False
                break
        if not hdop_good:
            continue
        vs.append(v)
        slls.append((lat, lon))
    return slls, vs


def make_wave(create_wav: Path, out_path: str, text_seed: str, time_ns=0,
              packet_spacing=0, num_packets=1, s_power=400, n_power=400) -> None:
    subprocess.run([str(create_wav), out_path, "SPACE FORCE!", str(int(time_ns)),
                    str(packet_spacing), str(num_packets), str(s_power), str(n_power),
                    text_seed], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    seed = os.getenv("HAS_ROGUE_SEED", os.getenv("SEED", "0"))
    out = os.getenv("HAS_ROGUE_OUT", "")
    if not out:
        print("HAS_ROGUE_OUT required", file=sys.stderr)
        return 2
    create_wav = HERE / "gen_bin" / "create_wav"
    if not create_wav.exists():
        print("create_wav missing (run build.sh)", file=sys.stderr)
        return 1
    np.random.seed(int(seed) & 0xFFFFFFFF)
    gll, vg = ground_station()
    _, vt = transmitter(gll, vg)
    _, vs = satellites(gll, vg)
    rg = float(np.linalg.norm(vg - vt))
    rs = [float(np.linalg.norm(v - vt)) for v in vs]
    tg = int(np.floor(rg / SPEED_OF_LIGHT_KM_NS))
    ts = [int(np.ceil(r / SPEED_OF_LIGHT_KM_NS)) for r in rs]

    work = Path(tempfile.mkdtemp(prefix="rogue_gen_"))
    try:
        ref = work / "ref.wav"
        make_wave(create_wav, str(ref), f"{seed}_99", s_power=20000)
        sat_files = []
        for ii, t in enumerate(ts):
            p = work / f"sat_{ii + 1}.wav"
            make_wave(create_wav, str(p), f"{seed}_{ii}", time_ns=t - tg, s_power=400)
            sat_files.append(p)
        info = HERE / "info.txt"
        outp = Path(out)
        outp.parent.mkdir(parents=True, exist_ok=True)
        tmp = outp.with_name(outp.name + ".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            if info.exists():
                zf.write(info, "info.txt")
            zf.write(ref, "ref.wav")
            for p in sat_files:
                zf.write(p, p.name)
        tmp.replace(outp)
        print(f"rogue zip -> {outp} ({outp.stat().st_size} bytes)")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
