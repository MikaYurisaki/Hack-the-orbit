"""跳板门控（攻破即可访问下一跳）与全球地面站可见性。

唯一真值来自两份东西：
  1. 当前轨道快照（universe_snapshot）里的卫星 ECEF 与 ISL 边；
  2. 本队已解出的卫星（flag 已提交）与已攻破的地面站。

规则（与服务端所有入口保持一致）：
  * 我方入口站 GS-01 开局即控：它当前直视的卫星可直接访问（不泄露其它站范围）。
  * 已攻破卫星 → 它在 ISL 图上直接相邻的下一跳卫星可访问；一次只放一跳，
    沿 1-3-5-7 链路时，打下 1 只能到 3，到不了 5/7。
  * 已攻破敌方地面站（GS-02..GS-06）→ 它此刻直视的卫星全部可访问
    （"打穿地面站才拿得到直连范围"）。
  * 已攻破卫星 → 它此刻飞临的敌方地面站可访问（于是能继续打这个站，解锁该站视野）。
  * GS-01 是我方入口，不作为攻击目标；未攻破的敌方站不暴露 direct_range（null）。
"""

from __future__ import annotations

import math

from . import config

_EARTH_F = 1.0 / 298.257223563


def _gs_ecef(lat_deg: float, lon_deg: float) -> tuple[float, float, float]:
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    n = config.EARTH_RADIUS_KM / math.sqrt(
        1.0 - _EARTH_F * (2.0 - _EARTH_F) * math.sin(lat) ** 2
    )
    h = config.GS_ALT_KM
    x = (n + h) * math.cos(lat) * math.cos(lon)
    y = (n + h) * math.cos(lat) * math.sin(lon)
    z = (n * (1.0 - _EARTH_F) ** 2 + h) * math.sin(lat)
    return x, y, z


def elevation_deg(ecef_km, lat_deg: float, lon_deg: float) -> float:
    """卫星 ECEF 相对某地面站的仰角（度）。"""
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    up = (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))
    gx, gy, gz = _gs_ecef(lat_deg, lon_deg)
    dx, dy, dz = ecef_km[0] - gx, ecef_km[1] - gy, ecef_km[2] - gz
    up_comp = dx * up[0] + dy * up[1] + dz * up[2]
    horiz = math.sqrt(max(0.0, dx * dx + dy * dy + dz * dz - up_comp * up_comp))
    return math.degrees(math.atan2(up_comp, horiz))


def gs_visibility(snapshot: dict) -> dict[str, list[str]]:
    """每站当前直视（仰角 ≥ 该轨道 min_elev）的卫星列表。"""
    nodes = snapshot.get("nodes") or []
    out: dict[str, list[str]] = {}
    for gs in config.GROUND_STATIONS:
        gid = gs["id"]
        vis: list[str] = []
        for n in nodes:
            ecef = n.get("ecef_km")
            if not ecef:
                continue
            orbit = n.get("orbit", "leo")
            min_elev = float(((config.ORBIT_DEFS.get(orbit) or {}).get("min_elev_deg", 10.0)))
            if elevation_deg(ecef, gs["lat_deg"], gs["lon_deg"]) >= min_elev:
                vis.append(n["id"])
        out[gid] = sorted(vis)
    return out


def satellite_neighbors(snapshot: dict) -> dict[str, set[str]]:
    """当前可用 ISL 邻接表（只看 available 的边）。"""
    adj: dict[str, set[str]] = {n["id"]: set() for n in snapshot.get("nodes") or []}
    for e in snapshot.get("edges") or []:
        if not e.get("available"):
            continue
        a, b = e.get("a"), e.get("b")
        if a in adj and b in adj:
            adj[a].add(b)
            adj[b].add(a)
    return adj


def evaluate(solved_sats, captured_gs, snapshot: dict) -> dict:
    """把两份状态 + 轨道快照算成一对门控集合。"""
    own_gs = config.PRIMARY_GS
    solved_sats = {s for s in (solved_sats or set()) if s}
    captured_gs = {g for g in (captured_gs or set()) if g and g != own_gs}
    gs_vis = gs_visibility(snapshot)
    adj = satellite_neighbors(snapshot)

    # 1) 我方入口站 GS-01 与已攻破敌方站 → 它们当前直视的卫星；
    # 2) 已攻破卫星 → 直接相邻下一跳。
    accessible_sats: set[str] = set(solved_sats)
    for gid in captured_gs | {own_gs}:
        accessible_sats |= set(gs_vis.get(gid, []))
    for sid in solved_sats:
        accessible_sats |= set(adj.get(sid, set()))

    # 可攻击的敌方地面站：已攻破的 + 有已攻破卫星正在其视野内的站。
    # 我方入口站不列入攻击目标。
    accessible_ground: set[str] = set(captured_gs)
    for gid, visible in gs_vis.items():
        if gid == own_gs:
            continue
        if solved_sats & set(visible):
            accessible_ground.add(gid)

    stations: list[dict] = []
    for gs in config.GROUND_STATIONS:
        gid = gs["id"]
        is_own = gid == own_gs
        captured = is_own or gid in captured_gs
        direct = gs_vis.get(gid, [])
        stations.append({
            "id": gid,
            "name": gs["name"],
            "label": gs["label"],
            "lat_deg": gs["lat_deg"],
            "lon_deg": gs["lon_deg"],
            "region": gs.get("region", ""),
            "alt_m": gs.get("alt_m"),
            "antenna_m": gs.get("antenna_m"),
            "antennas": gs.get("antennas"),
            "bands": gs.get("bands", ""),
            "role": gs.get("role", ""),
            "primary": bool(gs.get("primary")),
            "own": is_own,
            "attackable": not is_own,
            "captured": captured,
            "accessible": is_own or gid in accessible_ground,
            # 我方入口站的范围天然可见（它就是我们的跳板）；敌方站未攻破不暴露 direct_range。
            "direct_range": list(direct) if (is_own or gid in captured_gs) else None,
            "direct_now": list(direct) if (is_own or gid in captured_gs) else None,
            "direct_count": len(direct) if (is_own or gid in captured_gs) else None,
            "solved": captured,
        })

    return {
        "ground_stations": stations,
        "captured_ground": sorted(captured_gs),
        "accessible_ground": sorted(accessible_ground),
        "captured_satellites": sorted(solved_sats),
        "accessible_satellites": sorted(accessible_sats),
        "gs_visible": gs_vis,
        "neighbors": {k: sorted(v) for k, v in adj.items()},
    }


def can_access_target(target: str | None, gate: dict) -> bool:
    if not target:
        return False
    if target in (gate.get("accessible_satellites") or []):
        return True
    if target in (gate.get("accessible_ground") or []):
        return True
    return False


def reason_for(target: str | None, gate: dict) -> str:
    """拒绝原因：我方入口站 / 敌方地面站 / 卫星用不同的错误码，前端据此给出准确提示。"""
    from . import gs as gs_mod
    if gs_mod.is_gs(target):
        return "ground_station_owned" if gs_mod.is_own(target) else "ground_station_not_accessible"
    return "satellite_not_accessible"
