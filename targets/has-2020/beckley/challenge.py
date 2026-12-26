#!/usr/bin/env python3
"""Hack-a-Sat 2020 beckley（I Like to Watch）交互版。

官方用 Google Earth 的 KML CAMERA 参数访问 CGI 校验 LookAt 视角；这里保留
完全相同的物理计算与判定：给定拍摄时间（UTC）、卫星 TLE 与华盛顿纪念碑坐标，
从 TLE 算出卫星过境时的方位/仰角，玩家把相机 LookAt 的 heading/tilt 按时
差(-2°/+2°)、俯仰(±1°)、距离(≥250000m) 窗口发回来即可拿到 flag。
支持两种输入：
  heading,tilt
  lng,lat,range,tilt,heading   （与官方 CAMERA= 顺序一致）
"""
import math
import os
import random
import sys

from skyfield.api import EarthSatellite, Topos, load

TLE_TEXT = """REDACT
1 13337U 98067A   20087.38052801 -.00000452  00000-0  00000+0 0  9995
2 13337  51.6460  33.2488 0005270  61.9928  83.3154 15.48919755219337"""

# 华盛顿纪念碑（官方固定观察点）；靶场可通过 HAS_TLE_FILE/HAS_GS_FILE/HAS_BECKLEY_TIME
# 注入本星座 TLE、我方地面站与仿真时刻，原题求解逻辑不变。
LOOK_LAT = 38.8891
LOOK_LNG = -77.0354
LNG_MIN, LNG_MAX = -77.0437, -77.0271
LAT_MIN, LAT_MAX = 38.8839, 38.8943
MIN_RANGE_M = 250000.0
SITE_NAME = "the Washington Monument"
_DATE_STR = "March 26th, 2020"
_BASE_Y, _BASE_M, _BASE_D, _BASE_H = 2020, 3, 26, 21

_TLE_FILE = os.getenv("HAS_TLE_FILE")
_GS_FILE = os.getenv("HAS_GS_FILE")
_TIME_ISO = os.getenv("HAS_BECKLEY_TIME")
if _TLE_FILE or _GS_FILE or _TIME_ISO:
    from datetime import datetime, timezone
    if _TLE_FILE:
        with open(_TLE_FILE, "r", encoding="utf-8") as _f:
            _lines = [ln.strip() for ln in _f if ln.strip()]
        _pairs = [(_lines[i], _lines[i + 1], _lines[i + 2])
                  for i in range(0, len(_lines) - 2, 3)]
    else:
        _pairs = [("REDACT", TLE_TEXT.strip().splitlines()[1], TLE_TEXT.strip().splitlines()[2])]
    if _GS_FILE:
        with open(_GS_FILE, "r", encoding="utf-8") as _f:
            _gs = _f.readline().strip().split(",")
        LOOK_LAT, LOOK_LNG = float(_gs[1]), float(_gs[2])
        LNG_MIN, LNG_MAX = LOOK_LNG - 0.0083, LOOK_LNG + 0.0083
        LAT_MIN, LAT_MAX = LOOK_LAT - 0.0052, LOOK_LAT + 0.0052
        SITE_NAME = f"ground station {_gs[0]}"
    if _TIME_ISO:
        _dt = datetime.fromisoformat(_TIME_ISO.replace("Z", "+00:00")).astimezone(timezone.utc)
        _BASE_Y, _BASE_M, _BASE_D, _BASE_H = _dt.year, _dt.month, _dt.day, _dt.hour
        _DATE_STR = _dt.strftime("%Y-%m-%d")
    TLE_TEXT = f"{_pairs[0][0]}\n{_pairs[0][1]}\n{_pairs[0][2]}"
    _OBS = Topos(f"{abs(LOOK_LAT)}{'N' if LOOK_LAT >= 0 else 'S'}",
                 f"{abs(LOOK_LNG)}{'E' if LOOK_LNG >= 0 else 'W'}")
    _ts = load.timescale(builtin=True)
    for _i, (_name, _l1, _l2) in enumerate(_pairs):
        _sat = EarthSatellite(_l1, _l2, _name, _ts)
        _t = _ts.utc(_BASE_Y, _BASE_M, _BASE_D, _BASE_H, 53, 0)
        _alt, _, _ = (_sat - _OBS).at(_t).altaz()
        if _alt.degrees > 10.0:
            TLE_TEXT = f"{_name}\n{_l1}\n{_l2}"
            break


def expected_angles(seed: str):
    ts = load.timescale(builtin=True)
    lines = TLE_TEXT.strip().splitlines()
    sat = EarthSatellite(lines[1], lines[2], lines[0], ts)
    random.seed(seed)
    sec = random.randint(0, 59)
    mins = random.randint(52, 54)
    t = ts.utc(_BASE_Y, _BASE_M, _BASE_D, _BASE_H, mins, sec)
    _hem = lambda v, p, n: f"{abs(v)}{p if v >= 0 else n}"
    ground = Topos(_hem(LOOK_LAT, "N", "S"), _hem(LOOK_LNG, "E", "W"))
    alt, az, _ = (sat - ground).at(t).altaz()
    tilt = 90.0 - alt.degrees          # 从卫星看向地面站的俯仰角
    heading = (az.degrees + 180.0) % 360.0
    return (_BASE_Y, _BASE_M, _BASE_D, _BASE_H, mins, sec), heading, tilt


def main():
    flag = os.environ.get("FLAG", "SATCTF{beckley_placeholder}")
    seed = os.environ.get("SEED", "0")
    (y, mo, d, h, mi, se), heading, tilt = expected_angles(seed)

    print("We've captured data from a satellite that shows a flag located at %s." % SITE_NAME)
    print("The image was taken on %s, at %02d:%02d:%02d UTC" % (_DATE_STR, h, mi, se))
    print("The satellite we used was:")
    print(TLE_TEXT)
    print("Compute the camera LookAt from the satellite toward %s" % SITE_NAME)
    print("(%s N/S, %s E/W) at that UTC time." % (LOOK_LAT, LOOK_LNG))
    print("Send:  heading,tilt   (degrees; tolerance heading +/-2, tilt +/-1)")
    print("Or:    lng,lat,range,tilt,heading   (Google Earth CAMERA order, range >= 250000 m)")
    sys.stdout.flush()

    line = sys.stdin.readline()
    if not line:
        return
    parts = line.replace(",", " ").split()
    try:
        vals = [float(x) for x in parts]
    except ValueError:
        print("Bad numbers. Keep Looking...")
        return
    for v in vals:
        if math.isnan(v) or math.isinf(v):
            print("Those aren't real numbers... Keep Looking...")
            return

    if len(vals) == 2:
        hd, tl = vals
        ok_geo = True
        rng = 430000.0
    elif len(vals) == 5:
        lng, lat, rng, tl, hd = vals
        ok_geo = (LNG_MIN < lng < LNG_MAX and LAT_MIN < lat < LAT_MAX and rng >= MIN_RANGE_M)
    else:
        print("Expected heading,tilt or lng,lat,range,tilt,heading. Keep Looking...")
        return

    alt1, alt2 = tilt - 1.0, tilt + 1.0
    az1, az2 = heading - 2.0, heading + 2.0
    # 方位角环绕处理
    if az1 < 0:
        ok_az = (hd >= az1 + 360.0) or (hd <= az2)
    elif az2 >= 360.0:
        ok_az = (hd >= az1) or (hd <= az2 - 360.0)
    else:
        ok_az = az1 <= hd <= az2
    ok_tl = alt1 <= tl <= alt2
    if ok_geo and ok_az and ok_tl and rng >= MIN_RANGE_M:
        print("CLICK FOR FLAG")
        print(flag)
    else:
        print("Keep Looking...")


if __name__ == "__main__":
    main()
