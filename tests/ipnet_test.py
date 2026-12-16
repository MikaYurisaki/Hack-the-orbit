"""逻辑 IP 网络层离线测试：编址、路由、硬边界、姿态注入、shell。

用法：.venv/Scripts/python.exe tests/ipnet_test.py
不依赖服务，纯函数验证；卫星快照用最小构造。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import ipnet

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}")
    else:
        FAIL += 1
        print(f"[FAIL] {name} {detail}")


def make_snapshot(direct=("L01-01",), edges=None):
    nodes = []
    for orbit, sid, elev in (("leo", "L01-01", 42.0), ("leo", "L01-02", -5.0),
                             ("geo", "G01", 30.0)):
        nodes.append({
            "id": sid, "orbit": orbit, "label": sid,
            "visible": sid in direct, "direct": sid in direct,
            "elevation_deg": elev,
            "range_km": 1200 if sid in direct else 9000,
            "delay_one_way_ms": 5.0 if orbit == "leo" else 140.0,
        })
    edges = edges if edges is not None else [
        {"a": "L01-01", "b": "L01-02", "available": True, "isl_processing_ms": 0.6},
        {"a": "L01-01", "b": "G01", "available": True, "isl_processing_ms": 0.6},
    ]
    return {"ts": "2026-12-16T00:00:00Z", "nodes": nodes, "edges": edges,
            "direct_ids": list(direct)}


SNAP = make_snapshot()
NODES = ipnet.build_nodes(SNAP)
BY = ipnet.node_index(NODES)
SRC = ipnet.DEFAULT_SRC_IP


def main():
    # --- 编址 ---
    check("地面节点 4 个（含 1 隔离网段）",
          len([n for n in NODES if n["segment"] in ("ground", "ttc")]) == 4)
    check("每颗星 3 节点", len([n for n in NODES if n["segment"] == "space"]) == 9)
    ips = [n["ip"] for n in NODES]
    check("IP 唯一", len(ips) == len(set(ips)))
    check("IP 合法", all(0 < int(ip.rsplit(".", 1)[-1]) < 255 for ip in ips),
          str([ip for ip in ips if int(ip.rsplit(".", 1)[-1]) >= 255]))
    check("测控站存在", "10.32.1.53" in BY and BY["10.32.1.53"].get("hardened"))

    # --- 地面段 ---
    r = ipnet.route(SRC, "10.32.1.20", SNAP, NODES)
    check("地面段直连", r["status"] == "DIRECT", str(r))
    check("地面段 2ms", r["rtt_ms"] == 2.0, str(r))

    # --- 测控站硬边界 ---
    r = ipnet.route(SRC, "10.32.1.53", SNAP, NODES)
    check("测控站硬边界", r["status"] == "HARDENED", str(r))
    check("硬边界错误码", r["reason"] == ipnet.TTC_HARDENED, str(r))
    out = ipnet.shell("ping 10.32.1.53", SNAP, NODES)
    check("ping 测控站被拒", any("拒绝" in x for x in out["lines"]), str(out["lines"]))
    out = ipnet.shell("nc 10.32.1.53 23", SNAP, NODES)
    check("nc 测控站被拒", any("拒绝" in x for x in out["lines"]), str(out["lines"]))

    # --- 直连星 ---
    obc = BY["10.32.10.1"]
    r = ipnet.route(SRC, obc["ip"], SNAP, NODES)
    check("可见星 OBC 直连", r["status"] == "DIRECT", str(r))
    check("直连 RTT=2×OWLT", abs(r["rtt_ms"] - 10.0) < 0.01, str(r))

    # --- 中继星 ---
    payload = BY["10.32.10.42"]  # L01-02 载荷（不可见但有 ISL）
    r = ipnet.route(SRC, payload["ip"], SNAP, NODES)
    check("不可见星经 ISL 中继", r["status"] == "RELAY", str(r))
    check("中继有路径", len(r["path"]) >= 3 and r["hops"] > 1, str(r))

    # --- 星内本地总线 ---
    r = ipnet.route(BY["10.32.10.1"]["ip"], BY["10.32.10.41"]["ip"], SNAP, NODES)
    check("同星本地总线", r["status"] == "LOCAL", str(r))

    # --- 姿态注入 ---
    att = {"extra_loss": 0.5, "bandwidth_scale": 0.25, "state": "TUMBLE"}
    r = ipnet.route(SRC, obc["ip"], SNAP, NODES, att)
    check("姿态丢包注入", r["loss"] == 0.5, str(r))
    check("姿态时延放大", r["rtt_ms"] > 10.0, str(r))
    check("姿态退化标记", r.get("degraded") is True, str(r))
    r_local = ipnet.route(BY["10.32.10.1"]["ip"], BY["10.32.10.41"]["ip"], SNAP, NODES, att)
    check("本地总线不受姿态影响", r_local["loss"] == 0.0, str(r_local))

    # --- shell ---
    out = ipnet.shell("help", SNAP, NODES)
    check("help 有命令表", any("ip route" in x for x in out["lines"]))
    out = ipnet.shell("ip route", SNAP, NODES)
    check("ip route 有表头", any("目标" in x for x in out["lines"]))
    out = ipnet.shell("ping 10.32.10.1", SNAP, NODES)
    check("ping 直连星 4 包", sum("bytes from" in x for x in out["lines"]) == 4,
          str(out["lines"]))
    out = ipnet.shell("ping 10.32.10.1", SNAP, NODES, attitudes={"L01-01": att})
    check("ping 姿态丢包", any("丢失" in x for x in out["lines"]), str(out["lines"]))
    out = ipnet.shell("bogus", SNAP, NODES)
    check("未知命令有回执", any("未知命令" in x for x in out["lines"]))

    # --- 无路由 ---
    snap2 = make_snapshot(direct=("L01-01",), edges=[])
    nodes2 = ipnet.build_nodes(snap2)
    r = ipnet.route(SRC, "10.32.10.42", snap2, nodes2)
    check("无 ISL 且不可见 → 不可达", r["status"] == "UNREACHABLE", str(r))

    print(f"\n{PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
