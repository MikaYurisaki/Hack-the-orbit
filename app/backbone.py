"""星座自组织回传链路（始终在线的星间 + 星地通信链路）。

每颗卫星按当前位置自己选一条通往地面站的回传路径：
  1. 星间用当前可用的 ISL（含跨层激光中继），权重 = 传播时延 + 转发处理时延；
  2. 星地出口是当前仰角过门限的地面站（全球 6 站都参与），权重 = 传播时延 + 处理；
  3. 以全部地面站为源做一次多源 Dijkstra，每颗星得到自己到某个地面站的
     最小时延路径，路径最后一段就是它当前选用的下行站。

所有卫星路径的并集就是"当前活跃通信链路"：星间边带方向（朝地面站），
星地带是每颗出口星到它自选的下行站。链路随卫星轨道位置自动切换，
某颗星的出口站改变时写入 switches / handover，可被 /api/events 记录。
前端始终渲染这组链路，不依赖是否选中某颗星。

这里只做几何/时延计算，纯函数式读取 snapshot；切换计数是模块级状态，
同一进程内所有接口看到同一份物理事实。
"""

from __future__ import annotations

import heapq

from . import access, config

# 星地链路的终端处理时延（ms）：调制解调 + 关口站交换
_GS_PROCESSING_MS = 1.0

_prev_dst: dict[str, str] = {}
_switch_count = 0
_last_switch: dict = {}
_switch_log: list[dict] = []
_reset_epoch = 0


def reset_state() -> None:
    """测试用：清空切换历史。"""
    global _switch_count, _last_switch, _switch_log, _reset_epoch
    _prev_dst.clear()
    _switch_count = 0
    _last_switch = {}
    _switch_log = []
    _reset_epoch += 1


def _gs_ids() -> list[str]:
    return [g["id"] for g in config.GROUND_STATIONS]


def _gs_info() -> dict[str, dict]:
    return {g["id"]: g for g in config.GROUND_STATIONS}


def _min_elev(orbit: str) -> float:
    return float((config.ORBIT_DEFS.get(orbit) or {}).get("min_elev_deg", config.MIN_ELEV_DEG))


def _satellite_downlinks(node: dict, gs_by_id: dict[str, dict]) -> list[dict]:
    """一颗星当前可见的所有地面站，带仰角、距离与单程传播时延。"""
    ecef = node.get("ecef_km") or []
    if len(ecef) != 3:
        return []
    out: list[dict] = []
    min_elev = _min_elev(node.get("orbit", "leo"))
    for gid, gs in gs_by_id.items():
        elev = access.elevation_deg(ecef, gs["lat_deg"], gs["lon_deg"])
        if elev < min_elev:
            continue
        gx, gy, gz = access._gs_ecef(gs["lat_deg"], gs["lon_deg"])
        rng = ((ecef[0] - gx) ** 2 + (ecef[1] - gy) ** 2 + (ecef[2] - gz) ** 2) ** 0.5
        delay = rng / config.SPEED_OF_LIGHT_KM_S * 1000.0
        out.append({
            "gs": gid,
            "elevation_deg": round(elev, 2),
            "range_km": round(rng, 1),
            "prop_ms": delay,
            "weight": delay + _GS_PROCESSING_MS,
        })
    out.sort(key=lambda d: d["weight"])
    return out


def build(snapshot: dict) -> dict:
    """从轨道快照计算常驻活跃链路与每颗星的回传路径。"""
    global _switch_count, _last_switch
    nodes = snapshot.get("nodes") or []
    ts = snapshot.get("ts") or ""
    gs_by_id = _gs_info()
    gs_ids = set(gs_by_id)
    nodes_by_id = {n["id"]: n for n in nodes}

    # 无向邻接表：星-星 ISL + 星-地（从地面站视角加入卫星即可双向搜索）
    adj: dict[str, list[tuple[str, float]]] = {n["id"]: [] for n in nodes}
    for gid in gs_ids:
        adj[gid] = []
    for e in snapshot.get("edges") or []:
        a, b = e.get("a"), e.get("b")
        if a not in adj or b not in adj or not e.get("available"):
            continue
        km = float(e.get("distance_km", 0.0) or 0.0)
        if km <= 0:
            continue
        processing = 1.2 if e.get("kind") == "cross" else 0.5
        w = km / config.SPEED_OF_LIGHT_KM_S * 1000.0 + processing
        adj[a].append((b, w))
        adj[b].append((a, w))

    # 每颗星的星地下行候选（按预算权重排序，供展示与出口标注）
    downlinks_by_sat: dict[str, list[dict]] = {}
    for n in nodes:
        dl = _satellite_downlinks(n, gs_by_id)
        if not dl:
            continue
        downlinks_by_sat[n["id"]] = dl
        for d in dl:
            adj[n["id"]].append((d["gs"], d["weight"]))
            adj[d["gs"]].append((n["id"], d["weight"]))

    # 多源 Dijkstra：所有地面站为源。prev[v] 是 v 朝最近地面站的下一跳。
    dist: dict[str, float] = {k: float("inf") for k in adj}
    prev: dict[str, str] = {}
    heap: list[tuple[float, str]] = []
    for gid in sorted(gs_ids):
        dist[gid] = 0.0
        heapq.heappush(heap, (0.0, gid))
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist.get(u, float("inf")):
            continue
        for v, w in adj.get(u, []):
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(heap, (nd, v))

    routes: dict[str, dict] = {}
    edge_users: dict[tuple[str, str], list[str]] = {}
    edge_dir: dict[tuple[str, str], tuple[str, str]] = {}
    isl_links: list[dict] = []
    dl_links: dict[tuple[str, str], dict] = {}
    isl_meta: dict[tuple[str, str], dict] = {}

    for e in snapshot.get("edges") or []:
        if e.get("available") and e.get("a") in adj and e.get("b") in adj:
            key = tuple(sorted((e["a"], e["b"])))
            isl_meta[key] = {
                "distance_km": float(e.get("distance_km", 0.0) or 0.0),
                "kind": e.get("kind") or "",
            }

    for n in nodes:
        sid = n["id"]
        if dist.get(sid, float("inf")) == float("inf"):
            routes[sid] = {"dst": None, "path": [], "hops": 0, "delay_ms": 0.0,
                           "status": "no_path"}
            continue
        path = [sid]
        cur = sid
        guard = 0
        seen = {sid}
        while cur not in gs_ids and cur in prev and guard < 64:
            nxt = prev[cur]
            if nxt in seen:
                break
            path.append(nxt)
            seen.add(nxt)
            cur = nxt
            guard += 1
        if path[-1] not in gs_ids:
            routes[sid] = {"dst": None, "path": [], "hops": 0, "delay_ms": 0.0,
                           "status": "no_path"}
            continue

        hops = len(path) - 2  # 不含最后一段星地链路的 ISL 跳数
        dl = next((d for d in downlinks_by_sat.get(sid, []) if d["gs"] == path[-1]), None)
        routes[sid] = {
            "dst": path[-1],
            "path": path,
            "hops": max(0, hops),
            "delay_ms": round(dist[sid], 3),
            "elevation_deg": dl["elevation_deg"] if dl else None,
            "range_km": dl["range_km"] if dl else None,
            "status": "ok",
        }
        # 累计每条边的使用者
        for a, b in zip(path, path[1:]):
            if b in gs_ids:
                key = (a, b)
                # 这条星地边的物理参数属于卫星 a（谁直连这个站就查谁），
                # 不能用当前路由遍历到的 sid（它只是经过 a 的路径使用者）。
                out_dl = next((d for d in downlinks_by_sat.get(a, []) if d["gs"] == b), None)
                dl_links.setdefault(key, {
                    "sat": a, "gs": b, "from": a, "to": b, "kind": "downlink",
                    "elevation_deg": out_dl["elevation_deg"] if out_dl else None,
                    "range_km": out_dl["range_km"] if out_dl else None,
                    "delay_ms": round((out_dl["prop_ms"] if out_dl else 0.0) + _GS_PROCESSING_MS, 3),
                    "prop_ms": round(out_dl["prop_ms"] if out_dl else 0.0, 3),
                    "users": [],
                })
                dl_links[key]["users"].append(sid)
            else:
                key = tuple(sorted((a, b)))
                edge_users.setdefault(key, []).append(sid)
                # 方向固定为"朝地面站"，即 a→b 的走向（a 是更靠近源端的那颗）
                edge_dir.setdefault(key, (a, b))

    for key, users in edge_users.items():
        a, b = key
        frm, to = edge_dir.get(key, (a, b))
        meta = isl_meta.get(key, {})
        delay = 0.0
        if meta.get("distance_km"):
            delay = meta["distance_km"] / config.SPEED_OF_LIGHT_KM_S * 1000.0
        isl_links.append({
            "a": a, "b": b, "from": frm, "to": to, "kind": "isl",
            "distance_km": meta.get("distance_km", 0.0),
            "delay_ms": round(delay, 3),
            "users": sorted(set(users)),
            "count": len(set(users)),
        })
    isl_links.sort(key=lambda l: (l["a"], l["b"]))

    downlink_list = sorted(dl_links.values(), key=lambda d: (d["sat"], d["gs"]))
    for d in downlink_list:
        d["users"] = sorted(set(d["users"]))

    # 下行切换检测：某颗星自选的出口站变了
    switched: list[dict] = []
    for sid, r in routes.items():
        dst = r.get("dst")
        if not dst:
            continue
        old = _prev_dst.get(sid)
        if old is not None and old != dst:
            _switch_count += 1
            ev = {"sat": sid, "from": old, "to": dst, "at": ts, "seq": _switch_count}
            switched.append(ev)
            _last_switch = ev
            _switch_log.append(ev)
            del _switch_log[:-20]
        _prev_dst[sid] = dst

    stations: dict[str, dict] = {
        gid: {"id": gid, "downlinks": 0, "served": [], "visible": []}
        for gid in sorted(gs_ids)
    }
    for sid, dl in downlinks_by_sat.items():
        for d in dl:
            stations[d["gs"]]["visible"].append(sid)
    for d in downlink_list:
        st = stations[d["gs"]]
        st["downlinks"] += 1
        st["served"].append(d["sat"])
    for gid, st in stations.items():
        st["served"] = sorted(set(st["served"]))
        st["visible"] = sorted(set(st["visible"]))

    return {
        "ts": ts,
        "enabled": True,
        "rule": "每颗卫星按当前轨道位置自选到地面站的最小时延回传路径；路径并集为常驻活跃链路",
        "isl_links": isl_links,
        "downlinks": downlink_list,
        "routes": routes,
        "stations": stations,
        "switches": _switch_count,
        "handover": dict(_last_switch),
        "recent_switches": list(_switch_log[-8:]),
        "stats": {
            "active_isl": len(isl_links),
            "active_downlinks": len(downlink_list),
            "routed": sum(1 for r in routes.values() if r.get("dst")),
            "total": len(routes),
        },
    }
