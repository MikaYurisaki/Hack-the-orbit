"""端到端回归测试：三轨道多星座 + 一星一题 + 五类载荷 + 判分闭环。

用法：
    python tests/integration_test.py [BASE_URL]

默认 BASE_URL=http://127.0.0.1:18080。需要先启动服务。
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# 测试自己知道星座布局（family 只用于挑靶子），选手接口不暴露它。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import config as layout  # noqa: E402

FAMILY_OF = {
    spec["id"]: spec["family"]
    for orbit in layout.CONSTELLATIONS
    for spec in layout.CONSTELLATIONS[orbit]
}

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18080"
HOST = "127.0.0.1" if "127.0.0.1" in BASE or "localhost" in BASE else BASE.split("//")[1].split(":")[0]


def api(path: str, data: dict | None = None) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def drain(sock: socket.socket, wait: float = 1.0) -> str:
    sock.settimeout(wait)
    out = b""
    try:
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            out += chunk
    except Exception:
        pass
    return out.decode("utf-8", "ignore")


def connect(port: int) -> tuple[socket.socket, str]:
    sock = socket.create_connection((HOST, port), timeout=15)
    return sock, drain(sock, 1.2)


def run(port: int, commands: list[str]) -> str:
    sock, out = connect(port)
    for cmd in commands:
        sock.sendall((cmd + "\n").encode())
        time.sleep(0.25)
        out += drain(sock, 1.0)
    sock.close()
    return out


def submit(token: str, flag: str, slug: str) -> dict:
    return api("/api/submit", {"token": token, "flag": flag, "challenge": slug})


def select(token: str, slug: str) -> dict:
    return api("/api/challenge", {"token": token, "slug": slug})


def wait_target(token: str, slug: str, orbit: str, timeout: int = 12) -> dict:
    deadline = time.time() + timeout
    latest = {}
    while time.time() < deadline:
        latest = api(f"/api/link?token={urllib.parse.quote(token)}")
        if latest.get("orbit") == orbit and latest.get("target_satellite_id") == slug:
            return latest
        time.sleep(0.4)
    raise AssertionError(f"target {slug}@{orbit} not reflected in link: {latest}")


def flag_from_text(text: str) -> str | None:
    m = re.search(r"SATCTF\{[0-9A-F]+\}", text)
    return m.group(0) if m else None


def solve_ground(port: int) -> str | None:
    for _ in range(5):
        out = run(port, ["TELEMETRY", "SCAN", "EXEC cat /tmp/satellite_flag.txt"])
        flag = flag_from_text(out)
        if flag:
            return flag
    return None


def solve_ccsds(port: int) -> str | None:
    for _ in range(5):
        out = run(port, ["VER", "TM", "TC 08 23 C1 00 FF FF"])
        m = re.search(r"adjacent buffer: ([0-9a-f ]+)", out)
        if m:
            raw = bytes.fromhex(m.group(1).replace(" ", ""))
            return raw.split(b"\x00")[0].decode().split(":", 1)[1]
    return None


def solve_weak_prng(port: int) -> str | None:
    modulus, multiplier, increment = 1 << 32, 1103515245, 12345
    for _ in range(5):
        sock, out = connect(port)
        sock.sendall(b"TOKEN\n")
        time.sleep(0.4)
        out += drain(sock, 2.0)
        m = re.search(r"TOKEN (\d+) (\d+)", out)
        if not m:
            sock.close()
            continue
        t1, t2 = map(int, m.groups())
        x1 = None
        for low in range(1 << 16):
            cand = (t1 << 16) | low
            if ((multiplier * cand + increment) % modulus) >> 16 == t2:
                x1 = cand
                break
        if x1 is None:
            sock.close()
            continue
        x2 = (multiplier * x1 + increment) % modulus
        prediction = ((multiplier * x2 + increment) % modulus) >> 16
        sock.sendall(f"AUTH {prediction}\n".encode())
        time.sleep(0.4)
        out += drain(sock, 2.0)
        sock.close()
        flag = flag_from_text(out)
        if flag:
            return flag
    return None


def solve_nav(port: int) -> str | None:
    for _ in range(5):
        sock, out = connect(port)
        sock.sendall(b"EPH\n")
        time.sleep(0.4)
        out += drain(sock, 2.0)
        m = re.search(r"EPH 2 seq=(\d+) crc=(\d+)", out)
        if m:
            seq, crc = m.groups()
            sock.sendall(f"SPOOF {seq} {crc}\n".encode())
            time.sleep(0.4)
            out += drain(sock, 2.0)
        sock.close()
        flag = flag_from_text(out)
        if flag:
            return flag
    return None


def solve_isl(port: int) -> str | None:
    for _ in range(5):
        out = run(port, ["TOPO", "ROUTE GW TGT", "LINK R2 TGT FF", "DUMP"])
        flag = flag_from_text(out)
        if flag:
            return flag
    return None


def main() -> None:
    health = api("/api/health")
    assert health["ok"], health
    assert set(health["orbits"]) == {"leo", "meo", "geo"}, health
    assert health["satellites"] == {"leo": 10, "meo": 5, "geo": 5}, health
    assert health["challenges"] == 8, health
    assert health["ground_stations"] == 6, health
    print("[PASS] health: 3 orbits / 20 satellites / 8 challenges + 6 ground stations")

    all_challenges = api("/api/challenges")
    assert len(all_challenges) == 8, len(all_challenges)
    assert len({c["slug"] for c in all_challenges}) == 8
    # 选手接口只给编号与轨道位置：载荷类型是情报，不是目录。
    assert set(all_challenges[0]) == {
        "slug", "id", "seq", "orbit", "satellite_id", "satellite_label", "color",
    }, all_challenges[0]
    print("[PASS] catalog: 8 challenge satellites, no payload metadata exposed")

    team = api("/api/team", {"name": "regression"})
    token, port = team["token"], team["proxy_port"]
    quote = urllib.parse.quote
    gated = bool(health.get("access_gate"))
    if gated:
        # 门控开启：先打下西安主攻站，拿到它视野内的可访问题星，后续才能做锁定/探针/解题回归。
        gf = pathlib.Path(layout.__file__).resolve().parents[1] / "flags" / f"{team['id']}_GS-01.txt"
        if gf.exists():
            api("/api/submit", {"token": token, "challenge": "GS-01",
                                "flag": gf.read_text(encoding="utf-8").strip()})

    def accessible_sats() -> set[str]:
        if not gated:
            return set(c["slug"] for c in all_challenges)
        acc = api("/api/access?token=" + quote(token))
        return {t["slug"] for t in acc.get("targets", []) if t.get("kind") == "satellite"}

    # 账号体系：建立身份 / 重复代号 / 错误口令 / 正确登录
    callsign = f"auth-{int(time.time())}"
    fresh = api("/api/register", {"name": callsign, "password": "orbit123"})
    assert fresh["token"] and fresh["proxy_port"], fresh
    # 门控开启时开局只能打西安主攻站，还没有任何已识别的题星
    if not health.get("access_gate"):
        assert fresh["discovered_ids"], fresh
    for path, payload, want in (
        ("/api/register", {"name": callsign, "password": "another"}, 409),
        ("/api/login", {"name": callsign, "password": "wrong-pass"}, 401),
        ("/api/register", {"name": "x", "password": "orbit123"}, 400),
    ):
        try:
            api(path, payload)
            raise AssertionError(f"expected {want} for {path} {payload}")
        except urllib.error.HTTPError as exc:
            assert exc.code == want, (exc.code, want)
    again = api("/api/login", {"name": callsign, "password": "orbit123"})
    assert again["token"] == fresh["token"], (again["token"], fresh["token"])
    assert again["proxy_port"] == fresh["proxy_port"]
    assert again["discovered_ids"] == fresh["discovered_ids"]
    print("[PASS] accounts: register / duplicate callsign / bad password / login round-trip")

    # 未识别的星不能当靶子：服务端必须挡住"直接调接口"这条绕过路径。
    known = set(api("/api/state?token=" + quote(token))["discovered_ids"])
    reachable = accessible_sats()
    unknown = [c["slug"] for c in all_challenges if c["slug"] not in known and c["slug"] not in reachable]
    if unknown:
        try:
            select(token, unknown[0])
            raise AssertionError(f"unidentified satellite {unknown[0]} must be rejected")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403, exc.code
        print(f"[PASS] target gating: {unknown[0]} rejected before identification")

    # 老师要求零提示：提示接口必须彻底不存在。
    try:
        api("/api/hint", {"token": token, "challenge": team["active_challenge"]})
        raise AssertionError("hint endpoint must be gone")
    except urllib.error.HTTPError as exc:
        assert exc.code in (404, 405), exc.code
    print("[PASS] no hint endpoint (zero-hint requirement)")

    # 只有 8 颗题星可锁；其余是只参与轨道/ISL/探测的中继星，不能当靶子。
    challenge_slugs = {c["slug"] for c in all_challenges}

    def direct_ids() -> list[str]:
        uni = api("/api/universe?token=" + quote(token))
        acc = accessible_sats()
        return [n["id"] for n in uni["nodes"]
                if n.get("direct") and n["id"] in challenge_slugs and n["id"] in acc]

    def direct_by_orbit() -> dict[str, list[str]]:
        uni = api("/api/universe?token=" + quote(token))
        acc = accessible_sats()
        out: dict[str, list[str]] = {}
        for node in uni["nodes"]:
            if node.get("direct") and node["id"] in challenge_slugs and node["id"] in acc:
                out.setdefault(node["orbit"], []).append(node["id"])
        return out

    # 星-题映射：只有"此刻真在视野里"的星才能锁定，切题即切目标星、轨道与 ISL 路径。
    targets = {}
    for orbit, picks in direct_by_orbit().items():
        slug = picks[0]
        select(token, slug)
        link = wait_target(token, slug, orbit)
        targets[slug] = link["target_satellite_id"]
    # 映射一致性是硬条件：选谁就打谁。多星切换要求此刻至少两个不同轨道有直连星，
    # 这是过顶窗口的时序条件（SIM_SPEED 下窗口此起彼伏），不足时跳过该项而非判失败。
    assert targets and all(slug == tid for slug, tid in targets.items()), targets
    if len(set(targets.values())) >= 2:
        print(f"[PASS] per-satellite target mapping + switching: {targets}")
    else:
        print(f"[SKIP] 此刻只有 {len(targets)} 个直连目标，跳过多星切换校验: {targets}")

    # 五类载荷都能通过真实链路代理取回本星独立 flag 并判分。
    # 只在"此刻真能连上"的星上跑：几何不成立时跳过，而不是让测试去要求
    # 一颗已经落地平线以下的星。
    satos = (api("/api/health") or {}).get("satos") or {}
    solvers = {
        "ground-station": solve_ground,
        "ccsds-overflow": solve_ccsds,
        "weak-prng": solve_weak_prng,
        "nav-spoof": solve_nav,
        "isl-route": solve_isl,
    }
    # 已经迁到真容器的载荷族由 tests/satos_test.py 覆盖：它们的入口是 TT&C，
    # 不是协议引擎的 nc 会话。
    migrated = set((satos or {}).get("families") or []) if satos.get("enabled") else set()
    if migrated:
        print(f"[SKIP] 容器承载的载荷族改由 satos_test 覆盖: {sorted(migrated)}")
    # GEO 永远在视野里，优先在它上面跑四类协议引擎题。
    order = sorted(direct_ids(), key=lambda sid: 0 if sid.startswith("G") else 1)
    picked: dict[str, str] = {}
    for slug in order:
        fam = FAMILY_OF.get(slug)
        if fam in solvers and fam not in migrated and fam not in picked:
            picked[fam] = slug
    if picked:
        flags = {}
        skipped: list[str] = []
        for family, slug in picked.items():
            orbit = "geo" if slug.startswith("G") else ("meo" if slug.startswith("M") else "leo")
            select(token, slug)
            link_after = wait_target(token, slug, orbit)
            route = (link_after.get("challenge_routes") or {}).get(slug) or {}
            if route.get("status") not in (None, "ok"):
                skipped.append(slug)
                print(f"[SKIP] {slug} ({family}) 当前无星间路由: {route.get('status')}")
                continue
            flag = solvers[family](port)
            assert flag, f"challenge {slug} ({family}) flag not received through link proxy"
            result = submit(token, flag, slug)
            assert result["correct"], (slug, result)
            flags[slug] = flag
            print(f"[PASS] {slug} {family}: flag through proxy + judging")
        # 剩下的引擎族随迁移进度减少；只要"实际打通的目标都过了"即可，不能写死数量。
        assert flags, f"no engine-family target exploitable right now (skipped={skipped})"

        cross_slug, cross_flag = next(iter(flags.items()))
        other = next((c["slug"] for c in all_challenges if c["slug"] != cross_slug), None)
        if other:
            assert submit(token, cross_flag, other)["correct"] is False, "flag must be bound to one satellite"
            print("[PASS] flags are isolated per satellite")

        st = api("/api/state?token=" + quote(token))
        expect = (100 if gated else 0) + 100 * len(flags)
        assert st["team"]["score"] == expect, (st["team"], expect)
        assert all(c["solved"] for c in st["challenges"] if c["slug"] in flags), st["challenges"]
        # 进度表只包含已识别卫星，不能把整张题库发给选手。
        assert set(c["slug"] for c in st["challenges"]) <= set(st["discovered_ids"]), st["challenges"]
        print("[PASS] per-satellite progress, known-only list and total score")

        reset_slug = cross_slug
        reset = api("/api/reset", {"token": token, "challenge": reset_slug})
        assert reset["ok"], reset
        assert submit(token, flags[reset_slug], reset_slug)["correct"] is False
        print("[PASS] old flag invalidation after reset")
    else:
        # 所有载荷族都已迁到容器：引擎路径由本地（无 docker）与 satos_test 覆盖。
        print("[SKIP] 没有仍在协议引擎上的载荷族，容器链路见 satos_test")

    # LEO 星座与 ISL 网格。
    api("/api/orbit", {"orbit": "leo"})
    link = api("/api/link")
    assert link["orbit"] == "leo" and link["satellite_id"], link
    assert len(link["satellites"]) == 10, len(link["satellites"])
    assert link["handover_seq"] >= 1, link
    topo = api("/api/topology?orbit=leo")
    assert len(topo["nodes"]) == 10 and len(topo["edges"]) == 15, topo
    meo_topo = api("/api/topology?orbit=meo")
    geo_topo = api("/api/topology?orbit=geo")
    assert len(meo_topo["nodes"]) == 5 and len(geo_topo["nodes"]) == 5
    print(f"[PASS] multi-orbit mesh: LEO 10/15, MEO {len(meo_topo['nodes'])}, GEO {len(geo_topo['nodes'])}")

    # 三轨道混合星座：一次给出 20 星与跨轨道激光中继，直连数由仰角门限算出。
    uni = api("/api/universe")
    assert len(uni["nodes"]) == 20, len(uni["nodes"])
    assert any(e["kind"] == "cross" for e in uni["edges"]), "no cross-orbit ISL"
    assert set(uni["coverages"]) == {"leo", "meo", "geo"}
    assert isinstance(uni["direct_count"], int) and 0 <= uni["direct_count"] <= 20
    print(f"[PASS] hybrid universe: 20 nodes / {len(uni['edges'])} links / {uni['direct_count']} direct")

    summary = api("/api/teacher/summary")
    assert summary["teams"] >= 1 and summary["challenges"] == 8, summary
    assert len(summary.get("ground", {}).get("stations", [])) == 6, summary.get("ground")
    csv_text = urllib.request.urlopen(BASE + "/api/teacher/export.csv", timeout=15).read().decode("utf-8-sig")
    assert csv_text.splitlines()[0].startswith("team_id,team_name,challenge"), csv_text[:200]
    print("[PASS] teacher summary and CSV export")

    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
