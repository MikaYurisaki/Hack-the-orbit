"""轨道与链路解算：轨道模型 -> 可见性、斜距、AOS/LOS、多普勒、ISL 路由。

这是唯一的物理真相源。链路代理、靶标服务和 Web 态势都读取同一个 metrics() 结果。
LEO 使用真实 TLE/SGP4，MEO 使用解析圆轨道，GEO 使用固定经度轨道；三者都拥有
多颗卫星，每颗卫星对应一个独立靶场题实例。
"""

from __future__ import annotations

import heapq
import math
import urllib.request
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta, timezone

from sgp4.api import Satrec, jday

from . import config

FALLBACK_TLE = """ISS (ZARYA)
1 25544U 98067A   26001.00000000  .00016717  00000+0  10270-3 0  9990
2 25544  51.6401 183.1234 0005000  90.0000 270.0000 15.50000000450000
"""

CELESTRAK_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE"

# 雷达搜索区的低仰角门限：比直连门限低 20°，用来预告即将进入直连窗口的卫星。
RADAR_MIN_ELEV_DEG = -10.0

_TLE_CACHE: tuple[str, str, bool] | None = None


def _coverage_angle(rs_km: float, min_elev_deg: float) -> float:
    """解 tan ε = (cos λ - Re/Rs) / sin λ，返回地心角 λ（弧度）。"""
    ratio = config.EARTH_RADIUS_KM / rs_km
    eps = math.radians(min_elev_deg)
    lo, hi = 1e-6, math.pi / 2 - 1e-4
    for _ in range(60):
        mid = (lo + hi) / 2
        f = math.cos(mid) - ratio - math.tan(eps) * math.sin(mid)
        f_lo = math.cos(lo) - ratio - math.tan(eps) * math.sin(lo)
        if f_lo * f <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def load_tle(timeout: float = 5.0) -> tuple[str, str, bool]:
    """优先拉取最新 ISS TLE，失败则用本地缓存。返回 (line1, line2, 是否在线获取)。"""
    global _TLE_CACHE
    if _TLE_CACHE is not None:
        return _TLE_CACHE
    cached = config.DATA_DIR / "iss.tle"
    try:
        with urllib.request.urlopen(CELESTRAK_URL, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "ignore").strip()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if len(lines) >= 3 and lines[0].upper().startswith("ISS"):
            cached.write_text("\n".join(lines[:3]) + "\n", encoding="utf-8")
            _TLE_CACHE = (lines[1], lines[2], True)
            return _TLE_CACHE
    except Exception:
        pass

    if cached.exists():
        lines = [ln.strip() for ln in cached.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if len(lines) >= 3:
            _TLE_CACHE = (lines[1], lines[2], False)
            return _TLE_CACHE

    lines = [ln.strip() for ln in FALLBACK_TLE.splitlines() if ln.strip()]
    _TLE_CACHE = (lines[1], lines[2], False)
    return _TLE_CACHE


def _gmst(jd_ut1: float) -> float:
    t = jd_ut1 - 2451545.0
    return math.radians((18.697374558 + 24.06570982441908 * t) % 24.0 * 15.0)


def _gs_ecef() -> tuple[float, float, float]:
    lat = math.radians(config.GS_LAT_DEG)
    lon = math.radians(config.GS_LON_DEG)
    f = 1.0 / 298.257223563
    n = config.EARTH_RADIUS_KM / math.sqrt(1.0 - f * (2.0 - f) * math.sin(lat) ** 2)
    h = config.GS_ALT_KM
    x = (n + h) * math.cos(lat) * math.cos(lon)
    y = (n + h) * math.cos(lat) * math.sin(lon)
    z = (n * (1.0 - f) ** 2 + h) * math.sin(lat)
    return x, y, z


def _tle_checksum(line: str) -> int:
    total = 0
    for ch in line[:68]:
        if ch.isdigit():
            total += int(ch)
        elif ch == "-":
            total += 1
    return total % 10


def _derive_tle(base: str, satnum: int, raan_deg: float | None = None,
                ma_deg: float | None = None) -> str:
    """从 ISS TLE 派生伴星：只改星号、RAAN、平近点角，其余轨道要素继承。"""
    chars = list(base[:68])
    chars[2:7] = f"{satnum:05d}"
    if raan_deg is not None:
        chars[17:25] = f"{raan_deg % 360.0:8.4f}"[:8]
    if ma_deg is not None:
        chars[43:51] = f"{ma_deg % 360.0:8.4f}"[:8]
    body = "".join(chars)
    return body + str(_tle_checksum(body))


@dataclass
class LinkMetrics:
    ts: str
    orbit: str
    orbit_label: str
    satellite: str
    elevation_deg: float
    azimuth_deg: float
    range_km: float
    range_rate_km_s: float
    delay_one_way_ms: float
    doppler_hz: float
    loss_probability: float
    visible: bool
    sat_ecef_unit: tuple[float, float, float]
    sat_ecef_km: tuple[float, float, float]
    tle_fetched: bool
    data_source: str
    # 星座字段
    satellite_id: str = ""
    satellites: list = field(default_factory=list)
    handover_seq: int = 0
    handover: dict = field(default_factory=dict)
    next_satellite: dict = field(default_factory=dict)
    # 星-题-路由字段
    challenge: str = ""
    challenge_title: str = ""
    target_family: str = ""
    target_satellite_id: str = ""
    target_satellite: str = ""
    payload: str = ""
    route: list = field(default_factory=list)
    route_hops: int = 0
    isl_distance_km: float = 0.0
    isl_delay_ms: float = 0.0
    isl_loss_per_hop: float = 0.004
    total_one_way_ms: float = 0.0
    routes: dict = field(default_factory=dict)
    challenge_routes: dict = field(default_factory=dict)
    # 接触窗口：本轨道当前接入星是否可用、共几颗可见、目标星路由状态。
    route_status: str = "ok"
    visible_count: int = 0
    target_visible: bool = False
    target_elevation_deg: float = -90.0
    # 地面站覆盖区：由轨道高度与最低仰角几何解出，前端据此画出可见范围。
    coverage: dict = field(default_factory=dict)
    inclination_deg: float = 0.0

    def as_dict(self) -> dict:
        d = asdict(self)
        d["sat_ecef_unit"] = list(self.sat_ecef_unit)
        d["sat_ecef_km"] = list(self.sat_ecef_km)
        return d


class OrbitEngine:
    """单颗星的轨道传播器。所有轨道模式共用同一套 metrics() 输出。"""

    def __init__(self, key: str, definition: dict | None = None, name: str | None = None,
                 tle: tuple[str, str] | None = None, tle_fetched: bool | None = None) -> None:
        if definition is None and key not in config.ORBIT_DEFS:
            raise KeyError(f"unknown orbit: {key}")
        self.key = key
        self.definition = definition or config.ORBIT_DEFS[key]
        self.mode = self.definition["mode"]
        self.satellite_name = name or self.definition["label"]
        self.sat_id = key
        self.spec: dict = {}
        self.min_elev = float(self.definition.get("min_elev_deg", config.MIN_ELEV_DEG))
        self.loss_floor = float(self.definition.get("loss_floor", 0.01))
        self.loss_slope = float(self.definition.get("loss_slope", 0.08))
        self.tle_fetched = False
        self.satrec: Satrec | None = None
        if self.mode == "sgp4":
            if tle is not None:
                line1, line2 = tle
                self.tle_fetched = bool(tle_fetched)
            else:
                line1, line2, fetched = load_tle()
                self.tle_fetched = fetched
            self.satrec = Satrec.twoline2rv(line1, line2)
        elif self.mode == "fixed_longitude":
            self.longitude = math.radians(float(self.definition["lon_deg"]))
            self.alt_km = float(self.definition["alt_km"])
            self.orbit_radius = config.EARTH_RADIUS_KM + self.alt_km
        elif self.mode == "circular":
            self.alt_km = float(self.definition["alt_km"])
            self.inclination = math.radians(float(self.definition["inclination_deg"]))
            self.raan = math.radians(float(self.definition["raan_deg"]))
            self.phase = math.radians(float(self.definition["phase_deg"]))
            self.epoch = datetime.fromisoformat(
                self.definition["epoch"].replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            self.semi_major = config.EARTH_RADIUS_KM + self.alt_km
            self.mean_motion = math.sqrt(
                config.EARTH_MU_KM3_S2 / self.semi_major ** 3
            )
        else:
            raise ValueError(f"unsupported orbit mode: {self.mode}")

        self.gs = _gs_ecef()
        self._gs_unit = self._unit(self.gs)
        self._start_real = datetime.now(timezone.utc)
        self._sim_start: datetime | None = None
        if config.SIM_START_ISO:
            self._sim_start = datetime.fromisoformat(
                config.SIM_START_ISO.replace("Z", "+00:00")
            ).astimezone(timezone.utc)

    def sim_now(self) -> datetime:
        """真实时间按倍率映射为仿真时间，便于课堂快速演示完整过境。"""
        real = datetime.now(timezone.utc)
        base = self._sim_start or self._start_real
        if self._sim_start is not None and config.SIM_SPEED == 1.0:
            return base
        if config.SIM_SPEED == 1.0:
            return real
        return base + (real - self._start_real) * config.SIM_SPEED

    @staticmethod
    def _unit(vec: tuple[float, float, float]) -> tuple[float, float, float]:
        norm = math.sqrt(sum(c * c for c in vec)) or 1.0
        return tuple(c / norm for c in vec)  # type: ignore[return-value]

    @staticmethod
    def _jday(when: datetime) -> tuple[float, float]:
        when = when.astimezone(timezone.utc)
        return jday(when.year, when.month, when.day, when.hour, when.minute,
                    when.second + when.microsecond / 1_000_000.0)

    def _circular_state(self, when: datetime) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        dt = (when - self.epoch).total_seconds()
        u = self.phase + self.mean_motion * dt
        ci, si = math.cos(self.inclination), math.sin(self.inclination)
        cr, sr = math.cos(self.raan), math.sin(self.raan)

        x0 = self.semi_major * math.cos(u)
        y0 = self.semi_major * math.sin(u)
        vx0 = -self.semi_major * self.mean_motion * math.sin(u)
        vy0 = self.semi_major * self.mean_motion * math.cos(u)

        y1, z1 = y0 * ci, y0 * si
        vy1, vz1 = vy0 * ci, vy0 * si

        x = x0 * cr - y1 * sr
        y = x0 * sr + y1 * cr
        vx = vx0 * cr - vy1 * sr
        vy = vx0 * sr + vy1 * cr
        return (x, y, z1), (vx, vy, vz1)

    def _fixed_longitude_state(self, when: datetime) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        jd, fr = self._jday(when)
        g = _gmst(jd + fr)
        cg, sg = math.cos(g), math.sin(g)
        ex = self.orbit_radius * math.cos(self.longitude)
        ey = self.orbit_radius * math.sin(self.longitude)
        # ECI = Rz(g) * ECEF，使下游的 ECI->ECEF 旋转后得到固定经度。
        rx = cg * ex - sg * ey
        ry = sg * ex + cg * ey
        gdot = config.EARTH_ROTATION_RAD_S
        vx = gdot * (-sg * ex - cg * ey)
        vy = gdot * (cg * ex - sg * ey)
        return (rx, ry, 0.0), (vx, vy, 0.0)

    def _state(self, when: datetime) -> tuple[tuple[float, float, float], tuple[float, float, float], float]:
        jd, fr = self._jday(when)
        if self.mode == "sgp4":
            assert self.satrec is not None
            err, r, v = self.satrec.sgp4(jd, fr)
            if err or r is None or v is None:
                raise RuntimeError(f"SGP4 propagation failed: {err}")
            eci_r, eci_v = tuple(r), tuple(v)
        elif self.mode == "circular":
            eci_r, eci_v = self._circular_state(when)
        else:
            eci_r, eci_v = self._fixed_longitude_state(when)

        g = _gmst(jd + fr)
        cg, sg = math.cos(g), math.sin(g)
        rx = cg * eci_r[0] + sg * eci_r[1]
        ry = -sg * eci_r[0] + cg * eci_r[1]
        rz = eci_r[2]
        omega = config.EARTH_ROTATION_RAD_S
        vx = cg * eci_v[0] + sg * eci_v[1] + omega * ry
        vy = -sg * eci_v[0] + cg * eci_v[1] - omega * rx
        vz = eci_v[2]
        return (rx, ry, rz), (vx, vy, vz), jd + fr

    def metrics(self, when: datetime | None = None) -> LinkMetrics:
        when = when or self.sim_now()
        (sx, sy, sz), (vx, vy, vz), _ = self._state(when)
        dx, dy, dz = sx - self.gs[0], sy - self.gs[1], sz - self.gs[2]
        rng = math.sqrt(dx * dx + dy * dy + dz * dz)
        if rng <= 0:
            raise RuntimeError("zero range")

        lat = math.radians(config.GS_LAT_DEG)
        lon = math.radians(config.GS_LON_DEG)
        sl, cl = math.sin(lat), math.cos(lat)
        so, co = math.sin(lon), math.cos(lon)
        east = -so * dx + co * dy
        north = -sl * co * dx - sl * so * dy + cl * dz
        up = cl * co * dx + cl * so * dy + sl * dz
        horizontal = math.sqrt(east * east + north * north)
        elev = math.degrees(math.atan2(up, horizontal))
        az = math.degrees(math.atan2(east, north)) % 360.0
        range_rate = (dx * vx + dy * vy + dz * vz) / rng
        delay_ms = rng / config.SPEED_OF_LIGHT_KM_S * 1000.0
        doppler = -(range_rate * 1000.0 / 299_792_458.0) * config.UPLINK_FREQ_HZ
        loss = min(0.35, self.loss_floor + max(0.0, (25.0 - elev) / 25.0) * self.loss_slope)
        visible = elev >= self.min_elev

        if self.sat_id and self.mode == "sgp4":
            source = "星座 TLE · SGP4"
        elif self.mode == "sgp4":
            source = "CelesTrak TLE" if self.tle_fetched else "本地缓存 TLE"
        else:
            source = "解析轨道模型"

        spec = self.spec or {}
        return LinkMetrics(
            ts=when.isoformat(),
            orbit=self.key,
            orbit_label=config.ORBIT_DEFS[self.key]["label"],
            satellite=self.satellite_name,
            elevation_deg=round(elev, 3),
            azimuth_deg=round(az, 3),
            range_km=round(rng, 3),
            range_rate_km_s=round(range_rate, 6),
            delay_one_way_ms=round(delay_ms, 3),
            doppler_hz=round(doppler, 1),
            loss_probability=round(loss, 4),
            visible=visible,
            sat_ecef_unit=tuple(round(c, 6) for c in self._unit((sx, sy, sz))),  # type: ignore[arg-type]
            sat_ecef_km=tuple(round(c, 3) for c in (sx, sy, sz)),  # type: ignore[arg-type]
            tle_fetched=self.tle_fetched,
            data_source=source,
            satellite_id=self.sat_id,
        )

    def next_events(self, when: datetime | None = None, horizon_hours: int = 6) -> dict:
        start = when or self.sim_now()
        step_seconds = 30 if self.key == "leo" else 120
        step = timedelta(seconds=step_seconds)
        prev = self.metrics(start).visible
        aos = los = None
        t = start + step
        end = start + timedelta(hours=horizon_hours)
        while t < end:
            cur = self.metrics(t).visible
            if cur and not prev and aos is None:
                aos = t.isoformat()
            if prev and not cur and los is None:
                los = t.isoformat()
            if aos and los:
                break
            prev = cur
            t += step
        return {"next_aos": aos, "next_los": los}

    def track(self, when: datetime | None = None, minutes: int | None = None, samples: int = 60) -> list[list[float]]:
        start = when or self.sim_now()
        if minutes is None:
            minutes = 95 if self.key == "leo" else (720 if self.key == "meo" else 1440)
        step = timedelta(seconds=minutes * 60 / max(samples - 1, 1))
        out: list[list[float]] = []
        for i in range(samples):
            m = self.metrics(start + step * i)
            out.append(list(m.sat_ecef_km))
        return out


def _member_definition(key: str, spec: dict) -> dict:
    d = dict(config.ORBIT_DEFS[key])
    d["label"] = spec["label"]
    if key == "meo":
        d["raan_deg"] = float(d["raan_deg"]) + spec["raan_offset_deg"]
        d["phase_deg"] = float(d["phase_deg"]) + spec["ma_offset_deg"]
    elif key == "geo":
        d["lon_deg"] = spec["lon_deg"]
    return d


def _cross_orbit_links(positions: dict[str, tuple[float, float, float]],
                       specs: dict[str, list[dict]]) -> list[dict]:
    """在相邻轨道层之间挑几对最近的星建立激光中继。

    LEO↔MEO、MEO↔GEO 每层各取若干对互不重复的近邻，距离必须落在
    CROSS_ORBIT_MAX_RANGE_KM 内。于是三层轨道在态势上是一个连通的
    混合网络，而不是三张各画各的图。
    """
    out: list[dict] = []
    for lo, hi in (("leo", "meo"), ("meo", "geo")):
        candidates = []
        for a in specs.get(lo, []):
            pa = positions.get(a["id"])
            if pa is None:
                continue
            for b in specs.get(hi, []):
                pb = positions.get(b["id"])
                if pb is None:
                    continue
                km = math.dist(pa, pb)
                if km <= config.CROSS_ORBIT_MAX_RANGE_KM:
                    candidates.append((km, a["id"], b["id"]))
        candidates.sort(key=lambda x: x[0])
        used_a: set[str] = set()
        used_b: set[str] = set()
        for km, a, b in candidates:
            if a in used_a or b in used_b:
                continue
            out.append({"a": a, "b": b, "kind": "cross", "via": f"{lo}-{hi}",
                        "distance_km": round(km, 1), "available": True})
            used_a.add(a)
            used_b.add(b)
            if len(used_a) >= config.CROSS_ORBIT_LINKS_PER_BOUNDARY:
                break
    return out


def _echo_aos(engine: "ConstellationEngine", idx: int | None,
              now: datetime, elev: float) -> float | None:
    """雷达回波星还有多久进直连窗口：按 30 秒后的仰角变化率外推。"""
    if idx is None:
        return None
    member = engine.members[idx]
    try:
        later = member.metrics(now + timedelta(seconds=30.0))
    except Exception:
        return None
    rate = (float(later.elevation_deg) - elev) / 30.0
    if rate <= 1e-4:
        return None
    secs = (member.min_elev - elev) / rate
    if secs <= 0 or secs > 3600:
        return None
    return round(secs, 1)


def _los_in_sec(engine: "ConstellationEngine", idx: int | None,
                now: datetime, horizon_s: float = 1800.0,
                step_s: float = 15.0) -> float | None:
    """直连还能维持多久：向前步进仰角，找到真正跌破最低仰角的时刻。

    不能用斜率外推：过顶点附近仰角变化率接近 0，外推会得出"永远可见"的
    假结论，而实际上再过几分钟就出圈了。这里是真的往未来走一遍。
    返回 None 表示在预测范围内一直可见（GEO 对西安就是这样）。
    """
    if idx is None:
        return None
    member = engine.members[idx]
    elapsed = 0.0
    probe = now
    while elapsed < horizon_s:
        probe += timedelta(seconds=step_s)
        elapsed += step_s
        try:
            if not bool(member.metrics(probe).visible):
                return round(elapsed, 1)
        except Exception:
            return None
    return None


def _plane_normal(points: list[list[float]]) -> tuple[float, float, float] | None:
    """由同一轨道面的若干卫星位置求轨道面法线（过地心平面的单位法向量）。"""
    if len(points) < 2:
        return None
    a = points[0]
    for b in points[1:]:
        nx = a[1] * b[2] - a[2] * b[1]
        ny = a[2] * b[0] - a[0] * b[2]
        nz = a[0] * b[1] - a[1] * b[0]
        norm = math.sqrt(nx * nx + ny * ny + nz * nz)
        if norm > 1e-3:
            return (nx / norm, ny / norm, nz / norm)
    return None


def universe_snapshot(engines: dict[str, "ConstellationEngine"],
                      when: datetime | None = None) -> dict:
    """一次传播三轨道全部卫星，输出统一的混合星座快照。"""
    if not engines:
        return {"ts": "", "nodes": [], "edges": [], "coverages": {}}
    now = when or next(iter(engines.values())).sim_now()
    nodes: list[dict] = []
    edges: list[dict] = []
    positions: dict[str, tuple[float, float, float]] = {}
    coverages: dict[str, dict] = {}
    visible_by_orbit: dict[str, int] = {}
    seq_map: dict[str, int] = {}
    orbit_planes: list[dict] = []
    for key in engines:
        for spec in config.CONSTELLATIONS.get(key, []):
            seq_map[spec["id"]] = len(seq_map) + 1
    for key, engine in engines.items():
        records = engine._snapshot(now)
        visible_by_orbit[key] = 0
        idx_by_id = {spec["id"]: i for i, spec in enumerate(engine.specs)}
        plane_pts: dict[int, list[list[float]]] = {}
        for r in records:
            sid = r["satellite_id"]
            visible = bool(r["visible"])
            elev = float(r["elevation_deg"])
            if visible:
                visible_by_orbit[key] += 1
            # 只给几何与链路事实：载荷类型属于情报，必须由选手自己侦察出来，
            # 不能随星图接口一起下发。
            node = {
                "id": sid, "label": r["label"], "orbit": key,
                "seq": seq_map.get(sid, 0),
                "is_challenge": sid in config.CHALLENGE_SATELLITES,
                "role": "challenge" if sid in config.CHALLENGE_SATELLITES else "relay",
                "color": r["color"],
                "elevation_deg": elev,
                "visible": visible,
                "direct": visible,
                "radar": visible or elev >= RADAR_MIN_ELEV_DEG,
                "range_km": float(r["range_km"]),
                "delay_one_way_ms": float(r["delay_one_way_ms"]),
                "doppler_hz": float(r["doppler_hz"]),
                "ecef_km": list(r["sat_ecef_km"]),
                "challenge": sid,
            }
            if node["radar"] and not visible:
                node["aos_in_sec"] = _echo_aos(engine, idx_by_id.get(sid), now, elev)
            nodes.append(node)
            positions[sid] = tuple(r["sat_ecef_km"])
            si = idx_by_id.get(sid)
            if si is not None and si < len(engine.specs):
                pno = int(engine.specs[si].get("plane", 0))
                plane_pts.setdefault(pno, []).append(list(r["sat_ecef_km"]))
        for pno, pts in sorted(plane_pts.items()):
            nrm = _plane_normal(pts)
            if nrm is None:
                continue
            mean_r = sum(math.sqrt(p[0] ** 2 + p[1] ** 2 + p[2] ** 2) for p in pts) / len(pts)
            orbit_planes.append({
                "orbit": key,
                "plane": pno,
                "normal": [round(v, 6) for v in nrm],
                "radius_km": round(mean_r, 1),
            })
        coverages[key] = engine.coverage()
        for e in engine.isl_edges:
            km = engine._distance(positions[e["a"]], positions[e["b"]])
            edges.append({**e, "orbit": key, "distance_km": round(km, 1),
                          "available": km <= engine.isl_max_range,
                          "max_range_km": engine.isl_max_range})
    edges.extend(_cross_orbit_links(positions, {k: e.specs for k, e in engines.items()}))
    direct = sorted(n["id"] for n in nodes if n["direct"])
    echoes = sorted(n["id"] for n in nodes if n.get("radar") and not n["direct"])
    snapshot = {
        "ts": now.isoformat(),
        "nodes": nodes,
        "edges": edges,
        "coverages": coverages,
        "direct_ids": direct,
        "direct_count": len(direct),
        "echo_ids": echoes,
        "echo_count": len(echoes),
        "visible_by_orbit": visible_by_orbit,
        "satellites_by_orbit": {k: len(e.specs) for k, e in engines.items()},
        # 轨道面几何（法线 + 平均半径）：公开的轨道事实，不含卫星身份/位置，
        # 供前端画与卫星位置严格重合的轨道环；scope=visible 裁剪时也保留。
        "orbit_planes": orbit_planes,
    }
    # 常驻通信链路：每颗星按位置自选到地面站的回传路径，所有路径的并集。
    # 放这里是为了 /api/universe、/api/topology?orbit=all 等入口拿到同一份事实。
    try:
        from . import backbone as backbone_mod
        snapshot["backbone"] = backbone_mod.build(snapshot)
    except Exception:
        snapshot["backbone"] = {"enabled": False, "isl_links": [], "downlinks": [],
                                "routes": {}, "stations": {}, "stats": {}}
    return snapshot


def _universe_adjacency(snapshot: dict) -> dict[str, list[tuple[str, float]]]:
    adj: dict[str, list[tuple[str, float]]] = {n["id"]: [] for n in snapshot["nodes"]}
    for e in snapshot["edges"]:
        if not e.get("available"):
            continue
        km = float(e.get("distance_km", 0.0))
        # 跨面激光的转发处理略高，统一按 1.2ms 计
        processing = 1.2 if e.get("kind") == "cross" else 0.5
        w = km / config.SPEED_OF_LIGHT_KM_S * 1000.0 + processing
        adj[e["a"]].append((e["b"], w))
        adj[e["b"]].append((e["a"], w))
    return adj


def universe_probe(engines: dict[str, "ConstellationEngine"], satellite: str,
                   when: datetime | None = None) -> dict:
    """对任意星发探测包：回传它的 ISL 邻居与多跳邻接拓扑。

    与旧版只回一条最短路不同，这里沿 ISL 做有限深度洪泛，把沿途每颗星
    的身份和链路一起带回来——点到哪颗星，就能把那一片网络点亮。
    """
    snap = universe_snapshot(engines, when)
    if satellite not in {n["id"] for n in snap["nodes"]}:
        return {"ok": False, "error": "unknown_satellite", "path": [], "links": []}
    adj = _universe_adjacency(snap)
    by_id = {n["id"]: n for n in snap["nodes"]}

    # 从被点中的星做有限跳洪泛，收集它所在的那一片星间网络。
    seen = {satellite}
    frontier = [satellite]
    links: list[list[str]] = []
    for _ in range(max(1, config.PROBE_BFS_HOPS)):
        nxt: list[str] = []
        for node in frontier:
            for peer, _w in adj.get(node, []):
                if peer not in seen:
                    seen.add(peer)
                    links.append([node, peer])
                    nxt.append(peer)
        frontier = nxt
        if not frontier:
            break

    # 若有地面站过顶星，从它到目标求一条真实最短路（用于画接入路径）。
    sources = sorted((n for n in snap["nodes"] if n["visible"]),
                     key=lambda n: -n["elevation_deg"])
    source_id = sources[0]["id"] if sources else satellite
    dist = {k: float("inf") for k in adj}
    prev: dict[str, str] = {}
    dist[source_id] = 0.0
    heap = [(0.0, source_id)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        for v, w in adj[u]:
            if d + w < dist[v]:
                dist[v] = d + w
                prev[v] = u
                heapq.heappush(heap, (d + w, v))
    path: list[str] = []
    if math.isfinite(dist[satellite]):
        cur = satellite
        path = [cur]
        while cur != source_id and cur in prev and len(path) <= 64:
            cur = prev[cur]
            path.append(cur)
        if path[-1] != source_id:
            path = []
        else:
            path.reverse()
            if len(path) - 1 > config.MAX_ISL_HOPS:
                path = []
    return {
        "ok": True,
        "satellite_id": satellite,
        "source_id": source_id,
        "visible": bool(by_id[satellite]["visible"]),
        "orbit": by_id[satellite]["orbit"],
        "path": path,
        "links": links,
        "neighbors": sorted(p for p, _ in adj.get(satellite, [])),
        "discovered": sorted(seen),
        "hops": max(0, len(path) - 1),
        "delay_ms": round(dist[satellite], 3) if math.isfinite(dist[satellite]) else 0.0,
        "direct_ids": snap["direct_ids"],
        "direct_count": snap["direct_count"],
        "visible_by_orbit": snap["visible_by_orbit"],
    }


def build_members(key: str) -> list[OrbitEngine]:
    """构建指定轨道的全部卫星传播器：三层统一读全星座 TLE 真值源。"""
    from . import tle_gen

    base = config.ORBIT_DEFS[key]
    specs = config.CONSTELLATIONS[key]
    members: list[OrbitEngine] = []
    tles = tle_gen.load_constellation_tles()
    fallback = None
    if base["mode"] == "sgp4":
        fallback = load_tle()
        base_num = int(fallback[0][2:7]) if fallback[0][2:7].isdigit() else 25544

    for i, spec in enumerate(specs, start=1):
        kwargs = dict(definition=_member_definition(key, spec), name=spec["label"])
        pair = tles.get(spec["id"])
        if pair is not None:
            kwargs["definition"]["mode"] = "sgp4"
            kwargs["tle"] = pair
            kwargs["tle_fetched"] = False
        elif fallback is not None:
            satnum = base_num + i
            d1 = _derive_tle(fallback[0], satnum)
            d2 = _derive_tle(fallback[1], satnum, spec["raan_offset_deg"], spec["ma_offset_deg"])
            kwargs["tle"] = (d1, d2)
            kwargs["tle_fetched"] = fallback[2]
        engine = OrbitEngine(key, **kwargs)
        engine.sat_id = spec["id"]
        engine.spec = spec
        members.append(engine)
    return members


class ConstellationEngine:
    """通用星座引擎：LEO/MEO/GEO 共用可见性选择、ISL 路由与星-题映射。"""

    def __init__(self, key: str = "leo") -> None:
        if key not in config.ORBIT_DEFS:
            raise KeyError(f"unknown orbit: {key}")
        self.key = key
        self.definition = config.ORBIT_DEFS[key]
        self.members = build_members(key)
        self.specs = config.CONSTELLATIONS[key]
        self.spec_by_id = {s["id"]: s for s in self.specs}
        self.index_by_id = {s["id"]: i for i, s in enumerate(self.specs)}
        self.tle_fetched = self.members[0].tle_fetched
        self.gs = self.members[0].gs
        self.current_id: str | None = None
        self._selected_since: datetime | None = None
        self.handover_seq = 0
        self.last_handover: dict = {}
        first_spec = next((s for s in self.specs if s.get("is_challenge")), self.specs[0])
        self.active_challenge = first_spec["id"]
        self.isl_edges = config.ISL_EDGES[key]
        self.c = self.definition["constellation"]
        self.isl_max_range = float(self.c["isl_max_range_km"])
        self.isl_processing_ms = float(self.c["isl_processing_ms"])
        self.isl_loss_per_hop = float(self.c["isl_loss_per_hop"])

    def sim_now(self) -> datetime:
        return self.members[0].sim_now()

    def inclination_deg(self) -> float:
        member = self.members[0]
        if member.mode == "sgp4" and member.satrec is not None:
            return round(math.degrees(member.satrec.inclo), 2)
        return round(float(self.definition.get("inclination_deg", 0.0)), 2)

    def coverage(self) -> dict:
        """地面站的两层视野：直连覆盖区与雷达搜索区。

        仰角门限 ε、轨道半径 Rs 与地心角 λ 的关系：
            tan ε = (cos λ - Re/Rs) / sin λ
        直连区取 min_elev（通常 10°），圈内可建链；雷达区取 -10°，
        即雷达地平线以下的低仰角回波——能看到目标、预告 AOS，但打不通。
        两个圈之间就是"即将进入直连窗口"的预警带。
        """
        member = self.members[0]
        r, _, _ = member._state(self.sim_now())
        alt = max(120.0, math.sqrt(sum(c * c for c in r)) - config.EARTH_RADIUS_KM)
        rs = config.EARTH_RADIUS_KM + alt
        lam = _coverage_angle(rs, member.min_elev)
        slope = math.sqrt(rs * rs + config.EARTH_RADIUS_KM ** 2
                          - 2 * rs * config.EARTH_RADIUS_KM * math.cos(lam))
        radar_lam = _coverage_angle(rs, RADAR_MIN_ELEV_DEG)
        return {
            "min_elev_deg": round(member.min_elev, 2),
            "alt_km": round(alt, 1),
            "central_angle_deg": round(math.degrees(lam), 2),
            "radius_km": round(config.EARTH_RADIUS_KM * lam, 1),
            "max_slant_km": round(slope, 1),
            "radar_min_elev_deg": RADAR_MIN_ELEV_DEG,
            "radar_central_angle_deg": round(math.degrees(radar_lam), 2),
            "radar_radius_km": round(config.EARTH_RADIUS_KM * radar_lam, 1),
            "gs_lat_deg": config.GS_LAT_DEG,
            "gs_lon_deg": config.GS_LON_DEG,
        }

    def probe(self, sat_id: str) -> dict:
        """向一颗已知卫星发探测包，回传它所在 ISL 路径与上一跳邻居。

        只有地面站视野内、或已被此前探针发现的卫星可作为探测目标。
        路径上的每一跳都会回传各自的身份，于是"原本看不见的卫星"
        沿链路逐颗出现——这就是本靶场的网络侦察机制。
        """
        if sat_id not in self.spec_by_id:
            return {"ok": False, "error": "unknown_satellite", "path": [], "neighbors": []}
        now = self.sim_now()
        records = self._snapshot(now)
        src = self.current_id or records[0]["satellite_id"]
        pos = {r["satellite_id"]: tuple(r["sat_ecef_km"]) for r in records}
        graph = self._graph(pos)
        dist, prev = self._dijkstra(graph, src)
        info = self._route_info(sat_id, pos, dist, prev, src)
        path = list(info.get("path") or [])
        neighbors = [v for v, _, _, _ in graph.get(sat_id, [])]
        visible = bool(next((r["visible"] for r in records
                             if r["satellite_id"] == sat_id), False))
        # 视界外的已发现星：不再重算从地面站来的整条路径，只暴露它的邻居表。
        if not visible and sat_id != src:
            path = [sat_id]
        return {
            "ok": True,
            "satellite_id": sat_id,
            "source_id": src,
            "visible": visible,
            "path": path,
            "neighbors": sorted(neighbors),
            "hops": max(0, len(path) - 1),
            "delay_ms": float(info.get("delay_ms", 0.0)),
        }

    def set_target(self, slug: str) -> None:
        if slug in self.spec_by_id:
            self.active_challenge = slug

    def set_challenge(self, slug: str) -> None:
        self.set_target(slug)

    def set_payload(self, family: str) -> None:
        """兼容旧版 family 选择：切到本轨道内该载荷的第一颗星。"""
        if family not in config.TARGET_PORTS:
            return
        for spec in self.specs:
            if spec["family"] == family:
                self.set_target(spec["id"])
                return

    @staticmethod
    def _distance(a, b) -> float:
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))

    def topology(self, when: datetime | None = None) -> dict:
        when = when or self.sim_now()
        pos = self._positions(when)
        edges = []
        for e in self.isl_edges:
            a, b = e["a"], e["b"]
            km = self._distance(pos[a], pos[b])
            edges.append({**e, "distance_km": round(km, 1),
                          "available": km <= self.isl_max_range})
        return {
            "orbit": self.key,
            "nodes": [{
                "id": s["id"], "label": s["label"], "plane": s["plane"], "slot": s["slot"],
                "challenge": s["id"],
                "color": s["color"], "ecef_km": [round(c, 3) for c in pos[s["id"]]],
            } for s in self.specs],
            "edges": edges,
            "max_range_km": self.isl_max_range,
        }

    def _positions(self, when: datetime) -> dict[str, tuple[float, float, float]]:
        out = {}
        for spec, engine in zip(self.specs, self.members):
            r, _, _ = engine._state(when)
            out[spec["id"]] = tuple(r)
        return out

    def _graph(self, pos: dict) -> dict:
        g: dict[str, list[tuple[str, float, str, float]]] = {k: [] for k in pos}
        for e in self.isl_edges:
            km = self._distance(pos[e["a"]], pos[e["b"]])
            if km > self.isl_max_range:
                continue
            weight = km / config.SPEED_OF_LIGHT_KM_S * 1000.0 + self.isl_processing_ms
            g[e["a"]].append((e["b"], weight, e["kind"], km))
            g[e["b"]].append((e["a"], weight, e["kind"], km))
        return g

    @staticmethod
    def _dijkstra(graph: dict, src: str) -> tuple[dict, dict]:
        dist = {k: float("inf") for k in graph}
        prev: dict[str, str] = {}
        dist[src] = 0.0
        heap = [(0.0, src)]
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist[u]:
                continue
            for v, w, _, _ in graph[u]:
                nd = d + w
                if nd < dist[v]:
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(heap, (nd, v))
        return dist, prev

    @staticmethod
    def _path(prev: dict, src: str, dst: str) -> list[str]:
        if src == dst:
            return [src]
        path = [dst]
        seen = {dst}
        while path[-1] != src:
            nxt = prev.get(path[-1])
            if nxt is None or nxt in seen:
                return []
            path.append(nxt)
            seen.add(nxt)
        return path[::-1]

    def _route_info(self, target: str, pos: dict, dist: dict, prev: dict, src: str) -> dict:
        if target not in dist or dist[target] == float("inf"):
            return {"available": False, "status": "no_path", "target": target,
                    "path": [], "hops": 0, "delay_ms": 0.0, "distance_km": 0.0}
        path = self._path(prev, src, target)
        hops = max(0, len(path) - 1) if path else 0
        status = "ok"
        available = bool(path)
        if not path:
            status = "no_path"
        elif hops > config.MAX_ISL_HOPS:
            # 时延上最短路可以算出来，但中继跳数超过链路预算时物理上不可用。
            # 这就是目标星"不在接触窗口内"的真实判据，不是动画里的假判断。
            status = "too_many_hops"
            available = False
        km = sum(self._distance(pos[a], pos[b]) for a, b in zip(path, path[1:]))
        spec = self.spec_by_id[target]
        return {
            "available": available,
            "status": status,
            "target": target,
            "target_label": spec["label"],
            "path": path if available else [],
            "hops": hops,
            "distance_km": round(km, 1),
            "delay_ms": round(dist[target], 3),
        }

    def _snapshot(self, when: datetime) -> list[dict]:
        records = []
        for engine, spec in zip(self.members, self.specs):
            m = engine.metrics(when)
            d = m.as_dict()
            d.update({
                "satellite_id": spec["id"],
                "label": spec["label"],
                "color": spec["color"],
                "plane": spec["plane"],
                "slot": spec["slot"],
                "challenge": spec["id"],
            })
            records.append(d)
        records.sort(key=lambda r: r["elevation_deg"], reverse=True)
        return records

    def _select(self, records: list[dict], current_id: str | None,
                since: datetime | None, when: datetime) -> dict:
        if not records:
            raise RuntimeError("empty constellation")
        visible = [r for r in records if r["visible"]]
        current = next((r for r in records if r["satellite_id"] == current_id), None)
        if current is not None and current["visible"]:
            best = visible[0]
            if best["satellite_id"] == current["satellite_id"]:
                return current
            if current["elevation_deg"] >= best["elevation_deg"] - config.HANDOVER_HYSTERESIS_DEG:
                return current
            if since is not None and (when - since).total_seconds() < config.HANDOVER_MIN_DWELL_SEC:
                return current
        return visible[0] if visible else records[0]

    def metrics(self, when: datetime | None = None) -> LinkMetrics:
        when = when or self.sim_now()
        records = self._snapshot(when)
        chosen = self._select(records, self.current_id, self._selected_since, when)
        changed = chosen["satellite_id"] != self.current_id
        if changed:
            previous = self.current_id
            self.handover_seq += 1
            self.last_handover = {
                "from": previous or "--",
                "to": chosen["satellite_id"],
                "to_label": chosen["label"],
                "at": when.isoformat(),
                "seq": self.handover_seq,
                "reason": "AOS" if previous is None else "过境切换",
            }
            self.current_id = chosen["satellite_id"]
            self._selected_since = when

        others = [r for r in records if r["satellite_id"] != chosen["satellite_id"]]
        summary = [{
            "id": r["satellite_id"],
            "label": r["label"],
            "color": r["color"],
            "plane": r["plane"],
            "slot": r["slot"],
            "challenge": r["challenge"],
            "elevation_deg": r["elevation_deg"],
            "visible": r["visible"],
            "range_km": r["range_km"],
            "delay_one_way_ms": r["delay_one_way_ms"],
            "doppler_hz": r["doppler_hz"],
            "sat_ecef_km": r["sat_ecef_km"],
        } for r in records]

        # 从同一批轨道传播结果构建 ISL 图，每题独立求一条最短路径。
        pos = {r["satellite_id"]: tuple(r["sat_ecef_km"]) for r in records}
        graph = self._graph(pos)
        dist, prev = self._dijkstra(graph, chosen["satellite_id"])
        challenge_routes: dict[str, dict] = {}
        for spec in self.specs:
            route = self._route_info(spec["id"], pos, dist, prev, chosen["satellite_id"])
            route["target_label"] = spec["label"]
            challenge_routes[spec["id"]] = route

        active_spec = self.spec_by_id.get(self.active_challenge, self.specs[0])
        active_route = challenge_routes.get(active_spec["id"], {})
        isl_ms = float(active_route.get("delay_ms", 0.0) or 0.0)
        allowed = set(LinkMetrics.__dataclass_fields__)
        payload = {k: v for k, v in chosen.items() if k in allowed}
        payload.update({
            "orbit": self.key,
            "orbit_label": self.definition["label"],
            "satellite": chosen["label"],
            "satellite_id": chosen["satellite_id"],
            "satellites": summary,
            "handover_seq": self.handover_seq,
            "handover": dict(self.last_handover),
            "next_satellite": (
                {"id": others[0]["satellite_id"], "label": others[0]["label"],
                 "elevation_deg": others[0]["elevation_deg"], "visible": others[0]["visible"]}
                if others else {}
            ),
            "challenge": active_spec["id"],
            "target_satellite_id": active_spec["id"],
            "target_satellite": active_spec["label"],
            "route": list(active_route.get("path", [])),
            "route_hops": int(active_route.get("hops", 0) or 0),
            "isl_distance_km": float(active_route.get("distance_km", 0.0) or 0.0),
            "isl_delay_ms": round(isl_ms, 3),
            "isl_loss_per_hop": self.isl_loss_per_hop,
            "total_one_way_ms": round(chosen["delay_one_way_ms"] + isl_ms, 3),
            "challenge_routes": challenge_routes,
            "route_status": active_route.get(
                "status", "ok" if active_route.get("available") else "no_path"),
            "visible_count": sum(1 for r in records if r["visible"]),
            "target_visible": any(
                r["satellite_id"] == active_spec["id"] and r["visible"] for r in records),
            "target_elevation_deg": max(
                (float(r["elevation_deg"]) for r in records
                 if r["satellite_id"] == active_spec["id"]), default=-90.0),
            "coverage": self.coverage(),
            "inclination_deg": self.inclination_deg(),
        })
        return LinkMetrics(**payload)

    def next_events(self, when: datetime | None = None, horizon_hours: int = 6) -> dict:
        start = when or self.sim_now()
        per_sat = [m.next_events(start, horizon_hours) for m in self.members]
        aos = min((e["next_aos"] for e in per_sat if e["next_aos"]), default=None)
        los = min((e["next_los"] for e in per_sat if e["next_los"]), default=None)

        step = timedelta(seconds=60)
        t = start
        cid = self.current_id
        since = self._selected_since or start
        end = start + timedelta(minutes=40)
        next_ho = next_to = None
        while t < end:
            records = self._snapshot(t)
            chosen = self._select(records, cid, since, t)
            if chosen["satellite_id"] != cid:
                next_ho = t.isoformat()
                next_to = chosen["satellite_id"]
                break
            cid = chosen["satellite_id"]
            t += step
        route_forecast = self.next_route_open(self.active_challenge, start)
        return {
            "next_aos": aos,
            "next_los": los,
            "next_handover": next_ho,
            "next_handover_to": next_to,
            **route_forecast,
        }

    def next_route_open(self, target: str, when: datetime | None = None,
                        horizon_min: int = 180, step_s: int = 180) -> dict:
        """目标星下一次进入可达拓扑的仿真时刻。

        步长 3 分钟、看向 3 小时，只在低频路径（30 秒一次）里算，
        用于 HUD 的"下次可达 T-"，不参与任何判分。
        """
        empty = {"next_route_open": None, "next_route_open_s": None,
                 "next_route_open_via": "", "next_route_open_target": target}
        if target not in self.spec_by_id:
            return empty
        start = when or self.sim_now()
        cid = self.current_id
        since = self._selected_since or start
        t = start + timedelta(seconds=step_s)
        end = start + timedelta(minutes=horizon_min)
        while t < end:
            records = self._snapshot(t)
            chosen = self._select(records, cid, since, t)
            pos = {r["satellite_id"]: tuple(r["sat_ecef_km"]) for r in records}
            graph = self._graph(pos)
            dist, prev = self._dijkstra(graph, chosen["satellite_id"])
            info = self._route_info(target, pos, dist, prev, chosen["satellite_id"])
            if info["available"]:
                return {
                    "next_route_open": t.isoformat(),
                    "next_route_open_s": int((t - start).total_seconds()),
                    "next_route_open_via": chosen["satellite_id"],
                    "next_route_open_target": target,
                }
            t += timedelta(seconds=step_s)
        return empty

    def track(self, when: datetime | None = None, minutes: int = 95, samples: int = 60) -> list[list[float]]:
        index = self.index_by_id.get(self.current_id or "", 0)
        return self.members[index].track(when, minutes, samples)
