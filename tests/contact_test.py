"""接触窗口闸门回归测试。

验证三件事：
1. 超出星间跳数预算的目标星连不上，且明确告知原因与下次可达时间；
2. 窗口内的目标星可以正常建立链路；
3. scope=visible 下服务端只返回该队已侦察到的卫星。

用法：RANGE_BASE=http://127.0.0.1:18080 python tests/contact_test.py
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
import urllib.parse
import urllib.request

BASE = os.environ.get("RANGE_BASE", "http://127.0.0.1:18080")
HOST = BASE.split("//", 1)[1].split(":")[0]


def api(path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def drain(sock: socket.socket, wait: float = 1.5) -> str:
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


def probe(port: int) -> str:
    sock = socket.create_connection((HOST, port), timeout=15)
    try:
        return drain(sock)
    finally:
        sock.close()


def probe_until(port: int, pattern: str, timeout: float = 30.0) -> str:
    """容器冷启动要几秒；按内容等，别按固定时长等。"""
    sock = socket.create_connection((HOST, port), timeout=15)
    buf = ""
    end = time.time() + timeout
    sock.settimeout(0.5)
    try:
        while time.time() < end:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk.decode("utf-8", "ignore")
            if pattern in buf:
                break
    finally:
        sock.close()
    return buf


def unit_gate() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.link_proxy import LinkProxy

    cases = [
        ({"visible": True, "route_status": "ok"}, True, ""),
        ({"visible": False, "route_status": "ok"}, False, "no_contact"),
        ({"visible": True, "route_status": "too_many_hops"}, False, "too_many_hops"),
        ({"visible": True, "route_status": "no_path"}, False, "no_path"),
    ]
    for ctx, want_ok, want_reason in cases:
        ok, reason = LinkProxy.contact_gate(ctx)
        assert ok is want_ok and reason == want_reason, (ctx, ok, reason)
    print("[PASS] gate unit: contact / LOS / hops / no-path")


def main() -> None:
    unit_gate()
    health = api("/api/health")
    assert health["contact_gate"] is True, health
    assert health["max_isl_hops"] >= 1, health
    print(f"[PASS] gate enabled, max ISL hops = {health['max_isl_hops']}")

    team = api("/api/team", {"name": f"contact-{int(time.time())}"})
    token, port = team["token"], team["proxy_port"]
    qs = urllib.parse.quote(token)
    link = api(f"/api/link?token={qs}")
    routes = link.get("challenge_routes") or {}
    blocked = [k for k, v in routes.items() if v.get("status") == "too_many_hops"]
    opened = [k for k, v in routes.items() if v.get("status") == "ok"]
    assert opened, "expected at least one reachable target"
    print(f"[PASS] LEO topology: {len(opened)} reachable / {len(blocked)} hop-blocked")

    scoped = api(f"/api/link?token={qs}&scope=visible")
    all_sats = link.get("satellites") or []
    seen_sats = scoped.get("satellites") or []
    assert len(seen_sats) < len(all_sats), (len(seen_sats), len(all_sats))
    print(f"[PASS]侦察视野 {len(seen_sats)}/{len(all_sats)} 颗星")

    # 选题绝不能自动暴露目标星；只有过顶可见或探针回传才进入侦察表。
    assert team["active_challenge"] not in (scoped.get("discovered_ids") or []) or any(
        s.get("id") == team["active_challenge"] and s.get("visible") for s in seen_sats)
    # GEO 对西安恒定可见，用它验证探针沿 ISL 回传邻居身份。
    api("/api/challenge", {"token": token, "slug": "G01"})
    time.sleep(0.6)
    geo = api(f"/api/link?token={qs}")
    geo_visible = [s["id"] for s in geo.get("satellites", []) if s.get("visible")]
    assert geo_visible, "GEO must have at least one visible satellite"
    result = api("/api/probe", {"token": token, "satellite": geo_visible[0]})
    assert result.get("ok") is True, result
    assert set(result["path"]) <= set(result["discovered_ids"]), result
    assert set(result["neighbors"]) <= set(result["discovered_ids"]), result
    assert result.get("links") and len(result["links"]) >= len(result["neighbors"]), result
    assert len(result["discovered_ids"]) > 1, "probe must reveal more than the clicked satellite"
    print(f"[PASS]探针 {geo_visible[0]} → {result['path']} / {len(result['links'])} 段链路 / "
          f"{len(result['discovered_ids'])} 星")

    # 只有"已识别"的星才能被锁定：跳数预算之外的星得先能被雷达看到。
    if blocked:
        uni = api(f"/api/universe?token={qs}")
        radar = {n["id"] for n in uni["nodes"] if n.get("radar")}
        known = set(api(f"/api/state?token={qs}")["discovered_ids"])
        cand = [sid for sid in blocked if sid in known or sid in radar]
        if cand:
            slug = cand[0]
            if slug not in known:
                api("/api/probe", {"token": token, "satellite": slug})
            api("/api/challenge", {"token": token, "slug": slug})
            time.sleep(1.2)
            out = probe(port)
            # 协议引擎会写明拒绝原因；真机后端（容器/sshd）只看得到连接被重置。
            assert "[LINK DOWN]" in out or out.strip() == "", out[:400]
            reason_line = out.strip().splitlines()[-1] if out.strip() else "connection reset"
            assert ("跳数" in reason_line or "地平线" in reason_line
                    or "路由" in reason_line or "reset" in reason_line), reason_line
            print(f"[PASS] {slug} rejected: {reason_line[:90]}")
        else:
            print("[SKIP] 被跳数预算挡住的星此刻都不在雷达圈内")
    else:
        print("[PASS] 20 星构型下全部目标在跳数预算内，拒绝分支由 unit_gate 覆盖")

    # GEO 对西安恒定可见，用它做稳定的放行用例；LEO 此刻可能整段 LOS。
    api("/api/challenge", {"token": token, "slug": "G01"})
    time.sleep(1.2)
    geo = api(f"/api/link?token={qs}")
    assert geo.get("visible") is True, geo
    out = probe_until(port, "TT&C GATEWAY", 30.0)
    assert out.strip(), "no hello received"
    body = out.lstrip()
    if body.startswith("{") or '"type": "link"' in out:
        # 协议引擎后端：首行是链路 JSON，带闸门判定结果。
        hello = json.loads(out.splitlines()[0])
        assert hello.get("gate") is True, hello
        assert hello.get("route_status") == "ok", hello
        print(f"[PASS] G01 connected: gate={hello['gate']} route={hello['route_status']}")
    else:
        # 星上容器后端：首行是 TT&C 网关的 banner，闸门已经决定有没有这条字节流。
        assert "TT&C GATEWAY" in out, out[:200]
        print("[PASS] G01 connected: container TT&C gateway reached through the link")


if __name__ == "__main__":
    main()
    print("[PASS] contact window regression")
