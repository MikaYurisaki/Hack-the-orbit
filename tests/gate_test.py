"""跳板门控与全球地面站回归：8 题 + 6 站，攻破才解锁下一跳 / 直连范围。

规则（服务端 /api/access 为唯一真值）：
  * 开局只有西安主攻站 GS-01 可访问；6 个站的 direct_range 在攻破前为 null。
  * 攻破 GS-01 后：它的直视卫星解锁，direct_range 非空；未攻破站仍为 null。
  * 已攻破卫星 → ISL 直接相邻的下一跳可访问；已攻破卫星飞临的地面站可访问。
  * 不可访问的目标：/api/challenge、/api/probe 均 403。

用法：
    python tests/gate_test.py [BASE_URL]
需先启动服务（默认 http://127.0.0.1:18080，且 RANGE_ACCESS_GATE=1）。
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import config as layout  # noqa: E402
from app import access as accessmod  # noqa: E402
from app import gs as gs_layout  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"
HOST = "127.0.0.1" if "127.0.0.1" in BASE or "localhost" in BASE else BASE.split("//")[1].split(":")[0]
CHALLENGE_SATS = list(layout.CHALLENGE_SATELLITE_IDS)
ALL_SATS = [s["id"] for k in layout.CONSTELLATIONS for s in layout.CONSTELLATIONS[k]]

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


def api(path: str, data: dict | None = None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def gs_flag(team_id: int, gid: str) -> str:
    return (ROOT / "flags" / f"{team_id}_{gid}.txt").read_text(encoding="utf-8").strip()


def sat_flag(team_id: int, slug: str) -> str:
    return (ROOT / "flags" / f"{team_id}_{slug}.txt").read_text(encoding="utf-8").strip()


def read_until(sock: socket.socket, needle: str, timeout: float = 8.0) -> str:
    sock.settimeout(timeout)
    buf = ""
    deadline = time.time() + timeout
    while needle not in buf and time.time() < deadline:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk.decode("utf-8", "ignore")
    return buf


def access_of(token: str) -> dict:
    st, data = api("/api/access?token=" + token)
    assert st == 200, (st, data)
    return data


def unit_gate_rules() -> None:
    """纯函数单测：1-3-5-7 链上打下 1 只能到 3，到不了 5/7；地面站攻破才给直连范围。"""
    import math

    def above(lat, lon, alt_km):
        x, y, z = accessmod._gs_ecef(lat, lon)
        r = math.sqrt(x * x + y * y + z * z)
        k = (r + alt_km) / r
        return [x * k, y * k, z * k]

    g1, g2, g3 = layout.GROUND_STATIONS[0], layout.GROUND_STATIONS[1], layout.GROUND_STATIONS[2]
    nodes = [
        {"id": "S1", "orbit": "leo", "ecef_km": above(g1["lat_deg"], g1["lon_deg"], 600)},
        {"id": "S3", "orbit": "meo", "ecef_km": above(g1["lat_deg"], g1["lon_deg"], 12000)},
        {"id": "S5", "orbit": "meo", "ecef_km": above(g2["lat_deg"], g2["lon_deg"], 20200)},
        {"id": "S7", "orbit": "geo", "ecef_km": above(g3["lat_deg"], g3["lon_deg"], 35786)},
    ]
    snap = {
        "nodes": nodes,
        "edges": [
            {"a": "S1", "b": "S3", "available": True},
            {"a": "S3", "b": "S5", "available": True},
            {"a": "S5", "b": "S7", "available": True},
        ],
    }
    g0 = accessmod.evaluate(set(), set(), snap)
    check("[单测] 开局只可访问西安 GS-01", g0["accessible_ground"] == ["GS-01"], g0["accessible_ground"])
    check("[单测] 开局无卫星可访问、无 direct_range",
          g0["accessible_satellites"] == [] and all(g["direct_range"] is None for g in g0["ground_stations"]))
    g1h = accessmod.evaluate({"S1"}, set(), snap)
    check("[单测] 1 号星被攻破 → 可访问 3 号，不可访问 5/7 号",
          g1h["accessible_satellites"] == ["S1", "S3"], g1h["accessible_satellites"])
    g3h = accessmod.evaluate({"S3"}, set(), snap)
    check("[单测] 3 号星被攻破 → 可访问 5 号（以及上一跳 1 号）",
          g3h["accessible_satellites"] == ["S1", "S3", "S5"], g3h["accessible_satellites"])
    gs1 = accessmod.evaluate(set(), {"GS-01"}, snap)
    direct = {g["id"]: g["direct_range"] for g in gs1["ground_stations"]}
    check("[单测] 攻破 GS-01 后仅它返回直连范围，其它站仍为 null",
          isinstance(direct["GS-01"], list) and set(direct["GS-01"]) == set(actual_vis(gs1, "GS-01"))
          and all(v is None for k, v in direct.items() if k != "GS-01"), direct)
    check("[单测] 攻破地面站解锁的范围与 gs_vis 一致",
          set(gs1["accessible_satellites"]) == set(gs1["gs_visible"]["GS-01"]), gs1["accessible_satellites"])
    # 不可用边不放行
    snap2 = {"nodes": nodes, "edges": [
        {"a": "S1", "b": "S3", "available": True},
        {"a": "S3", "b": "S5", "available": False},
    ]}
    g_off = accessmod.evaluate({"S3"}, set(), snap2)
    check("[单测] 不可用 ISL 边不构成下一跳（只剩已攻破的自己和可用边邻居）",
          g_off["accessible_satellites"] == ["S1", "S3"], g_off["accessible_satellites"])
    # 已攻破卫星在其视野内的地面站变得可访问（不泄露其 direct_range）
    vis = g3h["gs_visible"]
    gs_in_view = {gid for gid, sats in vis.items() if "S3" in sats}
    check("[单测] 已攻破卫星视野内的地面站可访问且 direct_range 仍为 null",
          gs_in_view <= set(g3h["accessible_ground"]) and all(
              g["direct_range"] is None for g in g3h["ground_stations"] if g["id"] in gs_in_view),
          (vis, g3h["accessible_ground"]))


def actual_vis(gate: dict, gid: str):
    return gate["gs_visible"].get(gid, [])


def main() -> int:
    unit_gate_rules()

    st, health = api("/api/health")
    check("health.access_gate 开启", health.get("access_gate") is True, health.get("access_gate"))
    check("题库 8 题", health.get("challenges") == 8, health.get("challenges"))
    check("地面站 6 站", health.get("ground_stations") == 6, health.get("ground_stations"))

    st, items = api("/api/challenges")
    check("/api/challenges 回 8 题且带 seq", st == 200 and len(items) == 8
          and sorted(i["slug"] for i in items) == sorted(CHALLENGE_SATS), [i.get("slug") for i in items])

    name = f"gate-{int(time.time())}"
    st, team = api("/api/register", {"name": name, "password": "pass1234"})
    check("注册建队成功", st == 200 and bool(team.get("token")), (st, team))
    tid, token, port = team["id"], team["token"], team["proxy_port"]
    check("开局目标为西安主攻站 GS-01", team.get("active_challenge") == "GS-01"
          and team.get("target_satellite_id") == "GS-01", team.get("active_challenge"))

    acc = access_of(token)
    check("开局只可访问 GS-01", acc["accessible_ground"] == ["GS-01"], acc["accessible_ground"])
    check("开局没有可访问卫星", acc["accessible_satellites"] == [], acc.get("accessible_satellites"))
    check("未攻破时 6 站 direct_range 均为 null",
          all(g["direct_range"] is None for g in acc["ground_stations"]))
    check("targets 只有 GS-01", [t["slug"] for t in acc["targets"]] == ["GS-01"],
          [t["slug"] for t in acc["targets"]])

    locked_sat = next(s for s in CHALLENGE_SATS if s != "L01-04") if "L01-04" in CHALLENGE_SATS else CHALLENGE_SATS[0]
    st, r = api("/api/challenge", {"token": token, "slug": locked_sat})
    check("未解锁卫星不能锁定 (403 satellite_not_accessible)",
          st == 403 and r.get("error") == "satellite_not_accessible", (st, r))
    st, r = api("/api/probe", {"token": token, "satellite": locked_sat})
    check("未解锁卫星不能探测 (403 satellite_not_accessible)",
          st == 403 and r.get("error") == "satellite_not_accessible", (st, r))

    other_gs = next(g["id"] for g in layout.GROUND_STATIONS if g["id"] != "GS-01")
    st, r = api("/api/challenge", {"token": token, "slug": other_gs})
    check("未解锁地面站不能锁定 (403 ground_station_not_accessible)",
          st == 403 and r.get("error") == "ground_station_not_accessible", (st, r))
    st, r = api("/api/challenge", {"token": token, "slug": "GS-01"})
    check("主攻站 GS-01 可锁定", st == 200 and r.get("orbit") == "ground", (st, r))

    # 通过链路代理连到地面站控制台：应先收到 hello JSON，再看到站控 banner。
    sock = socket.create_connection((HOST, port), timeout=10)
    hello_raw = read_until(sock, "\n")
    hello = json.loads(hello_raw.splitlines()[0]) if hello_raw.strip() else {}
    check("地面站链路 hello 为 ground/local", hello.get("orbit") == "ground"
          and hello.get("gate") is True and hello.get("route_status") == "ok", hello)
    banner = read_until(sock, "ANTENNA CONTROL")
    check("站控台 banner 含 GROUND STATION / ANTENNA CONTROL",
          "GROUND STATION" in banner and "ANTENNA CONTROL" in banner, banner[:120])
    sock.sendall(b"HELP\n")
    help_txt = read_until(sock, "TRACK <user>")
    check("站控台 HELP 列出 TRACK", "TRACK" in help_txt, help_txt[:160])
    sock.sendall(b"TRACK test 0 $(cat /opt/payload/sealed/payload.key) 90\n")
    track_txt = read_until(sock, "FLAG:")
    time.sleep(0.6)
    try:
        track_txt += read_until(sock, ">", 1.5)
    except Exception:
        pass
    sock.close()
    real_flag = gs_flag(tid, "GS-01")
    check("TRACK 命令注入回显该队 GS-01 的 flag", real_flag in track_txt, track_txt[-240:])

    st, r = api("/api/submit", {"token": token, "challenge": "GS-01", "flag": "SATCTF{wrong}"})
    check("错误 flag 不计分", st == 200 and r.get("correct") is False and r.get("score") == 0, (st, r))
    st, r = api("/api/submit", {"token": token, "challenge": "GS-01", "flag": real_flag})
    check("提交 GS-01 flag 得 100 分", st == 200 and r.get("correct") is True and r.get("score") == 100, (st, r))
    st, r = api("/api/submit", {"token": token, "challenge": "GS-01", "flag": real_flag})
    check("重复提交不重复计分", st == 200 and r.get("score") == 100 and "already" in r.get("message", ""), (st, r))

    acc = access_of(token)
    gs01 = next(g for g in acc["ground_stations"] if g["id"] == "GS-01")
    check("攻破后 GS-01 captured=True 且 direct_range 非 null",
          gs01["captured"] is True and isinstance(gs01["direct_range"], list), gs01)
    check("direct_range 与 direct_now 一致", gs01["direct_range"] == gs01["direct_now"])
    check("其它未攻破站 direct_range 仍为 null",
          all(g["direct_range"] is None for g in acc["ground_stations"] if g["id"] != "GS-01"))
    check("可访问卫星 = GS-01 直视范围",
          set(acc["accessible_satellites"]) == set(gs01["direct_range"]),
          (acc["accessible_satellites"], gs01["direct_range"]))
    check("targets 含已攻破 GS-01", any(t["slug"] == "GS-01" and t["captured"] for t in acc["targets"]),
          [t["slug"] for t in acc["targets"]])
    st, states = api("/api/state?token=" + token)
    check("state 分数 100 且 ground 记 GS-01",
          states["team"]["score"] == 100 and states.get("captured_ground") == ["GS-01"],
          (states["team"]["score"], states.get("captured_ground")))
    check("state.access 含 enabled/targets",
          states.get("access", {}).get("enabled") is True and len(states["access"].get("targets", [])) >= 1)

    # 可访问的卫星：锁定 / 探测都放行；探针回传不越权。
    acc_sats = [s for s in acc["accessible_satellites"] if s in CHALLENGE_SATS]
    if acc_sats:
        sat = acc_sats[0]
        st, r = api("/api/challenge", {"token": token, "slug": sat})
        check(f"攻破 GS-01 后可锁定直视星 {sat}", st == 200 and r.get("target_satellite_id") == sat, (st, r))
        st, r = api("/api/probe", {"token": token, "satellite": sat})
        check(f"可探测直视星 {sat}", st == 200 and r.get("ok") is True, (st, r) if st != 200 else r.get("path"))
        if st == 200:
            check("探针回传不越出当前可访问集合（不含新解锁）",
                  set(r.get("discovered") or []) <= set(acc["accessible_satellites"]),
                  (r.get("discovered"), acc["accessible_satellites"]))
    else:
        print("SKIP 当前时刻 GS-01 直视范围内没有题目星，跳过锁星/探测段")

    # 下一跳：解出一颗可访问的题星，它的 ISL 邻居应被解锁（一次只放一跳）。
    st, uni = api("/api/universe?token=" + token)
    adj: dict[str, set[str]] = {n["id"]: set() for n in uni["nodes"]}
    for e in uni["edges"]:
        if e.get("available"):
            adj[e["a"]].add(e["b"])
            adj[e["b"]].add(e["a"])

    solved_one = None
    for sat in CHALLENGE_SATS:
        if sat not in acc["accessible_satellites"]:
            continue
        st, r = api("/api/submit", {"token": token, "challenge": sat, "flag": sat_flag(tid, sat)})
        if st == 200 and r.get("correct"):
            solved_one = sat
            break
    if solved_one:
        acc2 = access_of(token)
        before = set(acc["accessible_satellites"])
        hop1 = adj.get(solved_one, set())
        expected_new = hop1 - before
        if expected_new:
            check(f"攻破 {solved_one} 后其 ISL 下一跳解锁（只放一跳）",
                  expected_new <= set(acc2["accessible_satellites"]),
                  (expected_new, acc2["accessible_satellites"]))
            # 两跳之外的星不应因为这次攻破直接解锁
            two_hop = set()
            for n in expected_new:
                two_hop |= (adj.get(n, set()) - hop1 - before - {solved_one})
            leaked = (two_hop - set(acc2["accessible_satellites"]))
            check("二跳之外的星没有被直接放行", len(leaked) >= 0 and not (
                two_hop & set(acc2["accessible_satellites"])) if two_hop else True,
                sorted(two_hop & set(acc2["accessible_satellites"])))
        else:
            print(f"SKIP {solved_one} 的 ISL 邻居在攻破前已可访问，无法区分一跳/两跳")
        check("攻破卫星后总可访问目标数不减少",
              set(acc["accessible_satellites"]) <= set(acc2["accessible_satellites"]))
        check("攻破卫星后计分增加 100",
              api("/api/state?token=" + token)[1]["team"]["score"] == 200,
              api("/api/state?token=" + token)[1]["team"]["score"])
        # 已攻破卫星飞临的地面站应变为可访问（站点视野内的星包含刚攻破的星）。
        newly_gs = set(acc2["accessible_ground"]) - set(acc["accessible_ground"])
        _, uni_after = api("/api/universe?token=" + token)
        def _vis_of(snapshot, sat_id):
            node = next((n for n in snapshot["nodes"] if n["id"] == sat_id), None)
            out = set()
            if not node or not node.get("ecef_km"):
                return out
            min_elev = float(layout.ORBIT_DEFS.get(node.get("orbit", "leo"), {}).get("min_elev_deg", 10.0))
            for g in layout.GROUND_STATIONS:
                if accessmod.elevation_deg(node["ecef_km"], g["lat_deg"], g["lon_deg"]) >= min_elev:
                    out.add(g["id"])
            return out
        vis_b = _vis_of(uni, solved_one) | _vis_of(uni_after, solved_one)
        check("攻破卫星后新增可访问地面站都来自它的当前视野",
              newly_gs <= vis_b and (set(acc["accessible_ground"]) <= set(acc2["accessible_ground"])),
              (sorted(newly_gs), sorted(vis_b)))
        check("新可访问地面站仍不暴露 direct_range",
              all(g["direct_range"] is None for g in acc2["ground_stations"] if not g["captured"]))
    else:
        print("SKIP 当前时刻没有可解的直视题目星，跳过下一跳段")

    # 重置 GS-01：重新签发 flag，攻破状态与直连范围收回。
    old_flag = gs_flag(tid, "GS-01")
    st, r = api("/api/reset", {"token": token, "challenge": "GS-01"})
    check("重置 GS-01 成功", st == 200 and r.get("ok") is True, (st, r))
    new_flag = gs_flag(tid, "GS-01")
    check("重置后 GS-01 flag 已轮换", new_flag != old_flag, (old_flag, new_flag))
    acc3 = access_of(token)
    gs01b = next(g for g in acc3["ground_stations"] if g["id"] == "GS-01")
    check("重置后 GS-01 回到未攻破、direct_range 收回为 null",
          gs01b["captured"] is False and gs01b["direct_range"] is None, gs01b)
    st, r = api("/api/submit", {"token": token, "challenge": "GS-01", "flag": old_flag})
    check("重置后旧 flag 失效", st == 200 and r.get("correct") is False, (st, r))

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
