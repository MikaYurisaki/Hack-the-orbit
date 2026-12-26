"""HaaS 2020 真题 → 卫星/地面站节点的实时状态投影。

服务端唯一真值：轨道引擎 + app/access.py 门控 + 已解出集合。
前端首页、真题靶场、攻击终端全部读这一份输出，避免各干各的。
"""
from __future__ import annotations

from collections import deque

from . import access, config
from .orbit import _echo_aos, _los_in_sec, universe_snapshot

ORBIT_OF_PREFIX = {"L": "leo", "M": "meo", "G": "geo"}


def _hops_to(node: str, roots: set[str], adj: dict[str, set[str]], limit: int) -> int | None:
    """从已控地面站直视的卫星出发，沿 ISL 找最短跳数。"""
    if node in roots:
        return 0
    seen = set(roots)
    q = deque((r, 0) for r in roots)
    while q:
        cur, d = q.popleft()
        if d >= limit:
            continue
        for nxt in adj.get(cur, ()):
            if nxt in seen:
                continue
            seen.add(nxt)
            if nxt == node:
                return d + 1
            q.append((nxt, d + 1))
    return None


def _sat_metrics(orbits: dict, node: str) -> dict:
    orbit = ORBIT_OF_PREFIX.get(node[:1])
    engine = orbits.get(orbit) if orbit else None
    empty = {"orbit": orbit, "visible": False, "elevation_deg": 0.0,
             "los_in_sec": None, "aos_in_sec": None, "alt_km": 0.0,
             "range_km": 0.0, "delay_one_way_ms": 0.0, "doppler_hz": 0.0,
             "loss_probability": 0.0}
    if engine is None:
        return empty
    idx = engine.index_by_id.get(node)
    if idx is None:
        return empty
    now = engine.sim_now()
    m = engine.members[idx].metrics(now)
    elev = float(m.elevation_deg)
    ecef = m.sat_ecef_km
    alt = (sum(float(v) ** 2 for v in ecef) ** 0.5 - config.EARTH_RADIUS_KM) if ecef else 0.0
    return {
        "orbit": orbit,
        "visible": bool(m.visible),
        "elevation_deg": round(elev, 2),
        "los_in_sec": _los_in_sec(engine, idx, now) if m.visible else None,
        "aos_in_sec": None if m.visible else _echo_aos(engine, idx, now, elev),
        "alt_km": round(alt, 1),
        "range_km": round(float(getattr(m, "range_km", 0.0) or 0.0), 1),
        "delay_one_way_ms": round(float(getattr(m, "delay_one_way_ms", 0.0) or 0.0), 2),
        "doppler_hz": round(float(getattr(m, "doppler_hz", 0.0) or 0.0), 1),
        "loss_probability": round(float(getattr(m, "loss_probability", 0.0) or 0.0), 4),
    }


def build(orbits: dict, team_id: int, gate: dict,
          solved_nodes: set[str], has_status_fn=None, token: str = "") -> dict:
    """输出全部绑定题的实时可达状态；team_id<=0 时按未登录只看公开几何。"""
    snap = universe_snapshot(orbits) if orbits else {"nodes": [], "edges": []}
    gs_vis = access.gs_visibility(snap)
    adj = access.satellite_neighbors(snap)
    captured_gs = set(gate.get("captured_ground") or [])
    accessible_sats = set(gate.get("accessible_satellites") or [])
    accessible_ground = set(gate.get("accessible_ground") or [])
    solved_sats = set(gate.get("captured_satellites") or []) | set(solved_nodes)
    gs_names = {g["id"]: g["name"] for g in config.GROUND_STATIONS}
    sat_labels = {n["id"]: n.get("label") or n["id"] for n in snap.get("nodes") or []}

    # 我方 GS-01 与已攻破敌方站此刻直视的卫星 = 可直接上行的星
    roots: set[str] = set()
    for gid in captured_gs | {config.PRIMARY_GS}:
        roots |= set(gs_vis.get(gid, []))

    items: dict[str, dict] = {}
    for slug, node in config.HAS_NODE_MAP.items():
        # 每道题的解题状态只看自己的 flag 记录（同一颗星上可以挂多道题），
        # 不再用节点级 captured 集合推"这题也过了"。
        st = {}
        has_status = bool(has_status_fn) and team_id > 0
        if has_status:
            try:
                st = has_status_fn(team_id, token, slug) or {}
            except Exception:
                st = {}
        has_solved = bool(st.get("solved"))
        opened = bool(st.get("opened")) if has_status else False
        is_gs = node.startswith("GS-")
        if is_gs:
            # 地面站题不经过过境门控：站点本身直接可访问（打穿后才解锁该站视野）。
            captured = node in captured_gs
            solved = captured or has_solved
            item = {
                "slug": slug,
                "node": node,
                "node_kind": "ground_station",
                "node_label": gs_names.get(node, node),
                "orbit": "ground",
                "state": "SOLVED" if solved else "DIRECT",
                "direct": True,
                "relay": False,
                "hops": 0,
                "los_in_sec": None,
                "aos_in_sec": None,
                "elevation_deg": None,
                "visible_sats": gs_vis.get(node, []) if captured else None,
                "solved": solved,
                "opened": opened or solved,
                "stamp": "",
            }
        else:
            met = _sat_metrics(orbits, node)
            direct = node in roots
            in_gate = node in accessible_sats
            hops = _hops_to(node, roots, adj, config.MAX_ISL_HOPS) if in_gate else None
            # 优先按题判分；没有 status 查询上下文（离线/脚本）时才退回节点级集合。
            solved = has_solved if has_status else (node in solved_sats)
            if solved:
                state = "SOLVED"
            elif direct:
                state = "DIRECT"
            elif in_gate:
                state = "RELAY"
            else:
                state = "OUT"
            item = {
                "slug": slug,
                "node": node,
                "node_kind": "satellite",
                "node_label": sat_labels.get(node, node),
                "orbit": met["orbit"],
                "state": state,
                "direct": direct,
                "relay": state == "RELAY",
                "hops": hops,
                "los_in_sec": met["los_in_sec"] if direct else None,
                "aos_in_sec": met["aos_in_sec"],
                "elevation_deg": met["elevation_deg"],
                "visible": met["visible"],
                "alt_km": met["alt_km"],
                "range_km": met["range_km"],
                "delay_one_way_ms": met["delay_one_way_ms"],
                "doppler_hz": met["doppler_hz"],
                "loss_probability": met["loss_probability"],
                "solved": solved,
                "opened": opened or solved,
                "stamp": "不在通信范围" if state == "OUT" else "",
            }
            if team_id > 0:
                # 姿态/链路后果（effects.apply 写进该队该星的 SatBus）：
                # 未攻破时是标称值，攻破后同源反映到节点条目上。
                try:
                    from . import effects
                    item["effect"] = effects.summary(team_id, node)
                except Exception:
                    pass
        items[slug] = item

    return {
        "ts": snap.get("ts") or "",
        "sim_speed": config.SIM_SPEED,
        "map": config.HAS_NODE_MAP,
        "items": items,
        "ground_stations": {
            g["id"]: {
                "name": g["name"], "label": g["label"],
                "captured": g["id"] in captured_gs,
                "accessible": g["id"] in accessible_ground,
                "visible_sats": gs_vis.get(g["id"], []) if g["id"] in captured_gs else None,
            }
            for g in config.GROUND_STATIONS if g["id"] != config.PRIMARY_GS
        },
    }
