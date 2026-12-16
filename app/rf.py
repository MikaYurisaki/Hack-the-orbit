"""无线对抗层：干扰机链路预算 + GNSS 导航电文欺骗。

物理链路（纪要「无线干扰与欺骗模拟」的落地）：
  - 干扰机按 EIRP 与自由空间损耗算出接收端干信比 J/S。
      上行压制：干扰机 → 目标星，对地面站 S 波段上行（2.2 GHz）的干信比；
      GNSS 压制：干扰机 → 接收机，对 L1 导航信号（-160 dBW）的干信比；
      J/S ≥ +3 dB 即压制成功。
  - GNSS 欺骗：截获导航电文（广播星历）→ 篡改卫星位置 / 钟差 → 地面
    接收机用被篡改星历做最小二乘定位，解算坐标整体偏离真实位置。
    接收机没有任何告警——这正是「地面算出的位置是错的」的含义。

被压制的卫星在 IP 层标记为 JAMMED：路由表、ping、nc 同步断链。
状态按队伍隔离，保存在本进程内（演示用），可 /api/rf/reset 清空。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from . import config, orbit

BAND_SBAND = "sband"
BAND_L1 = "l1"

WGS84_A_KM = config.EARTH_RADIUS_KM
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
WGS84_B_KM = WGS84_A_KM * (1.0 - WGS84_F)
WGS84_EP2 = (WGS84_A_KM ** 2 - WGS84_B_KM ** 2) / (WGS84_B_KM ** 2)

BANDS: dict[str, dict[str, Any]] = {
    BAND_SBAND: {
        "label": "S 波段上行 2.2 GHz",
        "short": "S",
        "freq_hz": 2.2e9,
        "kind": "uplink",
        "victim": "地面站上行信号",
    },
    BAND_L1: {
        "label": "GNSS L1 1.575 GHz",
        "short": "L1",
        "freq_hz": 1575.42e6,
        "kind": "gnss",
        "victim": "导航接收机 L1",
    },
}

# 链路预算假设（演示量级，文档里注明）。
GS_UPLINK_EIRP_DBW = 48.0   # 地面站上行 EIRP
GNSS_RX_POWER_DBW = -160.0  # 接收机收到的 L1 C/A 功率（约 -130 dBm）
JAM_THRESHOLD_DB = 3.0      # 压制门限：J/S ≥ +3 dB
GNSS_MASK_DEG = 5.0         # 接收机仰角遮蔽角
MAX_EIRP_DBW = 80.0
MAX_OFFSET_KM = 200.0
MAX_CLOCK_US = 100000.0

# GNSS 导航星座：4 轨道面 × 4 星，20200 km / 55°，西安上空稳定 ≥ 4 星可用。
GNSS_PLANES = 4
GNSS_PER_PLANE = 4
GNSS_ALT_KM = 20200.0
GNSS_INCL_DEG = 55.0
GNSS_EPOCH = "2026-01-01T00:00:00Z"

_SESSIONS: dict[int, dict[str, Any]] = {}


# ---------------------------------------------------------------------------
# 几何 / 链路预算
# ---------------------------------------------------------------------------

def geodetic_to_ecef(lat_deg: float, lon_deg: float, alt_km: float = 0.0) -> tuple[float, float, float]:
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    sl, cl = math.sin(lat), math.cos(lat)
    n = WGS84_A_KM / math.sqrt(1.0 - WGS84_E2 * sl * sl)
    x = (n + alt_km) * cl * math.cos(lon)
    y = (n + alt_km) * cl * math.sin(lon)
    z = (n * (1.0 - WGS84_E2) + alt_km) * sl
    return x, y, z


def ecef_to_geodetic(x: float, y: float, z: float) -> dict[str, float]:
    """Bowring 近似，精度优于 1 cm，足够显示定位漂移。"""
    p = math.hypot(x, y)
    if p < 1e-9:
        return {"lat": 90.0 if z >= 0 else -90.0, "lon": 0.0,
                "alt_km": abs(z) - WGS84_B_KM}
    theta = math.atan2(z * WGS84_A_KM, p * WGS84_B_KM)
    st, ct = math.sin(theta), math.cos(theta)
    lat = math.atan2(
        z + WGS84_EP2 * WGS84_B_KM * st ** 3,
        p - WGS84_E2 * WGS84_A_KM * ct ** 3,
    )
    n = WGS84_A_KM / math.sqrt(1.0 - WGS84_E2 * math.sin(lat) ** 2)
    alt = p / math.cos(lat) - n
    return {"lat": math.degrees(lat), "lon": math.degrees(math.atan2(y, x)), "alt_km": alt}


def fspl_db(distance_km: float, freq_hz: float) -> float:
    """自由空间损耗：92.45 + 20log10(d_km) + 20log10(f_GHz)。"""
    return 20.0 * math.log10(max(distance_km, 1e-3)) + 20.0 * math.log10(freq_hz / 1e9) + 92.45


def dist_km(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def _elevation_deg(rec_ecef: tuple[float, float, float], sat_ecef: tuple[float, float, float],
                   lat_deg: float, lon_deg: float) -> float:
    dx, dy, dz = (sat_ecef[i] - rec_ecef[i] for i in range(3))
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    sl, cl = math.sin(lat), math.cos(lat)
    so, co = math.sin(lon), math.cos(lon)
    up = cl * co * dx + cl * so * dy + sl * dz
    east = -so * dx + co * dy
    north = -sl * co * dx - sl * so * dy + cl * dz
    return math.degrees(math.atan2(up, math.hypot(east, north)))


def _enu_unit(lat_deg: float, lon_deg: float) -> tuple[tuple[float, float, float], ...]:
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    sl, cl = math.sin(lat), math.cos(lat)
    so, co = math.sin(lon), math.cos(lon)
    north = (-sl * co, -sl * so, cl)
    east = (-so, co, 0.0)
    up = (cl * co, cl * so, sl)
    return north, east, up


def enu_to_ecef(lat_deg: float, lon_deg: float,
                north_km: float, east_km: float, up_km: float) -> tuple[float, float, float]:
    n, e, u = _enu_unit(lat_deg, lon_deg)
    return tuple(n[i] * north_km + e[i] * east_km + u[i] * up_km for i in range(3))  # type: ignore[return-value]


def ecef_to_enu(lat_deg: float, lon_deg: float,
                delta_ecef: tuple[float, float, float]) -> dict[str, float]:
    n, e, u = _enu_unit(lat_deg, lon_deg)
    return {
        "north_km": sum(n[i] * delta_ecef[i] for i in range(3)),
        "east_km": sum(e[i] * delta_ecef[i] for i in range(3)),
        "up_km": sum(u[i] * delta_ecef[i] for i in range(3)),
    }


# ---------------------------------------------------------------------------
# GNSS 星座与最小二乘定位
# ---------------------------------------------------------------------------

def _build_gnss_birds() -> list[orbit.OrbitEngine]:
    birds: list[orbit.OrbitEngine] = []
    count = 0
    for plane in range(GNSS_PLANES):
        raan = plane * (360.0 / GNSS_PLANES)
        for slot in range(GNSS_PER_PLANE):
            count += 1
            phase = (slot * (360.0 / GNSS_PER_PLANE) + plane * 37.0) % 360.0
            definition = {
                "mode": "circular",
                "alt_km": GNSS_ALT_KM,
                "inclination_deg": GNSS_INCL_DEG,
                "raan_deg": raan,
                "phase_deg": phase,
                "epoch": GNSS_EPOCH,
                "min_elev_deg": GNSS_MASK_DEG,
                "loss_floor": 0.005,
                "loss_slope": 0.03,
            }
            bird = orbit.OrbitEngine("meo", definition=definition, name=f"GNSS-{count:02d}")
            bird.sat_id = f"GN-{count:02d}"
            birds.append(bird)
    return birds


GNSS_BIRDS: list[orbit.OrbitEngine] = _build_gnss_birds()


def _solve4(a: list[list[float]], b: list[float]) -> list[float] | None:
    """4×4 高斯消元（列主元）。"""
    m = [list(a[i]) + [b[i]] for i in range(4)]
    for col in range(4):
        pivot = max(range(col, 4), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        pv = m[col][col]
        for j in range(col, 5):
            m[col][j] /= pv
        for r in range(4):
            if r == col:
                continue
            factor = m[r][col]
            for j in range(col, 5):
                m[r][j] -= factor * m[col][j]
    return [m[i][4] for i in range(4)]


def _invert4(a: list[list[float]]) -> list[list[float]] | None:
    cols = []
    for i in range(4):
        e = [1.0 if r == i else 0.0 for r in range(4)]
        col = _solve4(a, e)
        if col is None:
            return None
        cols.append(col)
    return [[cols[j][i] for j in range(4)] for i in range(4)]


def _solve_position(rows: list[dict], iters: int = 25) -> dict[str, Any] | None:
    """单点定位最小二乘：未知量 (x, y, z, 钟差 km)。"""
    if len(rows) < 4:
        return None
    x = [0.0, 0.0, config.EARTH_RADIUS_KM, 0.0]
    last_h: list[list[float]] = []
    for step in range(iters):
        h: list[list[float]] = []
        f: list[float] = []
        for row in rows:
            px, py, pz = row["broadcast_ecef"]
            dx, dy, dz = x[0] - px, x[1] - py, x[2] - pz
            d = math.sqrt(dx * dx + dy * dy + dz * dz) or 1e-9
            h.append([dx / d, dy / d, dz / d, 1.0])
            f.append(d + x[3] - float(row["rho_km"]))
        normal = [[sum(row[i] * row[j] for row in h) for j in range(4)] for i in range(4)]
        rhs = [-sum(row[i] * fi for row, fi in zip(h, f)) for i in range(4)]
        delta = _solve4(normal, rhs)
        if delta is None:
            return None
        x = [x[i] + delta[i] for i in range(4)]
        last_h = h
        if max(abs(v) for v in delta) < 1e-9:
            break
    inv = _invert4([[sum(r[i] * r[j] for r in last_h) for j in range(4)] for i in range(4)])
    dop = None
    if inv is not None and all(inv[i][i] >= 0 for i in range(4)):
        dop = {
            "pdop": round(math.sqrt(max(0.0, inv[0][0] + inv[1][1] + inv[2][2])), 2),
            "tdop": round(math.sqrt(max(0.0, inv[3][3])), 2),
        }
    return {"ecef_km": x[:3], "clock_bias_km": x[3], "iterations": step + 1, "dop": dop}


def gnss_visible(when: datetime, lat_deg: float, lon_deg: float) -> tuple[tuple[float, float, float], list[dict]]:
    rec = geodetic_to_ecef(lat_deg, lon_deg, 0.0)
    rows: list[dict] = []
    for bird in GNSS_BIRDS:
        pos = bird._state(when)[0]
        elev = _elevation_deg(rec, pos, lat_deg, lon_deg)
        if elev < GNSS_MASK_DEG:
            continue
        rows.append({
            "id": bird.sat_id,
            "ecef": pos,
            "elev_deg": elev,
            "range_km": dist_km(rec, pos),
        })
    return rec, rows


# ---------------------------------------------------------------------------
# 会话状态（按队伍隔离）
# ---------------------------------------------------------------------------

def session(tid: int | None) -> dict[str, Any]:
    key = int(tid) if tid is not None else 0
    return _SESSIONS.setdefault(key, {"jammer": None, "spoof": None})


def reset(tid: int | None = None) -> None:
    if tid is None:
        _SESSIONS.clear()
    else:
        _SESSIONS.pop(int(tid) if tid is not None else 0, None)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _num(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(out) or math.isinf(out):
        return default
    return out


def set_jammer(tid: int | None, *, on: bool = True, band: str = BAND_SBAND,
               target: str | None = None, eirp_dbw: float = 60.0,
               lat: float | None = None, lon: float | None = None) -> dict[str, Any]:
    sess = session(tid)
    if not on:
        sess["jammer"] = None
        return {"ok": True, "jammer": None}
    band = band if band in BANDS else BAND_SBAND
    prev = sess.get("jammer") or {}
    sess["jammer"] = {
        "band": band,
        "target": target if target else prev.get("target"),
        "eirp_dbw": round(_clamp(_num(eirp_dbw, 60.0), 0.0, MAX_EIRP_DBW), 2),
        "lat": round(_clamp(_num(lat, config.GS_LAT_DEG), -90.0, 90.0), 5),
        "lon": round(_clamp(_num(lon, config.GS_LON_DEG), -180.0, 180.0), 5),
    }
    return {"ok": True, "jammer": sess["jammer"]}


def set_spoof(tid: int | None, *, on: bool = True,
              north_km: float = 0.0, east_km: float = 0.0, up_km: float = 0.0,
              clock_bias_us: float = 0.0,
              lat: float | None = None, lon: float | None = None) -> dict[str, Any]:
    sess = session(tid)
    if not on:
        sess["spoof"] = None
        return {"ok": True, "spoof": None}
    prev = sess.get("spoof") or {}
    sess["spoof"] = {
        "north_km": round(_clamp(_num(north_km, 0.0), -MAX_OFFSET_KM, MAX_OFFSET_KM), 4),
        "east_km": round(_clamp(_num(east_km, 0.0), -MAX_OFFSET_KM, MAX_OFFSET_KM), 4),
        "up_km": round(_clamp(_num(up_km, 0.0), -MAX_OFFSET_KM, MAX_OFFSET_KM), 4),
        "clock_bias_us": round(_clamp(_num(clock_bias_us, 0.0), -MAX_CLOCK_US, MAX_CLOCK_US), 3),
        "lat": round(_clamp(_num(lat, prev.get("lat", config.GS_LAT_DEG)), -90.0, 90.0), 5),
        "lon": round(_clamp(_num(lon, prev.get("lon", config.GS_LON_DEG)), -180.0, 180.0), 5),
    }
    return {"ok": True, "spoof": sess["spoof"]}


# ---------------------------------------------------------------------------
# 干扰评估
# ---------------------------------------------------------------------------

def assess_uplink_jam(jammer: dict[str, Any], sat_ecef_km: tuple[float, float, float]) -> dict[str, Any]:
    """上行压制：干扰机与地面站都打向同一颗星，干信比 = ΔEIRP + Δ路径损耗。"""
    freq = BANDS[BAND_SBAND]["freq_hz"]
    jam_ecef = geodetic_to_ecef(float(jammer["lat"]), float(jammer["lon"]), 0.0)
    gs_ecef = orbit._gs_ecef()
    d_jam = dist_km(jam_ecef, sat_ecef_km)
    d_gs = dist_km(gs_ecef, sat_ecef_km)
    jam_rx = float(jammer["eirp_dbw"]) - fspl_db(d_jam, freq)
    sig_rx = GS_UPLINK_EIRP_DBW - fspl_db(d_gs, freq)
    js_db = jam_rx - sig_rx
    suppressed = js_db >= JAM_THRESHOLD_DB
    return {
        "band": BAND_SBAND,
        "freq_mhz": round(freq / 1e6, 1),
        "eirp_dbw": round(float(jammer["eirp_dbw"]), 2),
        "distance_km": round(d_jam, 1),
        "fspl_db": round(fspl_db(d_jam, freq), 2),
        "jam_rx_dbw": round(jam_rx, 2),
        "signal_eirp_dbw": GS_UPLINK_EIRP_DBW,
        "signal_distance_km": round(d_gs, 1),
        "signal_fspl_db": round(fspl_db(d_gs, freq), 2),
        "signal_rx_dbw": round(sig_rx, 2),
        "js_db": round(js_db, 2),
        "threshold_db": JAM_THRESHOLD_DB,
        "margin_db": round(js_db - JAM_THRESHOLD_DB, 2),
        "suppressed": bool(suppressed),
        "verdict": "压制成功" if suppressed else "压制不足",
    }


def assess_gnss_jam(jammer: dict[str, Any], rec_ecef: tuple[float, float, float]) -> dict[str, Any]:
    """GNSS 压制：干扰机到接收机的电平对比 L1 信号功率 -160 dBW。"""
    freq = BANDS[BAND_L1]["freq_hz"]
    jam_ecef = geodetic_to_ecef(float(jammer["lat"]), float(jammer["lon"]), 0.0)
    d = max(dist_km(jam_ecef, rec_ecef), 0.05)
    jam_rx = float(jammer["eirp_dbw"]) - fspl_db(d, freq)
    js_db = jam_rx - GNSS_RX_POWER_DBW
    suppressed = js_db >= JAM_THRESHOLD_DB
    return {
        "band": BAND_L1,
        "freq_mhz": round(freq / 1e6, 1),
        "eirp_dbw": round(float(jammer["eirp_dbw"]), 2),
        "distance_km": round(d, 3),
        "fspl_db": round(fspl_db(d, freq), 2),
        "jam_rx_dbw": round(jam_rx, 2),
        "signal_rx_dbw": GNSS_RX_POWER_DBW,
        "js_db": round(js_db, 2),
        "threshold_db": JAM_THRESHOLD_DB,
        "margin_db": round(js_db - JAM_THRESHOLD_DB, 2),
        "suppressed": bool(suppressed),
        "verdict": "压制成功" if suppressed else "压制不足",
    }


# ---------------------------------------------------------------------------
# GNSS 解算（含欺骗）
# ---------------------------------------------------------------------------

def gnss_state(tid: int | None, when: datetime) -> dict[str, Any]:
    sess = session(tid)
    spoof = sess.get("spoof")
    jammer = sess.get("jammer")
    if jammer and jammer.get("band") != BAND_L1:
        jammer = None
    rec_lat = float(spoof["lat"]) if spoof else config.GS_LAT_DEG
    rec_lon = float(spoof["lon"]) if spoof else config.GS_LON_DEG
    rec_true, birds = gnss_visible(when, rec_lat, rec_lon)

    jam = assess_gnss_jam(jammer, rec_true) if jammer else None
    jammed = bool(jam and jam["suppressed"])

    # 星历篡改：广播位置整体加 Δ（ENU 在接收机处换算成 ECEF），钟差另算。
    delta = (0.0, 0.0, 0.0)
    clock_km = 0.0
    if spoof:
        delta = enu_to_ecef(rec_lat, rec_lon,
                            float(spoof["north_km"]), float(spoof["east_km"]),
                            float(spoof["up_km"]))
        clock_km = float(spoof["clock_bias_us"]) * 1e-6 * config.SPEED_OF_LIGHT_KM_S

    rows = []
    for bird in birds:
        pos = bird["ecef"]
        broadcast = (pos[0] + delta[0], pos[1] + delta[1], pos[2] + delta[2])
        rho = dist_km(rec_true, pos) + clock_km
        rows.append({"id": bird["id"], "broadcast_ecef": broadcast, "rho_km": rho})

    state = "JAMMED" if jammed else "NO_FIX"
    solved = None if jammed else _solve_position(rows)
    reported = None
    error = None
    if solved is not None:
        rep_ecef = tuple(solved["ecef_km"])
        err_vec = tuple(rep_ecef[i] - rec_true[i] for i in range(3))
        enu = ecef_to_enu(rec_lat, rec_lon, err_vec)  # type: ignore[arg-type]
        err_total_m = dist_km(rep_ecef, rec_true) * 1000.0  # type: ignore[arg-type]
        geo = ecef_to_geodetic(*rep_ecef)  # type: ignore[arg-type]
        reported = {
            "lat": round(geo["lat"], 7),
            "lon": round(geo["lon"], 7),
            "alt_km": round(geo["alt_km"], 4),
            "ecef_km": [round(v, 4) for v in rep_ecef],
        }
        error = {
            "total_m": round(err_total_m, 1),
            "north_m": round(enu["north_km"] * 1000.0, 1),
            "east_m": round(enu["east_km"] * 1000.0, 1),
            "up_m": round(enu["up_km"] * 1000.0, 1),
        }
        clock_bias_m = solved["clock_bias_km"] * 1000.0
        state = "SPOOFED" if (spoof and (err_total_m > 1.0 or abs(clock_bias_m) > 1.0)) else "LOCKED"
    else:
        clock_bias_m = 0.0

    true_geo = ecef_to_geodetic(*rec_true)
    return {
        "receiver": {
            "lat": round(rec_lat, 5), "lon": round(rec_lon, 5),
            "alt_km": round(true_geo["alt_km"], 4),
        },
        "state": state,
        "visible_count": len(birds),
        "birds": [
            {"id": b["id"], "elev_deg": round(b["elev_deg"], 1),
             "range_km": round(b["range_km"], 1)}
            for b in birds
        ],
        "reported": reported,
        "error": error,
        "clock_bias_m": round(clock_bias_m, 1),
        "dop": solved["dop"] if solved else None,
        "jamming": jam,
        "spoof": spoof,
    }


# ---------------------------------------------------------------------------
# 汇总状态
# ---------------------------------------------------------------------------

def _sat_nodes(snapshot: dict) -> list[dict]:
    return [n for n in (snapshot.get("nodes") or []) if n.get("ecef_km")]


def jammed_satellites(tid: int | None, snapshot: dict) -> set[str]:
    sess = session(tid)
    jammer = sess.get("jammer")
    if not jammer or jammer.get("band") != BAND_SBAND or not jammer.get("target"):
        return set()
    node = next((n for n in _sat_nodes(snapshot) if n.get("id") == jammer["target"]), None)
    if node is None:
        return set()
    res = assess_uplink_jam(jammer, tuple(node["ecef_km"]))
    return {str(node["id"])} if res["suppressed"] else set()


def status(tid: int | None, snapshot: dict | None = None,
           when: datetime | None = None) -> dict[str, Any]:
    if when is None:
        ts = (snapshot or {}).get("ts")
        when = datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else datetime.now(timezone.utc)
    sess = session(tid)
    jammer = sess.get("jammer")
    nodes = _sat_nodes(snapshot or {})
    assessment = None
    jammed: list[str] = []
    sats = []
    for n in nodes:
        sid = str(n["id"])
        sats.append({
            "id": sid,
            "label": n.get("label") or sid,
            "orbit": n.get("orbit") or "",
            "visible": bool(n.get("visible")),
            "elevation_deg": round(float(n.get("elevation_deg") or 0.0), 1),
            "jammed": False,
        })
    if jammer and jammer.get("band") == BAND_SBAND and jammer.get("target"):
        node = next((n for n in nodes if str(n["id"]) == jammer["target"]), None)
        if node is not None:
            assessment = assess_uplink_jam(jammer, tuple(node["ecef_km"]))
            assessment["target"] = str(node["id"])
            assessment["target_label"] = node.get("label") or str(node["id"])
            if assessment["suppressed"]:
                jammed.append(str(node["id"]))
    for s in sats:
        if s["id"] in jammed:
            s["jammed"] = True
    return {
        "ok": True,
        "ts": when.isoformat(),
        "threshold_db": JAM_THRESHOLD_DB,
        "gs": {"lat": config.GS_LAT_DEG, "lon": config.GS_LON_DEG},
        "bands": {k: {"label": v["label"], "freq_mhz": round(v["freq_hz"] / 1e6, 1),
                      "kind": v["kind"], "victim": v["victim"]} for k, v in BANDS.items()},
        "jammer": jammer,
        "assessment": assessment,
        "jammed_sats": jammed,
        "sats": sats,
        "gnss": gnss_state(tid, when),
    }
