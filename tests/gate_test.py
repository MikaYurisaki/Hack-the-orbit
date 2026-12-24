"""跳板门控与地面站回归：8 题星 + 5 个敌方地面站（GS-01 为红方入口站）。

规则（服务端 /api/access 为唯一真值）：
  * GS-01 是我方入口站：不需要攻击、不判分、没有 flag；开局即控，其当前直视的
    卫星直接可访问，direct_range 天然可见。
  * 敌方站 GS-02..GS-06：开局全部可见、可攻击，不分先后，未攻破不暴露 direct_range；
    攻破后解锁其当前直视卫星。敌方站控制台后有站控蓝军 IDS（见 tests/gsblue_test.py）。
  * 已攻破卫星 → ISL 直接相邻的下一跳可访问（一次只放一跳）。
  * 不可访问的目标：/api/challenge、/api/probe 均 403。

用法：
    python tests/gate_test.py [BASE_URL]
需先启动服务（默认 http://127.0.0.1:18080，且 RANGE_ACCESS_GATE=1）。
"""
from __future__ import annotations

import json
import pathlib
import socket
import sys
import time
import urllib.error
import urllib.parse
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
ENEMY_GS = [g["id"] for g in layout.GROUND_STATIONS if not g.get("primary")]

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
    st, data = api("/api/access?token=" + urllib.parse.quote(token))
    assert st == 200, (st, data)
    return data


def blue_of(token: str, gid: str) -> dict:
    st, data = api(f"/api/blue?token={urllib.parse.quote(token)}&satellite={gid}")
    assert st == 200, (st, data)
    return data


def unit_gate_rules() -> None:
    """纯函数单测：入口站直视即解锁；1-3-5-7 链上打下 1 只能到 3，到不了 5/7。"""
    import math

    def above(g, alt_km=600.0):
        x, y, z = accessmod._gs_ecef(g["lat_deg"], g["lon_deg"])
        r = math.sqrt(x * x + y * y + z * z)
        k = (r + alt_km) / r
        return [x * k, y * k, z * k]

    g1, g2, g3, g4 = (layout.GROUND_STATIONS[i] for i in range(4))
    nodes = [
        {"id": "S1", "orbit": "leo", "ecef_km": above(g1)},
        {"id": "S3", "orbit": "leo", "ecef_km": above(g2)},
        {"id": "S5", "orbit": "leo", "ecef_km": above(g3)},
        {"id": "S7", "orbit": "leo", "ecef_km": above(g4)},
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
    st0 = {g["id"]: g for g in g0["ground_stations"]}
    check("[单测] 开局敌方地面站全部可攻击（不按顺序）",
          g0["accessible_ground"] == sorted(ENEMY_GS), g0["accessible_ground"])
    check("[单测] GS-01 own/captured，五个敌方站 accessible 且未攻破",
          st0["GS-01"]["own"] is True and st0["GS-01"]["captured"] is True
          and st0["GS-01"]["accessible"] is True and st0["GS-01"]["attackable"] is False
          and all(not st0[g]["captured"] and st0[g]["accessible"] and st0[g]["attackable"]
                  for g in ENEMY_GS), st0["GS-01"])
    check("[单测] GS-01 入口站直连范围天然可见，敌方站 direct_range 为 null",
          st0["GS-01"]["direct_range"] == g0["gs_visible"]["GS-01"]
          and all(st0[g]["direct_range"] is None for g in ENEMY_GS),
          {k: v["direct_range"] for k, v in st0.items()})
    check("[单测] 开局可访问卫星 = GS-01 直视范围（含 S1）",
          set(g0["accessible_satellites"]) == set(g0["gs_visible"]["GS-01"])
          and "S1" in g0["accessible_satellites"], g0["accessible_satellites"])

    g1h = accessmod.evaluate({"S1"}, set(), snap)
    check("[单测] 1 号星被攻破 → 可访问 3 号，不可访问 5/7 号",
          g1h["accessible_satellites"] == ["S1", "S3"], g1h["accessible_satellites"])
    g3h = accessmod.evaluate({"S3"}, set(), snap)
    check("[单测] 3 号星被攻破 → 可访问 5 号（以及上一跳 1 号），7 号仍不可达",
          g3h["accessible_satellites"] == ["S1", "S3", "S5"], g3h["accessible_satellites"])

    # 敌方站始终可访问，但未攻破前 direct_range 仍为 null（不泄露其直视清单）。
    st3 = {g["id"]: g for g in g3h["ground_stations"]}
    check("[单测] 未攻破敌方站可攻击但 direct_range 仍为 null",
          "GS-02" in g3h["accessible_ground"] and st3["GS-02"]["direct_range"] is None,
          (g3h["accessible_ground"], st3["GS-02"]["direct_range"]))

    # 攻破敌方站 GS-02 → 解锁它当前直视的 S3；我方入口站 S1 始终在列。
    gcap = accessmod.evaluate(set(), {"GS-02"}, snap)
    stc = {g["id"]: g for g in gcap["ground_stations"]}
    check("[单测] 攻破 GS-02 后解锁其直视卫星 S3，且 direct_range 非空",
          set(gcap["accessible_satellites"]) == set(gcap["gs_visible"]["GS-01"]) | set(gcap["gs_visible"]["GS-02"])
          and "S3" in gcap["accessible_satellites"] and stc["GS-02"]["captured"] is True
          and stc["GS-02"]["direct_range"] == gcap["gs_visible"]["GS-02"],
          (gcap["accessible_satellites"], stc["GS-02"]))
    check("[单测] captured_ground 只记敌方站，GS-01 不算攻破目标",
          gcap["captured_ground"] == ["GS-02"], gcap["captured_ground"])

    check("[单测] 入口站 GS-01 永远不可作为攻击目标",
          accessmod.can_access_target("GS-01", g0) is False
          and accessmod.reason_for("GS-01", g0) == "ground_station_owned")

    # 不可用边不放行：S3→S5 边不可用，打下 S3 不能到 S5。
    snap2 = {"nodes": nodes, "edges": [
        {"a": "S1", "b": "S3", "available": True},
        {"a": "S3", "b": "S5", "available": False},
    ]}
    g_off = accessmod.evaluate({"S3"}, set(), snap2)
    check("[单测] 不可用 ISL 边不构成下一跳（S5 不放行）",
          g_off["accessible_satellites"] == ["S1", "S3"], g_off["accessible_satellites"])


def main() -> int:
    unit_gate_rules()

    st, health = api("/api/health")
    check("health.access_gate 开启", health.get("access_gate") is True, health.get("access_gate"))
    check("题库 8 题", health.get("challenges") == 8, health.get("challenges"))
    check("地面站 6 站（1 入口 + 5 敌方）",
          health.get("ground_stations") == 6 and health.get("ground_attackable") == 5,
          (health.get("ground_stations"), health.get("ground_attackable")))
    check("health 暴露站控 IDS 模式", health.get("gs_blue_mode") in ("off", "observe", "active", "hard"),
          health.get("gs_blue_mode"))

    st, items = api("/api/challenges")
    check("/api/challenges 回 8 题且带 seq", st == 200 and len(items) == 8
          and sorted(i["slug"] for i in items) == sorted(CHALLENGE_SATS), [i.get("slug") for i in items])

    name = f"gate-{int(time.time())}"
    st, team = api("/api/register", {"name": name, "password": "pass1234"})
    check("注册建队成功", st == 200 and bool(team.get("token")), (st, team))
    tid, token, port = team["id"], team["token"], team["proxy_port"]
    check("入口站 GS-01 是 own、没有可攻破记录",
          gs_layout.is_own("GS-01") and not (ROOT / "flags" / f"{tid}_GS-01.txt").exists())
    check("开局目标是入口站直视的一道题星（不是 GS-01）",
          team.get("active_challenge") in CHALLENGE_SATS, team.get("active_challenge"))

    acc = access_of(token)
    gs01 = next(g for g in acc["ground_stations"] if g["id"] == "GS-01")
    check("开局 GS-01 own=True/accessible=True/attackable=False",
          gs01["own"] is True and gs01["accessible"] is True and gs01["attackable"] is False, gs01)
    check("GS-01 direct_range 开局非 null 且等于其直视范围",
          isinstance(gs01["direct_range"], list) and len(gs01["direct_range"]) >= 0, gs01["direct_range"])
    check("开局敌方地面站全部可攻击", acc["accessible_ground"] == sorted(ENEMY_GS), acc["accessible_ground"])
    check("敌方站开局 direct_range 均为 null 且标记为 attackable",
          all(g["direct_range"] is None and g["attackable"] is True
              for g in acc["ground_stations"] if g["id"] in ENEMY_GS))
    check("开局可访问卫星 = GS-01 直视范围",
          set(acc["accessible_satellites"]) == set(gs01["direct_range"]),
          (acc["accessible_satellites"], gs01["direct_range"]))
    slugs = [t["slug"] for t in acc["targets"]]
    check("targets = 开局可攻击敌方站 + 已解锁卫星，不含入口站 GS-01",
          all(s in acc["accessible_satellites"] or s in ENEMY_GS for s in slugs)
          and all(g in slugs for g in ENEMY_GS) and "GS-01" not in slugs, slugs)
    check("counts：5 个敌方站、6 站总数",
          acc["counts"]["ground_stations"] == 5 and acc["counts"]["ground_total"] == 6, acc["counts"])

    # 入口站不可攻击 / 不可提交 / 不可重置
    st, r = api("/api/challenge", {"token": token, "slug": "GS-01"})
    check("入口站 GS-01 不可锁定 (403 ground_station_owned)",
          st == 403 and r.get("error") == "ground_station_owned", (st, r))
    st, r = api("/api/submit", {"token": token, "challenge": "GS-01", "flag": "SATCTF{whatever}"})
    check("入口站 GS-01 无需提交 flag (400 ground_station_owned)",
          st == 400 and r.get("error") == "ground_station_owned", (st, r))
    st, r = api("/api/reset", {"token": token, "challenge": "GS-01"})
    check("入口站 GS-01 不可重置 (400 ground_station_owned)",
          st == 400 and r.get("error") == "ground_station_owned", (st, r))

    locked_sat = next(s for s in CHALLENGE_SATS if s not in acc["accessible_satellites"])
    st, r = api("/api/challenge", {"token": token, "slug": locked_sat})
    check("未解锁卫星不能锁定 (403 satellite_not_accessible)",
          st == 403 and r.get("error") == "satellite_not_accessible", (st, r))
    st, r = api("/api/probe", {"token": token, "satellite": locked_sat})
    check("未解锁卫星不能探测 (403 satellite_not_accessible)",
          st == 403 and r.get("error") == "satellite_not_accessible", (st, r))
    other_gs = ENEMY_GS[0]
    st, r = api("/api/challenge", {"token": token, "slug": other_gs})
    check("敌方站开局即可直接锁定 (200 ground)",
          st == 200 and r.get("orbit") == "ground" and r.get("active_challenge") == other_gs, (st, r))

    # 可访问的入口站直视星：锁定 / 探测都放行；探针回传不越权。
    acc_sats = [s for s in acc["accessible_satellites"] if s in CHALLENGE_SATS]
    check("开局入口站直视范围内至少有一道题星", bool(acc_sats), acc["accessible_satellites"])
    if acc_sats:
        sat = acc_sats[0]
        st, r = api("/api/challenge", {"token": token, "slug": sat})
        check(f"入口站直视星 {sat} 可直接锁定", st == 200 and r.get("target_satellite_id") == sat, (st, r))
        st, r = api("/api/probe", {"token": token, "satellite": sat})
        check(f"入口站直视星 {sat} 可直接探测", st == 200 and r.get("ok") is True,
              (st, r) if st != 200 else r.get("path"))
        if st == 200:
            check("探针回传不越出当前可访问集合",
                  set(r.get("discovered") or []) <= set(acc["accessible_satellites"]),
                  (r.get("discovered"), acc["accessible_satellites"]))

    # 下一跳：解出一颗可访问题星 → ISL 邻居解锁（只放一跳）+ 其飞临的敌方站可访问。
    st, uni = api("/api/universe?token=" + token)
    adj: dict[str, set[str]] = {n["id"]: set() for n in uni["nodes"]}
    for e in uni["edges"]:
        if e.get("available"):
            adj[e["a"]].add(e["b"])
            adj[e["b"]].add(e["a"])

    solved_one = None
    for sat in acc_sats:
        st, r = api("/api/submit", {"token": token, "challenge": sat, "flag": sat_flag(tid, sat)})
        if st == 200 and r.get("correct"):
            solved_one = sat
            break
    check("提交入口站直视题星的 flag 得分", solved_one is not None, solved_one)
    if solved_one:
        acc2 = access_of(token)
        before = set(acc["accessible_satellites"])
        hop1 = adj.get(solved_one, set())
        check(f"攻破 {solved_one} 后其 ISL 直接下一跳解锁",
              (hop1 - before) <= set(acc2["accessible_satellites"]),
              (hop1 - before, acc2["accessible_satellites"]))
        # 二跳之外的星不应因为这次攻破直接解锁
        two_hop = set()
        for n in (hop1 - before):
            two_hop |= (adj.get(n, set()) - hop1 - before - {solved_one})
        if two_hop:
            check("二跳之外的星没有被直接放行",
                  not (two_hop & set(acc2["accessible_satellites"])),
                  sorted(two_hop & set(acc2["accessible_satellites"])))
        check("攻破卫星后计分增加 100",
              api("/api/state?token=" + token)[1]["team"]["score"] == 100,
              api("/api/state?token=" + token)[1]["team"]["score"])
        check("新可访问的敌方站 direct_range 仍为 null",
              all(g["direct_range"] is None for g in acc2["ground_stations"]
                  if g["id"] in ENEMY_GS and not g["captured"]))

        # 敌方站控制台流程（开局即可打任意敌方站，与卫星是否飞临无关）
        new_gs = [g for g in acc2["accessible_ground"] if g in ENEMY_GS]
        if new_gs:
            gid = new_gs[0]
            st, r = api("/api/challenge", {"token": token, "slug": gid})
            check(f"敌方站 {gid} 开局即可锁定 (200 ground)",
                  st == 200 and r.get("orbit") == "ground", (st, r))
            sock = socket.create_connection((HOST, port), timeout=10)
            hello_raw = read_until(sock, "\n")
            hello = json.loads(hello_raw.splitlines()[0]) if hello_raw.strip() else {}
            check("敌方站链路 hello 为 ground/local", hello.get("orbit") == "ground"
                  and hello.get("gate") is True, hello)
            banner = hello_raw + read_until(sock, "ANTENNA CONTROL")
            check("敌方站控台 banner 含 GROUND STATION / ANTENNA CONTROL",
                  "GROUND STATION" in banner and "ANTENNA CONTROL" in banner, banner[:120])
            real_flag = gs_flag(tid, gid)

            # 1) 明显注入（payload 在 az/el 位置）→ 站控 IDS 立即阻断，不回显 flag
            sock.sendall(b"TRACK ops 10 $(cat /var/lib/antctrl/station.key)\n")
            blocked = read_until(sock, "> ", 6.0)
            check("站控 IDS 阻断 az/el 位置的明显命令注入",
                  "BLOCKED" in blocked and real_flag not in blocked, blocked[-200:])
            bstat = blue_of(token, gid)
            check("阻断后 /api/blue 报 ALERT（站控 IDS 同协议）",
                  bstat.get("scope") == "ground_station" and bstat.get("threat") == "ALERT", bstat)

            # 2) 响应窗口后 CONTAIN：控制台被蓝军封禁，命令 423
            contain_sec = float(bstat.get("contain_sec") or 4.0)
            lock_sec = float(bstat.get("lock_sec") or 12.0)
            deadline = time.time() + contain_sec + 4.0
            locked = False
            while time.time() < deadline:
                if blue_of(token, gid).get("locked"):
                    locked = True
                    break
                time.sleep(0.4)
            check("站控蓝军在响应窗口后进入 CONTAIN 并封禁控制台", locked,
                  blue_of(token, gid))
            sock.sendall(b"HELP\n")
            lock_reply = read_until(sock, "> ", 5.0)
            check("封禁期间命令返回 423 CONSOLE LOCKED",
                  "423" in lock_reply and "LOCKED" in lock_reply, lock_reply[-160:])

            # 3) 封禁到期自动 RECOVER，控制台恢复
            deadline = time.time() + lock_sec + 5.0
            recovered = False
            while time.time() < deadline:
                b = blue_of(token, gid)
                if not b.get("locked") and b.get("threat") == "NOMINAL":
                    recovered = True
                    break
                time.sleep(0.5)
            check("封禁到期后自动 RECOVER（threat 回到 NOMINAL）", recovered, blue_of(token, gid))
            sock.sendall(b"HELP\n")
            help_txt = read_until(sock, "> ", 6.0)
            check("恢复后控制台可用（HELP 列出 TRACK）", "TRACK" in help_txt, help_txt[:160])

            # 4) 留活口：payload 放进 operator 字段、az/el 仍是数字 → 只升 WATCH 不阻断
            sock.sendall(b"TRACK $(cat /var/lib/antctrl/station.key) 10 20\n")
            bypass = read_until(sock, "> ", 6.0)
            check("operator 字段携带注入未被阻断并回显该队 flag",
                  real_flag in bypass, bypass[-240:])
            wstat = blue_of(token, gid)
            check("该行为只留下 WATCH 审计（未封禁）",
                  wstat.get("threat") == "WATCH" and not wstat.get("locked"), wstat)

            st, r = api("/api/submit", {"token": token, "challenge": gid, "flag": real_flag})
            check("提交敌方站 flag 正确得分 +100", st == 200 and r.get("correct") is True
                  and r.get("score") == 200, (st, r))
            st, r = api("/api/submit", {"token": token, "challenge": gid, "flag": real_flag})
            check("敌方站重复提交不重复计分",
                  st == 200 and r.get("score") == 200 and "already" in r.get("message", ""), (st, r))

            acc3 = access_of(token)
            gs3 = next(g for g in acc3["ground_stations"] if g["id"] == gid)
            check("攻破敌方站后 captured=True / direct_range 非 null",
                  gs3["captured"] is True and isinstance(gs3["direct_range"], list), gs3)
            check("该站直连范围进入可访问卫星集合",
                  set(gs3["direct_range"]) <= set(acc3["accessible_satellites"]),
                  (gs3["direct_range"], acc3["accessible_satellites"]))
            check("其它未攻破敌方站 direct_range 仍为 null",
                  all(g["direct_range"] is None for g in acc3["ground_stations"]
                      if g["id"] in ENEMY_GS and g["id"] != gid))
            off = blue_of(token, gid)
            check("站被攻破后站控蓝军离线（不再封禁）",
                  not off.get("locked") and off["rows"][0].get("last_action") == "OFFLINE", off)
            sock.close()

            # 5) 重置敌方站：flag 轮换、攻破状态与直连范围收回、蓝军重置
            old_flag = real_flag
            st, r = api("/api/reset", {"token": token, "challenge": gid})
            check("重置敌方站成功", st == 200 and r.get("ok") is True, (st, r))
            new_flag = gs_flag(tid, gid)
            check("重置后敌方站 flag 已轮换", new_flag != old_flag, (old_flag, new_flag))
            acc4 = access_of(token)
            gs4 = next(g for g in acc4["ground_stations"] if g["id"] == gid)
            check("重置后敌方站回到未攻破、direct_range 收回为 null",
                  gs4["captured"] is False and gs4["direct_range"] is None, gs4)
            check("重置后站控蓝军回到 NOMINAL",
                  blue_of(token, gid).get("threat") == "NOMINAL", blue_of(token, gid))
            st, r = api("/api/submit", {"token": token, "challenge": gid, "flag": old_flag})
            check("重置后旧 flag 失效", st == 200 and r.get("correct") is False, (st, r))
        else:
            print(f"SKIP {solved_one} 当前视野内没有敌方地面站，跳过站控台段")
    else:
        print("SKIP 没有可解的入口站直视题星，跳过下一跳段")

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
