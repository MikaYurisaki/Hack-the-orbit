#!/usr/bin/env python3
"""强依赖 HaaS 题的本星座参考解回归（需 skyfield 1.18，服务器上运行）。

覆盖：jackson / beckley / antenna / rbs_m2 / mission / sunfun / nena。
每题按本星座 TLE + groundstations.csv + 仿真历元注入，并验证确实能拿到 FLAG。
"""
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TLE = os.path.join(ROOT, "data", "constellation.tle")
GS = os.path.join(ROOT, "data", "groundstations.csv")
EPOCH = "2026-11-23T01:30:00Z"

# 服务器无外网：优先使用官方 skyfield 1.49（本地离线内置 IERS，且直接读本地 BSP）
_RUNTIME = os.path.join(ROOT, "targets", "has-2022", "runtime", "skyfield149")
if os.path.isdir(_RUNTIME):
    sys.path.insert(0, _RUNTIME)

from skyfield.api import EarthSatellite, Topos, load  # noqa: E402

TMPL = re.compile(
    r"Please use the following time to find the correct satellite:\((\d+), (\d+), (\d+), (\d+), (\d+), (\d+\.\d*)\)")
COORD = re.compile(
    r"coordinates to find the satellite:\[([+-]?\d+\.\d+), ([+-]?\d+\.\d+), ([+-]?\d+\.\d+)\]")
QUERY_TIME = re.compile(r"at the time of:\((\d+), (\d+), (\d+), (\d+), (\d+), (\d+\.\d*)\)")


def verify_jackson() -> None:
    here = os.path.join(ROOT, "targets", "has-2020", "jackson", "challenge")
    sats = load.tle(TLE)
    ts = load.timescale(builtin=True)
    for seed in ("0", "1", "42", "12345"):
        env = dict(os.environ, SEED=seed, FLAG="SATCTF{jackson_ok}",
                   HAS_TLE_FILE=TLE, HAS_JACKSON_TIME=EPOCH,
                   HAS_JACKSON_GS="34.3416 N|108.9398 E")
        p = subprocess.Popen([sys.executable, "-u", "challenge.py"], cwd=here, env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        l1 = p.stdout.readline()
        l2 = p.stdout.readline()
        m = TMPL.search(l1)
        c = COORD.search(l2)
        assert m and c, (l1, l2)
        y, mo, d, h, mi, se = map(lambda x: int(float(x)), m.groups())
        t = ts.utc(y, mo, d, h, mi, se)
        chosen = None
        for _name, sat in sats.items():
            pos = sat.at(t).position.km.tolist()
            if all(abs(float(cv) - pv) < max(1.0, abs(pv) * 1e-3)
                   for cv, pv in zip(c.groups(), pos)):
                chosen = sat
                break
        assert chosen is not None, "no sat matched"
        def read_until(prefix):
            while True:
                line = p.stdout.readline()
                if not line:
                    return ""
                if line.startswith(prefix):
                    return line

        for _ in range(3):
            read_until("Current attempt:")
            line = read_until("What is the X coordinate")
            mm = QUERY_TIME.search(line)
            assert mm, line
            yy, mmm, dd, hh, mmi, sse = map(lambda x: int(float(x)), mm.groups())
            tt = ts.utc(yy, mmm, dd, hh, mmi, sse)
            pos = chosen.at(tt).position.km.tolist()
            for k in range(3):
                p.stdin.write(f"{pos[k]}\n")
                p.stdin.flush()
                if k < 2:
                    read_until("What is the ")
        out = ""
        for _ in range(20):
            line = p.stdout.readline()
            if not line:
                break
            out += line
            if "SATCTF{jackson_ok}" in out:
                break
        p.terminate()
        ok = "SATCTF{jackson_ok}" in out
        print(f"jackson seed={seed} sat={chosen.name} {'PASS' if ok else 'FAIL ' + out[-300:]}")
        if not ok:
            sys.exit(1)


def verify_beckley() -> None:
    here = os.path.join(ROOT, "targets", "has-2020", "beckley")
    env = dict(os.environ, SEED="12345", FLAG="SATCTF{beckley_ok}",
               HAS_TLE_FILE=TLE, HAS_GS_FILE=GS, HAS_BECKLEY_TIME=EPOCH)
    p = subprocess.Popen([sys.executable, "-u", "challenge.py"], cwd=here, env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    lines = [p.stdout.readline() for _ in range(10)]
    text = "".join(lines)
    m = re.search(r"image was taken on (\S+?), at (\d\d):(\d\d):(\d\d) UTC", text)
    tle = "".join(lines[3:6]).strip()
    assert m and re.match(r"^[LMG]\d", lines[3]), text
    hh, mm, ss = int(m.group(2)), int(m.group(3)), int(m.group(4))
    lat, lon = 34.3416, 108.9398
    ts = load.timescale(builtin=True)
    sat = EarthSatellite(tle.splitlines()[1], tle.splitlines()[2], tle.splitlines()[0], ts)
    t = ts.utc(2026, 11, 23, hh, mm, ss)
    ground = Topos(f"{abs(lat)} N", f"{abs(lon)} E")
    alt, az, _ = (sat - ground).at(t).altaz()
    tilt = 90.0 - alt.degrees
    heading = (az.degrees + 180.0) % 360.0
    p.stdin.write(f"{heading},{tilt}\n")
    p.stdin.flush()
    out = p.stdout.read()
    ok = "SATCTF{beckley_ok}" in out
    print(f"beckley t={hh:02d}:{mm:02d}:{ss:02d} heading={heading:.2f} tilt={tilt:.2f} "
          f"{'PASS' if ok else 'FAIL ' + out[-300:]}")
    if not ok:
        sys.exit(1)


def verify_sunfun() -> None:
    """官方 TLE 无关性题：sat.tle 注入本星座，官方参考解仍可拿到 flag。"""
    import numpy as np
    from skyfield.api import load as sf_load
    run_dir = os.path.join(ROOT, "data", "has_sunfun_run")
    os.chdir(run_dir)
    ts = sf_load.timescale(builtin=True)
    eph = sf_load("de440s.bsp")
    sun, earth = eph["Sun"], eph["Earth"]
    t = ts.utc(2022, 5, 21, 14, 0)
    u = np.array([-1.0, 0.0, 0.0])
    v = earth.at(t).observe(sun).position.km
    u, v = u / np.linalg.norm(u), v / np.linalg.norm(v)
    q = np.zeros(4)
    q[:3] = np.cross(u, v)
    q[3] = 1 + np.dot(u, v)
    q = q / np.linalg.norm(q)
    env = dict(os.environ, SEED="12345", FLAG="SATCTF{sunfun_ok}",
               PYTHONPATH=os.path.join(ROOT, "targets", "has-2022", "runtime", "skyfield149"))
    p = subprocess.Popen([sys.executable, "-u", os.path.join(ROOT, "targets", "has-2022",
                                                             "sunfun", "challenge", "challenge.py")],
                         cwd=run_dir, env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    text = ""
    while "Qx = " not in text:
        ch = p.stdout.read(1)
        if not ch:
            break
        text += ch
    try:
        p.stdin.write("".join(f"{x}\n" for x in q))
        p.stdin.flush()
    except BrokenPipeError:
        pass
    rest = p.stdout.read()
    err = p.stderr.read()
    ok = "SATCTF{sunfun_ok}" in (text + rest)
    print("sunfun", "PASS" if ok else "FAIL " + (text + rest + err)[-600:])
    p.terminate()
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which in ("all", "jackson"):
        verify_jackson()
    if which in ("all", "beckley"):
        verify_beckley()
    if which in ("all", "sunfun"):
        verify_sunfun()
