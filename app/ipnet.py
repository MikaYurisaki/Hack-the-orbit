"""逻辑 IP 网络仿真层。

纪要先定的架构：链路段用 IP 实现星地/星间/地面服务器互联，物理引擎
（轨道/姿态/过境窗口）当底座。本模块把每个网络节点编成 10.32.x.x 的
虚拟 IP，路由表的通断/时延/丢包全部从轨道快照投影 —— 也就是说选手
`ping`/`nc` 看到的连通性就是真实轨道在算，不是前端动画。

分三段：
  地面段  10.32.1.0/24   用户终端、业务服务器、测控站（硬边界）
  空间段  10.32.10.0/24  每颗卫星的 OBC / 载荷计算机 / TT&C 应答机
  路由    由 ConstellationEngine 的 direct_ids / edges / 姿态注入生成

测控站永远不可攻：来自任何地址的探测都回 ttc_hardened，只有遥测只读
视图（由 main 的公开协议接口提供）。这是纪要把"测控站隔离网"落地的点。
"""

from __future__ import annotations

from collections import deque
from typing import Any

from . import config

GROUND_NET = "10.32.1.0/24"
SPACE_NET = "10.32.10.0/24"
TTC_HARDENED = "ttc_hardened"

# 地面段固定节点。测控站是硬边界，不与选手侧同段可 routed。
GROUND_NODES: list[dict[str, Any]] = [
    {"id": "gateway", "ip": "10.32.1.1", "name": "地面网关", "kind": "gateway",
     "segment": "ground", "services": ["telnet", "ssh"]},
    {"id": "user-term", "ip": "10.32.1.10", "name": "用户终端", "kind": "user",
     "segment": "ground", "services": ["http", "ftp"]},
    {"id": "biz-server", "ip": "10.32.1.20", "name": "业务服务器", "kind": "business",
     "segment": "ground", "services": ["http", "mysql", "ssh"]},
    {"id": "ttc-station", "ip": "10.32.1.53", "name": "测控站", "kind": "ttc",
     "segment": "ttc", "services": ["telemetry-ro"], "hardened": True},
]

ORBIT_SUBNET = {"leo": 10, "meo": 11, "geo": 12}


def _host(ip: str) -> int:
    try:
        return int(ip.rsplit(".", 1)[-1])
    except (ValueError, AttributeError):
        return 0


def build_nodes(snapshot: dict) -> list[dict[str, Any]]:
    """把星座快照里的卫星展成三段网络节点。

    每颗星三个节点：OBC（星载计算机）、PAYLOAD（载荷任务计算机）、
    TT&C（应答机）。同一颗星的三个节点共享星的轨道物理状态。
    """
    nodes: list[dict[str, Any]] = [dict(n) for n in GROUND_NODES]
    sat_index: dict[str, int] = {}
    for spec_or_node in snapshot.get("nodes", []):
        sid = spec_or_node.get("id") or spec_or_node.get("satellite_id")
        if not sid:
            continue
        orbit = (spec_or_node.get("orbit") or "leo").lower()
        subnet = ORBIT_SUBNET.get(orbit, 10)
        # 稳定编号：同轨道内用 slug 排序，避免每次快照顺序漂移导致 IP 变。
        key = f"{orbit}:{sid}"
        if key not in sat_index:
            sat_index[key] = len([k for k in sat_index if k.startswith(orbit + ":")]) + 1
        host = sat_index[key]
        # 同一子网内按角色分段：OBC 1-20 / 载荷 +40 / 应答机 +80，均 <255。
        roles = (
            ("obc", 0, "星载计算机 OBC", ["ssh", "telnet", "bus"]),
            ("payload", 40, "载荷任务计算机", ["telnet", "ftp", "http"]),
            ("radio", 80, "TT&C 应答机", ["telemetry-ro", "tc-uplink"]),
        )
        for role, offset, label, services in roles:
            nodes.append({
                "id": f"{sid}-{role}",
                "sat": sid,
                "role": role,
                "ip": f"10.32.{subnet}.{host + offset}",
                "name": f"{spec_or_node.get('label', sid)} · {label}",
                "kind": "space",
                "orbit": orbit,
                "segment": "space",
                "services": list(services),
                "visible": bool(spec_or_node.get("visible")),
                "elevation_deg": float(spec_or_node.get("elevation_deg") or 0),
                "range_km": float(spec_or_node.get("range_km") or 0),
                "delay_ms": float(spec_or_node.get("delay_one_way_ms") or 0),
                "doppler_hz": float(spec_or_node.get("doppler_hz") or 0),
            })
    return nodes


def node_index(nodes: list[dict]) -> dict[str, dict]:
    return {n["ip"]: n for n in nodes}


def _sat_state(snapshot: dict, sid: str) -> dict | None:
    for n in snapshot.get("nodes", []):
        if (n.get("id") or n.get("satellite_id")) == sid:
            return n
    return None


def _adjacency(snapshot: dict) -> dict[str, set[str]]:
    adj: dict[str, set[str]] = {}
    for e in snapshot.get("edges", []):
        if not e.get("available", True):
            continue
        a, b = e.get("a"), e.get("b")
        if not a or not b:
            continue
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    return adj


def _bfs(adj: dict[str, set[str]], start: str) -> dict[str, int]:
    dist = {start: 0}
    q = deque([start])
    while q:
        cur = q.popleft()
        for nxt in adj.get(cur, ()):
            if nxt in dist:
                continue
            dist[nxt] = dist[cur] + 1
            q.append(nxt)
    return dist


def route(src_ip: str, dst_ip: str, snapshot: dict, nodes: list[dict],
          attitude: dict | None = None,
          jammed: set[str] | None = None) -> dict:
    """解析一条 IP 路径。

    返回 status ∈ DIRECT / RELAY / UNREACHABLE / HARDENED / JAMMED / LOCAL。
    通断来自 direct_ids 与 ISL 邻接；时延来自轨道单程时延 + 每跳处理；
    姿态注入的额外丢包/带宽直接叠进本层回执；目标星被 RF 上行压制时
    整条星地路径判为 JAMMED —— 干扰机功率够大，ping/nc 当场断链。
    """
    by_ip = node_index(nodes)
    src = by_ip.get(src_ip) or {"id": src_ip, "segment": "ground"}
    dst = by_ip.get(dst_ip)
    result: dict[str, Any] = {
        "src": src_ip, "dst": dst_ip,
        "src_name": src.get("name", src_ip),
        "dst_name": (dst or {}).get("name", dst_ip),
        "hops": 0, "rtt_ms": 0.0, "loss": 0.0,
        "path": [], "status": "UNREACHABLE", "reason": "",
    }
    if dst is None:
        result["reason"] = "no_route"
        return result

    # 测控站硬边界：任何外部探测都被拒绝，不进入路由计算。
    if dst.get("hardened"):
        result["status"] = "HARDENED"
        result["reason"] = TTC_HARDENED
        return result

    def finish(r: dict) -> dict:
        """统一收尾：目标星 RF 压制 / 姿态状态叠进已算好的路径回执。"""
        if jammed and dst.get("sat") in jammed and r["status"] in ("DIRECT", "RELAY"):
            r["status"] = "JAMMED"
            r["reason"] = "rf_uplink_jammed"
            r["degraded"] = True
        if attitude and dst.get("sat") and r["status"] in ("DIRECT", "RELAY"):
            extra = float(attitude.get("extra_loss") or 0.0)
            scale = float(attitude.get("bandwidth_scale") or 1.0)
            r["loss"] = round(min(extra, 1.0), 3)
            r["bandwidth_scale"] = round(max(scale, 0.0), 3)
            if scale > 0:
                r["rtt_ms"] = round(r["rtt_ms"] / max(scale, 0.05), 2)
            if attitude.get("state") in ("TUMBLE", "LOST"):
                r["degraded"] = True
        return r

    # 同机不同进程：本地总线，不经过链路。
    if src.get("sat") and src.get("sat") == dst.get("sat"):
        result["status"] = "LOCAL"
        result["hops"] = 0
        result["rtt_ms"] = 1.0
        result["path"] = [src_ip, dst_ip]
        result["reason"] = "onboard_bus"
        return finish(result)

    # 地面段内部：局域网直连。
    if src.get("segment") == "ground" and dst.get("segment") == "ground":
        result["status"] = "DIRECT"
        result["rtt_ms"] = 2.0
        result["path"] = [src_ip, dst_ip]
        result["reason"] = "ground_lan"
        return finish(result)

    sid = dst.get("sat")
    if not sid:
        result["reason"] = "no_route"
        return result

    state = _sat_state(snapshot, sid)
    if state is None:
        result["reason"] = "sat_unknown"
        return result

    direct_ids = set(snapshot.get("direct_ids") or [])
    dist = _bfs(_adjacency(snapshot), sid)
    one_way = float(state.get("delay_one_way_ms") or 0.0)

    if sid in direct_ids or bool(state.get("direct")):
        result["status"] = "DIRECT"
        result["hops"] = 1
        result["rtt_ms"] = round(one_way * 2, 2)
        result["path"] = [src_ip, dst_ip]
        result["reason"] = "direct_visibility"
    else:
        # 找一颗可见的邻星作为中继：邻星到目标星的 ISL 跳数最短。
        relay = None
        best = 99
        for candidate in direct_ids:
            hops = dist.get(candidate)
            if hops is not None and hops < best and candidate != sid:
                relay, best = candidate, hops
        if relay is None:
            result["status"] = "UNREACHABLE"
            result["reason"] = "no_visibility_no_relay"
            return result
        relay_state = _sat_state(snapshot, relay) or {}
        relay_owlt = float(relay_state.get("delay_one_way_ms") or 0.0)
        isl_ms = float(config.ISL_HOP_PROCESSING_MS or 0.6)
        result["status"] = "RELAY"
        result["hops"] = best + 2
        result["rtt_ms"] = round(relay_owlt * 2 + (best + 1) * isl_ms, 2)
        result["path"] = [src_ip, f"via-{relay}", dst_ip]
        result["relay"] = relay
        result["reason"] = "isl_relay"
    return finish(result)


def describe_route(r: dict) -> str:
    verb = {
        "DIRECT": "直连", "RELAY": "中继", "UNREACHABLE": "不可达",
        "HARDENED": "硬边界", "JAMMED": "上行压制", "LOCAL": "本地总线",
    }.get(r["status"], r["status"])
    line = (f"{verb} {r['dst']}  hops={r['hops']}  rtt={r['rtt_ms']:.1f}ms"
            f"  path={'→'.join(str(p) for p in r['path']) or '--'}")
    if r.get("reason") == TTC_HARDENED:
        line += f"\n  拒绝：测控站属隔离网，仅接受星上遥测只读；{TTC_HARDENED}"
    return line


def route_table(snapshot: dict, nodes: list[dict], src_ip: str = "10.32.1.10",
                attitudes: dict[str, dict] | None = None,
                jammed: set[str] | None = None) -> list[dict]:
    rows = []
    for n in nodes:
        if n["ip"] == src_ip:
            continue
        att = (attitudes or {}).get(n.get("sat")) if n.get("sat") else None
        r = route(src_ip, n["ip"], snapshot, nodes, att, jammed=jammed)
        rows.append({
            "ip": n["ip"], "name": n["name"], "kind": n["kind"],
            "segment": n["segment"], "status": r["status"],
            "hops": r["hops"], "rtt_ms": r["rtt_ms"], "reason": r["reason"],
            "loss": r.get("loss", 0.0), "degraded": bool(r.get("degraded")),
        })
    return rows


def reachable_ips(snapshot: dict, nodes: list[dict], src_ip: str) -> list[str]:
    return [r["dst"] for r in route_table(snapshot, nodes, src_ip)
            if r["status"] in ("DIRECT", "RELAY", "LOCAL")]


DEFAULT_SRC_IP = "10.32.1.10"  # 用户终端：选手的 IP 起点


def shell(line: str, snapshot: dict, nodes: list[dict],
          src_ip: str = DEFAULT_SRC_IP,
          attitudes: dict[str, dict] | None = None,
          jammed: set[str] | None = None) -> dict:
    """用户态网络 shell：解析 ping / nc / ip route / help。

    不真的发 ICMP：连通性由 route() 按轨道快照算，回执即结论。
    nc 成功后由 main 决定是否把 TCP 转发到对应星的 sat-os 容器。
    """
    raw = (line or "").strip()
    parts = raw.split()
    if not parts:
        return {"echo": raw, "lines": ["输入 HELP 查看可用命令。"]}
    cmd = parts[0].lower()
    lines: list[str] = []
    r: dict | None = None

    if cmd == "help":
        lines = [
            "IP NET SHELL · 10.32.0.0/16",
            "  ip route           显示路由表（通断由轨道实时决定）",
            "  ping <ip>          探测到节点的连通性与 RTT",
            "  nc <ip> [port]     尝试到节点的服务端口",
            "  addr               显示本机地址与网段",
            "  help               本帮助",
        ]
    elif cmd == "addr":
        lines = [f"inet {src_ip}/24  segment GROUND  gateway 10.32.1.1"]
    elif cmd == "ip" and len(parts) >= 2 and parts[1].lower() == "route":
        rows = route_table(snapshot, nodes, src_ip, attitudes=attitudes, jammed=jammed)
        lines = [f"{'目标':<16}{'类型':<10}{'状态':<12}{'跳':<4}{'RTT'}"]
        for row in rows:
            verb = {"DIRECT": "直连", "RELAY": "中继", "UNREACHABLE": "不可达",
                    "HARDENED": "硬边界", "JAMMED": "压制", "LOCAL": "本地"}.get(row["status"], row["status"])
            lines.append(f"{row['ip']:<16}{row['kind']:<10}{verb:<12}"
                         f"{row['hops']:<4}{row['rtt_ms']:.1f}ms")
    elif cmd in ("ping", "nc"):
        if len(parts) < 2:
            lines = [f"用法：{cmd} <ip>"]
        else:
            dst = parts[1]
            node = node_index(nodes).get(dst)
            att = None
            if node and node.get("sat") and attitudes:
                att = attitudes.get(node["sat"])
            r = route(src_ip, dst, snapshot, nodes, att, jammed=jammed)
            if cmd == "ping":
                if r["status"] in ("DIRECT", "RELAY", "LOCAL"):
                    seq = []
                    for i in range(4):
                        loss = r.get("loss", 0.0)
                        if i < int(round(loss * 4)):
                            seq.append("请求超时")
                        else:
                            seq.append(f"64 bytes from {dst}: seq={i} ttl=64 time={r['rtt_ms']:.1f} ms")
                    lines = seq + [f"--- {dst} ping 统计 ---",
                                   f"4 发送, {int(round(loss * 4))} 丢失, 状态 {r['status']}"]
                    if r.get("degraded"):
                        lines.append("警告：目标星姿态异常，链路质量已退化")
                elif r["status"] == "HARDENED":
                    lines = [f"PING {dst}: 拒绝 · {TTC_HARDENED}",
                             "测控站为物理隔离网，不响应来自用户段的任何探测。"]
                elif r["status"] == "JAMMED":
                    lines = [f"PING {dst}: 100% 丢包 · JAMMED ({r['reason']})",
                             "RF 上行压制中：干扰机干信比超过门限，星地链路已断。"]
                else:
                    lines = [f"PING {dst}: 不可达 · {r['reason']}"]
            else:  # nc
                if r["status"] in ("DIRECT", "RELAY", "LOCAL"):
                    lines = [f"CONNECT {dst} ... 链路 {r['status']} 已建立",
                             f"  hops={r['hops']} rtt={r['rtt_ms']:.1f}ms",
                             "  提示：真实业务连接请使用页面提供的星地终端。"]
                elif r["status"] == "HARDENED":
                    lines = [f"CONNECT {dst} ... 拒绝 · {TTC_HARDENED}"]
                elif r["status"] == "JAMMED":
                    lines = [f"CONNECT {dst} ... 失败 · {r['reason']}（RF 上行压制）"]
                else:
                    lines = [f"CONNECT {dst} ... 失败 · {r['reason']}"]
    else:
        lines = [f"未知命令：{cmd} · 输入 HELP"]

    return {"echo": raw, "lines": lines, "route": r}

