"""常驻通信链路（backbone）回归。

验证两件事：
  1. 每颗卫星按当前位置自选一条到地面站的回传路径，路径闭于地面站；
     路径并集（ISL 回传树 + 星地出口）构成活跃链路，始终下发、不依赖选中；
  2. 卫星位置变化导致出口站切换时，switches/handover 如实记录。

用法：python tests/backbone_test.py [BASE_URL]
"""
from __future__ import annotations

import json
import math
import pathlib
import sys
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import backbone  # noqa: E402
from app import config as layout  # noqa: E402
from app import access as accessmod  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"

passed = 0
failed = 0


def check(name: str, ok: bool, detail="") -> None:
    global passed, failed
    if ok:
        passed += 1
        print("PASS " + name)
    else:
        failed += 1
        print("FAIL " + name + ((" :: " + str(detail)) if detail else ""))


def api(path: str):
    with urllib.request.urlopen(BASE + path, timeout=20) as resp:
        return json.load(resp)


def above(gid: str, alt_km: float = 550.0):
    """地面站正上方 alt_km 的 ECEF（用于构造可控几何）。"""
    g = next(x for x in layout.GROUND_STATIONS if x["id"] == gid)
    gx, gy, gz = accessmod._gs_ecef(g["lat_deg"], g["lon_deg"])
    norm = math.sqrt(gx * gx + gy * gy + gz * gz)
    r = layout.EARTH_RADIUS_KM + alt_km
    return (gx / norm * r, gy / norm * r, gz / norm * r)


def above_ll(lat_deg: float, lon_deg: float, alt_km: float = 550.0):
    """任意经纬度正上方 alt_km 的 ECEF。"""
    la, lo = math.radians(lat_deg), math.radians(lon_deg)
    r = layout.EARTH_RADIUS_KM + alt_km
    return (r * math.cos(la) * math.cos(lo), r * math.cos(la) * math.sin(lo), r * math.sin(la))


def dist(a, b) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def snap(nodes_pos, edges, ts="2026-01-01T00:00:00+00:00"):
    nodes = [
        {"id": sid, "ecef_km": list(pos), "orbit": "leo"}
        for sid, pos in nodes_pos.items()
    ]
    return {"ts": ts, "nodes": nodes, "edges": edges}


def unit_tests() -> None:
    backbone.reset_state()
    # 1) 两颗星都在 GS-01 视野内：各自直连回传，路径止于地面站
    p1 = above("GS-01")
    s = snap({"S1": p1}, [])
    bb = backbone.build(s)
    r = bb["routes"]["S1"]
    check("single sat route closes at GS-01", r["path"] == ["S1", "GS-01"] and r["dst"] == "GS-01", r)
    check("single sat downlink generated", len(bb["downlinks"]) == 1
          and bb["downlinks"][0]["sat"] == "S1" and bb["downlinks"][0]["gs"] == "GS-01", bb["downlinks"])
    check("downlink physical params present",
          bb["downlinks"][0]["elevation_deg"] is not None
          and bb["downlinks"][0]["elevation_deg"] >= 45
          and bb["downlinks"][0]["delay_ms"] > 1.0, bb["downlinks"][0])
    check("active link union has no ISL for direct pair", bb["isl_links"] == [], bb["isl_links"])

    # 2) S2 谁都不直视，但和 S1 有一条可用 ISL：经 S1 回传，链路成为 S2→S1→GS-01
    backbone.reset_state()
    far = (above("GS-06", alt_km=25000.0))  # 在库鲁上空、但给 S2 一个不属于 LEO 的轨道高度
    p2 = above("GS-01", alt_km=1200.0)
    # 让 S2 在 GS-06 天顶之外：先算它在 GS-01 上方远处，但这里通过构造一条 ISL 接 S1
    s2 = snap({"S1": p1, "S2": far}, [
        {"a": "S1", "b": "S2", "available": True, "distance_km": 5000.0, "kind": "ring"},
    ])
    bb2 = backbone.build(s2)
    r2 = bb2["routes"]["S2"]
    # 远星如果对某个站仍直视会直连（那也合法）；这里只要求：路径闭于地面站、要么经 S1 要么直连
    check("relay sat route closes at a station", bool(r2["path"]) and r2["path"][-1].startswith("GS-"), r2)
    check("relay path either direct or via S1",
          len(r2["path"]) == 2 or r2["path"][1] == "S1", r2)
    # 强制不可直视：把 S2 放在太阳方向 30000km 处，只能经 S1 中继
    backbone.reset_state()
    s3 = snap({"S1": p1, "S2": (30000.0, 0.0, 0.0)}, [
        {"a": "S1", "b": "S2", "available": True, "distance_km": 24000.0, "kind": "ring"},
    ])
    bb3 = backbone.build(s3)
    r3 = bb3["routes"]["S2"]
    check("no-direct sat relays via neighbor", r3["path"] == ["S2", "S1", "GS-01"], r3)
    isl = {(l["from"], l["to"]) for l in bb3["isl_links"]}
    check("active ISL directed toward ground", ("S2", "S1") in isl, bb3["isl_links"])
    dl = bb3["downlinks"][0] if bb3["downlinks"] else {}
    check("downlink users include relayed sat", sorted(dl.get("users", [])) == ["S1", "S2"], dl)

    # 3) 不可用 ISL 不参与路由：S2 在南太平洋低轨上空（所有地面站仰角为负），
    #    唯一 ISL 又不可用 → 无路可走
    backbone.reset_state()
    s4 = snap({"S1": p1, "S2": above_ll(0.0, -140.0)}, [
        {"a": "S1", "b": "S2", "available": False, "distance_km": 6000.0, "kind": "ring"},
    ])
    bb4 = backbone.build(s4)
    check("unavailable ISL ignored", bb4["routes"]["S2"]["status"] == "no_path", bb4["routes"]["S2"])
    check("unavailable ISL not in active links", all(
        not (l["a"] == "S2" or l["b"] == "S2") for l in bb4["isl_links"]), bb4["isl_links"])

    # 4) 卫星移动：GS-01 上空 → GS-02 上空，出口站切换被记录
    backbone.reset_state()
    backbone.build(snap({"S1": above("GS-01")}, []))
    bb5 = backbone.build(snap({"S1": above("GS-02")}, []))
    check("station switch counted", bb5["switches"] == 1, bb5["switches"])
    check("handover record carries from/to",
          bb5["handover"].get("from") == "GS-01" and bb5["handover"].get("to") == "GS-02",
          bb5["handover"])
    check("route destination follows new station",
          bb5["routes"]["S1"]["dst"] == "GS-02", bb5["routes"]["S1"])
    bb6 = backbone.build(snap({"S1": above("GS-02")}, []))
    check("same position does not double count", bb6["switches"] == 1, bb6["switches"])
    backbone.reset_state()


def http_tests() -> None:
    univ = api("/api/universe")
    bb = univ.get("backbone") or {}
    sats = [n["id"] for n in univ["nodes"]]
    check("universe carries backbone", bool(bb.get("enabled")), list(univ.keys()))
    check("all satellites routed to a station",
          bb.get("stats", {}).get("routed") == len(sats)
          and bb.get("stats", {}).get("total") == len(sats), bb.get("stats"))
    routes = bb.get("routes") or {}
    check("every route path ends at a GS",
          all(r.get("path") and r["path"][-1].startswith("GS-") for r in routes.values()),
          {k: v.get("path") for k, v in routes.items() if not v.get("path")})
    check("every route path starts at its own sat",
          all(r["path"][0] == k for k, r in routes.items()))
    check("active ISL links are directed toward a GS",
          all(l["from"] in routes and l["to"] in routes
              for l in bb.get("isl_links") or []), bb.get("isl_links"))
    check("active ISL really is used by some route",
          all(any((l["from"], l["to"]) in list(zip(r["path"], r["path"][1:]))
                  or (l["to"], l["from"]) in list(zip(r["path"], r["path"][1:]))
                  for r in routes.values())
              for l in bb.get("isl_links") or []))
    downs = bb.get("downlinks") or []
    check("downlinks have elevation / range / delay",
          bool(downs) and all(d.get("elevation_deg") is not None and d.get("range_km")
                              and d.get("delay_ms") for d in downs), downs[:2])
    check("downlink stations all exist",
          all(d["gs"] in {g["id"] for g in layout.GROUND_STATIONS} for d in downs))
    # 拓扑入口同源
    topo = api("/api/topology?orbit=all")
    check("topology(all) shares the same backbone shape",
          bool((topo.get("backbone") or {}).get("routes")), list(topo.keys()))
    # 可见范围过滤：带 token 的 universe 不泄露未知节点的链路
    req = urllib.request.Request(BASE + "/api/register", data=json.dumps(
        {"name": "bb-" + str(int(__import__("time").time())), "password": "orbit123"}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        team = json.load(resp)
    tok = urllib.parse.quote(team["token"])
    scoped = api(f"/api/universe?token={tok}&scope=visible")
    ids = {n["id"] for n in scoped["nodes"]}
    sbb = scoped.get("backbone") or {}
    check("scoped isl links stay inside visible nodes",
          all(l["a"] in ids and l["b"] in ids for l in sbb.get("isl_links") or []))
    check("scoped downlinks stay inside visible nodes",
          all(d["sat"] in ids for d in sbb.get("downlinks") or []))
    check("scoped routes stay inside visible nodes",
          all(all(p in ids or p.startswith("GS-") for p in r["path"])
              for r in (sbb.get("routes") or {}).values()))


if __name__ == "__main__":
    unit_tests()
    try:
        http_tests()
    except Exception as exc:  # noqa: BLE001
        failed += 1
        print("FAIL http::", type(exc).__name__, exc)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
