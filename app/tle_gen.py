"""全星座权威 TLE 真值源：30 颗星统一历元、统一 SGP4。

它是靶场内所有"基于卫星/地面站数据"的题目的唯一数据来源：
  - 服务端轨道引擎 app/orbit.py 从这里读 30 颗星；
  - HaaS 题容器（antenna / rbs_m2 / jackson / beckley / mission / nena / sunfun）
    通过 data/constellation.tle 与 data/groundstations.csv 拿到完全相同的星历和站址；
  - 选手下载的附件也是同一份文件，因此题目、内核、前端星图三者可互相独立复算。

LEO 10 颗由本地缓存的真实 ISS TLE 传播到冻结历元后派生（继承倾角/偏心率/阻力项）；
MEO 10 颗按 20200 km / 55° 中性导航轨道参数拟合；
GEO 10 颗按 35786 km 赤道同步轨道参数拟合（含 HaaS 2022 专用的 G08~G10），相位对齐配置文件里的固定经度。
所有卫星的 NORAD 编号为仿真编号，不是真实在轨编目。
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sgp4.api import Satrec, jday

from . import config

CONSTELLATION_TLE_PATH = config.DATA_DIR / "constellation.tle"
GROUNDSTATIONS_CSV_PATH = config.DATA_DIR / "groundstations.csv"

_EARTH_MU = config.EARTH_MU_KM3_S2
_RE = config.EARTH_RADIUS_KM
_REV_DAY = 86400.0 / (2.0 * math.pi)


def _checksum(line: str) -> int:
    return sum(1 if c == "-" else int(c) for c in line[:68] if c.isdigit() or c == "-") % 10


def _fmt_epoch(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    jan1 = datetime(dt.year, 1, 1, tzinfo=timezone.utc)
    doy = (dt - jan1).total_seconds() / 86400.0 + 1.0
    return f"{dt.year % 100:02d}{doy:013.8f}"[:14]


def _epoch_dt(epoch_str: str) -> datetime:
    yy = int(epoch_str[:2])
    year = 2000 + yy if yy < 57 else 1900 + yy
    jan1 = datetime(year, 1, 1, tzinfo=timezone.utc)
    return jan1 + timedelta(days=float(epoch_str[2:]) - 1.0)


# 以真实 ISS TLE 的字段布局为模板：只覆盖卫星编号/历元/根数，其余字段原样保留，
# 避免手工排 69 列时出现列位偏移导致 SGP4 报 decayed。
_L1_TEMPLATE = "1 25544U 98067A   26359.70258256  .00006352  00000+0  11918-3 0  9998"
_L2_TEMPLATE = "2 25544  51.6324  72.1812 0006647 167.1757 192.9402 15.49996160601443"


def _format_tle(satnum: int, epoch_str: str, inc_deg: float, raan_deg: float,
                ecc: float, argp_deg: float, ma_deg: float, n_rev_day: float,
                bstar_str: str = " 00000-0", ndot_str: str = " .00000000") -> tuple[str, str]:
    """按 ISS 模板字段位覆盖生成标准 69 列 TLE，重算校验位。

    bstar 严格占 53:61 共 8 列（NORAD 标准）；若多写一位会吃掉 62 列的
    ephem type '0'，部分 sgp4 构建会把 bstar 解析成 NaN。
    """
    assert len(bstar_str) == 8 and len(ndot_str) == 10 and len(epoch_str) == 14
    c1 = list(_L1_TEMPLATE[:68])
    c1[2:7] = list(f"{satnum:05d}")
    # 每颗仿真星必须有唯一国际编号（9:17）；否则 nena 等按 intl-designator
    # 排序恢复 flag 的题会把全部卫星折叠成同一把钥匙。
    if satnum >= 70000:
        c1[9:17] = list(f"26{satnum - 70000:03d}A  ")
    c1[18:32] = list(epoch_str)
    c1[33:43] = list(ndot_str)
    c1[53:61] = list(bstar_str)
    l1_body = "".join(c1)
    l1 = l1_body + str(_checksum(l1_body))

    c2 = list(_L2_TEMPLATE[:68])
    c2[2:7] = list(f"{satnum:05d}")
    c2[8:16] = list(f"{inc_deg:8.4f}")
    c2[17:25] = list(f"{raan_deg % 360.0:8.4f}")
    c2[26:33] = list(f"{int(round(ecc * 1e7)):07d}")
    c2[34:42] = list(f"{argp_deg % 360.0:8.4f}")
    c2[43:51] = list(f"{ma_deg % 360.0:8.4f}")
    c2[52:63] = list(f"{n_rev_day:11.8f}")
    l2_body = "".join(c2)
    l2 = l2_body + str(_checksum(l2_body))
    return l1, l2


def _propagate(l1: str, l2: str, when: datetime) -> tuple[float, float, float]:
    sat = Satrec.twoline2rv(l1, l2)
    jd, fr = jday(when.year, when.month, when.day, when.hour, when.minute,
                  when.second + when.microsecond / 1_000_000.0)
    err, r, _ = sat.sgp4(jd, fr)
    if err or r is None:
        raise RuntimeError(f"SGP4 failed: {err}")
    return r


def _fit_circular(satnum: int, epoch: datetime, epoch_str: str,
                  a_target_km: float, inc_deg: float, raan_deg: float,
                  u_target_deg: float, bstar_str: str = " 00000-0",
                  ndot_str: str = " .00000000") -> tuple[str, str]:
    """把目标圆轨道根数拟合成在历元时刻位置/半径都对齐的 TLE。

    SGP4 的 no_kozai 是 Kozai 平均运动，与开普勒平均运动差一个 J2 项；
    直接数值迭代比手推公式稳，并保证与内核 _gmst 旋转后的 ECEF 经度一致。
    """
    n = math.sqrt(_EARTH_MU / a_target_km ** 3) * 86400.0 / (2.0 * math.pi)
    ma = u_target_deg - raan_deg
    inc = math.radians(inc_deg)
    ci, si = math.cos(inc), math.sin(inc)
    for _ in range(12):
        l1, l2 = _format_tle(satnum, epoch_str, inc_deg, raan_deg, 0.0, 0.0, ma, n, bstar_str, ndot_str)
        r = _propagate(l1, l2, epoch)
        radius = math.sqrt(sum(c * c for c in r))
        # 半径误差 → 平均运动修正（a ∝ n^(-2/3)）
        n *= (radius / a_target_km) ** 1.5
        # 轨道面内相位角 u：以升交点方向和正交方向投影，避免高倾角时 atan2(y,x) 失真
        cos_o, sin_o = math.cos(math.radians(raan_deg)), math.sin(math.radians(raan_deg))
        x_node = cos_o * r[0] + sin_o * r[1]
        y_node = -sin_o * r[0] + cos_o * r[1]
        u_orb = math.degrees(math.atan2(y_node / ci, x_node)) if abs(ci) > 1e-6 else math.degrees(math.atan2(y_node, x_node))
        u_now = raan_deg + u_orb
        delta = (u_target_deg - u_now + 180.0) % 360.0 - 180.0
        ma = (ma + delta) % 360.0
        if abs(radius - a_target_km) < 0.05 and abs(delta) < 1e-4:
            break
    return _format_tle(satnum, epoch_str, inc_deg, raan_deg, 0.0, 0.0, ma, n, bstar_str, ndot_str)


def _gmst_deg(when: datetime) -> float:
    jd, fr = jday(when.year, when.month, when.day, when.hour, when.minute,
                  when.second + when.microsecond / 1_000_000.0)
    t = jd + fr - 2451545.0
    return (18.697374558 + 24.06570982441908 * t) % 24.0 * 15.0


def _sim_epoch() -> datetime:
    """星座 TLE 冻结历元 = 仿真起始时刻（与 RANGE_SIM_START_ISO 对齐）。"""
    if config.SIM_START_ISO:
        return datetime.fromisoformat(config.SIM_START_ISO.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime(2026, 11, 23, 1, 30, 0, tzinfo=timezone.utc)


def build_constellation_tle() -> tuple[str, list[dict]]:
    """返回 (TLE 文本, 元数据列表)，全部卫星按 config.CONSTELLATIONS 顺序。"""
    from . import orbit

    epoch = _sim_epoch()
    epoch_str = _fmt_epoch(epoch)
    l1_base, l2_base, _ = orbit.load_tle()
    # 教学仿真窗口为历元 ±30 天；ISS 的大气阻力项(bstar≈1.2e-4)向前外推会让
    # SGP4 判为轨道衰减并返回 NaN，故全星座统一置零阻力项，仅保留 J2 摄动。
    base_inc = float(l2_base[8:16])
    base_ecc = float("0." + l2_base[26:33].strip())
    base_argp = float(l2_base[34:42])
    base_n = float(l2_base[52:63])
    # 先取 ISS 在冻结历元的轨道面内相位，作为 LEO 0 号伴星的基准
    l1_tmp, l2_tmp = _format_tle(25544, epoch_str, base_inc, float(l2_base[17:25]),
                                 base_ecc, base_argp, float(l2_base[43:51]), base_n)
    r0 = _propagate(l1_tmp, l2_tmp, epoch)
    # 反解当前 u（相对升交点），10 颗 LEO 按面/相位偏移
    raan0 = float(l2_base[17:25])
    ci = math.cos(math.radians(base_inc))
    co, so = math.cos(math.radians(raan0)), math.sin(math.radians(raan0))
    xn, yn = co * r0[0] + so * r0[1], -so * r0[0] + co * r0[1]
    u0 = raan0 + math.degrees(math.atan2(yn / ci, xn))
    a_leo = (_EARTH_MU / (base_n * 2.0 * math.pi / 86400.0) ** 2) ** (1.0 / 3.0)

    lines: list[str] = []
    meta: list[dict] = []
    satnum = 70001
    for key in ("leo", "meo", "geo"):
        specs = config.CONSTELLATIONS[key]
        for spec in specs:
            if key == "leo":
                raan = raan0 + spec["raan_offset_deg"]
                u = u0 + spec["ma_offset_deg"]
                l1, l2 = _fit_circular(satnum, epoch, epoch_str, a_leo, base_inc,
                                       raan, u)
            elif key == "meo":
                d = config.ORBIT_DEFS["meo"]
                raan = float(d["raan_deg"]) + spec["raan_offset_deg"]
                u = float(d["phase_deg"]) + spec["ma_offset_deg"]
                l1, l2 = _fit_circular(satnum, epoch, epoch_str,
                                       _RE + float(d["alt_km"]),
                                       float(d["inclination_deg"]), raan, u)
            else:
                # ECEF 固定经度 → 历元时刻 ECI 经度 = lon + GMST(epoch)
                u = _gmst_deg(epoch) + float(spec["lon_deg"])
                l1, l2 = _fit_circular(satnum, epoch, epoch_str,
                                       _RE + float(config.ORBIT_DEFS["geo"]["alt_km"]),
                                       0.0, 0.0, u)
            # 名称行补足 CelesTrak 24 列：skyfield 1.18 只认 24 列名称行，
            # 否则 load.tle_file 会把 .name 解析成 None，导致 antenna/jackson/mission 找不到卫星
            lines.extend([f"{spec['id']:<24}", l1, l2])
            meta.append({"id": spec["id"], "orbit": key, "satnum": satnum,
                         "name": spec["id"], "l1": l1, "l2": l2})
            satnum += 1
    return "\n".join(lines) + "\n", meta


def _validate_tle(text: str, epoch: datetime) -> None:
    """生成后立即对历元 ±30 天做全星座传播自检，杜绝 NaN/衰减进入线上。"""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for i in range(0, len(lines), 3):
        sat = Satrec.twoline2rv(lines[i + 1], lines[i + 2])
        for days in (-30, 0, 30):
            dt = epoch + timedelta(days=days)
            jd, fr = jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
            err, r, _ = sat.sgp4(jd, fr)
            if err or r is None or any(math.isnan(c) for c in r):
                raise RuntimeError(f"TLE validation failed: {lines[i]} day={days} err={err}")


def write_data_files() -> dict:
    """生成/刷新所有题共用的数据源文件，返回路径字典。"""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    text, meta = build_constellation_tle()
    _validate_tle(text, _sim_epoch())
    # 必须 LF：skyfield 1.18 的 load.tle_file 在 CRLF 下会把名称行解析成 None
    with open(CONSTELLATION_TLE_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)

    # antenna / rbs_m2 的地面站文件：name,lat,lon（无表头，6 站）
    gs_lines = [f"{g['id']}-{g['label']},{g['lat_deg']},{g['lon_deg']}"
                for g in config.GROUND_STATIONS]
    with open(GROUNDSTATIONS_CSV_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(gs_lines) + "\n")

    return {
        "tle": CONSTELLATION_TLE_PATH,
        "groundstations": GROUNDSTATIONS_CSV_PATH,
        "epoch": _sim_epoch().isoformat(),
        "count": len(meta),
    }


def env() -> dict[str, str]:
    """题容器/附件生成器共用的数据注入环境变量。"""
    if not CONSTELLATION_TLE_PATH.exists() or not GROUNDSTATIONS_CSV_PATH.exists():
        write_data_files()
    return {
        "HAS_TLE_FILE": str(CONSTELLATION_TLE_PATH),
        "HAS_GS_FILE": str(GROUNDSTATIONS_CSV_PATH),
        "HAS_SIM_EPOCH": _sim_epoch().isoformat(),
    }


def load_constellation_tles() -> dict[str, tuple[str, str]]:
    if not CONSTELLATION_TLE_PATH.exists():
        write_data_files()
    lines = [ln.strip() for ln in CONSTELLATION_TLE_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return {lines[i]: (lines[i + 1], lines[i + 2]) for i in range(0, len(lines), 3)}


if __name__ == "__main__":
    info = write_data_files()
    print(info)
