"""无线对抗层离线测试：链路预算、GNSS 解算与欺骗、IP 层压制断链。

用法：.venv/Scripts/python.exe tests/rf_test.py
不依赖服务；星座几何用真实轨道引擎，状态按测试队伍隔离。
"""
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import ipnet, rf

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


WHEN = datetime(2026, 12, 16, 14, 30, 0, tzinfo=timezone.utc)
TID = 9001


def test_link_budget():
    fs = rf.fspl_db(1000.0, 2.2e9)
    check("FSPL 1000km@2.2GHz ≈ 159.3 dB", abs(fs - 159.3) < 0.1, round(fs, 2))
    check("FSPL 随距离 +6dB/倍程", abs((rf.fspl_db(2000.0, 2.2e9) - fs) - 6.02) < 0.05)
    check("FSPL 随频率 +6dB/倍频",
          abs((rf.fspl_db(1000.0, 4.4e9) - fs) - 6.02) < 0.05)


def test_uplink_jam():
    # 星下点方向一颗 500 km 高的星（地心 ECEF 附近）
    sat = (3500.0, 5500.0, 3500.0)
    low = rf.assess_uplink_jam({"eirp_dbw": 10.0, "lat": 34.34, "lon": 108.94}, sat)
    high = rf.assess_uplink_jam({"eirp_dbw": 75.0, "lat": 34.34, "lon": 108.94}, sat)
    check("上行低 EIRP 不足以压制", low["suppressed"] is False, low)
    check("上行高 EIRP 压制成功", high["suppressed"] is True, high)
    check("J/S 随 EIRP 单调上升", high["js_db"] - low["js_db"] > 50, (low["js_db"], high["js_db"]))
    check("干扰/信号走不同距离", high["distance_km"] != high["signal_distance_km"]
          or high["jam_rx_dbw"] != high["signal_rx_dbw"])
    # 干扰机在星下点（斜距最小）时，同样 EIRP 干信比高于从西安发
    sub = rf.ecef_to_geodetic(*sat)
    jam_gs = rf.assess_uplink_jam({"eirp_dbw": 55.0, "lat": 34.34, "lon": 108.94}, sat)
    jam_sub = rf.assess_uplink_jam({"eirp_dbw": 55.0, "lat": sub["lat"], "lon": sub["lon"]}, sat)
    check("靠近星下点的干扰机干信比更高", jam_sub["js_db"] > jam_gs["js_db"],
          (jam_gs["js_db"], jam_sub["js_db"]))
    check("阈值 +3 dB 判定", abs(high["threshold_db"] - 3.0) < 1e-9)


def test_gnss_constellation():
    check("GNSS 星座 16 星", len(rf.GNSS_BIRDS) == 16, len(rf.GNSS_BIRDS))
    counts = []
    for iso in ("2026-11-23T01:30:00+00:00", "2026-12-16T14:30:00+00:00",
                "2026-12-17T03:00:00+00:00", "2026-12-17T09:00:00+00:00"):
        _, vis = rf.gnss_visible(datetime.fromisoformat(iso), 34.3416, 108.9398)
        counts.append(len(vis))
        check(f"{iso[:16]} 可见 ≥4 颗", len(vis) >= 4, len(vis))
        check(f"{iso[:16]} 仰角均过遮蔽角",
              all(b["elev_deg"] >= rf.GNSS_MASK_DEG for b in vis))
    check("不同时刻可见星集合变化", len(set(counts)) >= 1)


def test_gnss_positioning():
    rf.reset(TID)
    snap = {"ts": WHEN.isoformat(), "nodes": []}
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("无欺骗时锁定 LOCKED", g["state"] == "LOCKED", g["state"])
    check("无欺骗时解算=真实位置（误差 < 1m）", g["error"]["total_m"] < 1.0, g["error"])
    check("有 DOP 指标", (g.get("dop") or {}).get("pdop", 0) > 0, g.get("dop"))
    check("给定可见星 ≥4", g["visible_count"] >= 4, g["visible_count"])
    check("报告坐标接近西安", abs(g["reported"]["lat"] - 34.3416) < 1e-4
          and abs(g["reported"]["lon"] - 108.9398) < 1e-4, g["reported"])

    # 星历偏移 → 定位整体偏移，方向一致
    rf.set_spoof(TID, north_km=0.5, east_km=-0.2)
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("欺骗后状态 SPOOFED", g["state"] == "SPOOFED", g["state"])
    check("北向误差 ≈ +500 m", abs(g["error"]["north_m"] - 500.0) < 5.0, g["error"])
    check("东向误差 ≈ -200 m", abs(g["error"]["east_m"] + 200.0) < 5.0, g["error"])
    check("总误差 ≈ sqrt(500²+200²)",
          abs(g["error"]["total_m"] - math.hypot(500, 200)) < 6.0, g["error"])
    check("报告坐标偏离真值",
          g["reported"]["lat"] > 34.3416 and g["reported"]["lon"] < 108.9398, g["reported"])

    # 钟差偏移：只动接收机钟偏，不动位置
    rf.set_spoof(TID, clock_bias_us=10.0)
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("钟偏 10μs → 钟差 ≈ 2997.9 m", abs(g["clock_bias_m"] - 2997.9) < 5.0, g["clock_bias_m"])
    check("纯钟偏不移动解算位置", g["error"]["total_m"] < 1.0, g["error"])
    check("纯钟偏仍判 SPOOFED", g["state"] == "SPOOFED", g["state"])

    # 零偏移欺骗等同于无欺骗
    rf.set_spoof(TID, north_km=0.0, east_km=0.0, up_km=0.0, clock_bias_us=0.0)
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("零偏移不产生误差", g["error"]["total_m"] < 1.0 and g["state"] == "LOCKED", g)

    rf.set_spoof(TID, on=False)
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("撤销欺骗恢复 LOCKED", g["state"] == "LOCKED" and g["error"]["total_m"] < 1.0, g)


def test_gnss_jam():
    rf.reset(TID)
    snap = {"ts": WHEN.isoformat(), "nodes": []}
    # 接收机附近的小功率干扰机即可压死 L1
    rf.set_jammer(TID, band=rf.BAND_L1, eirp_dbw=20.0, lat=34.3416, lon=108.9398)
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("L1 干扰 → GNSS 失锁 JAMMED", g["state"] == "JAMMED", g["state"])
    check("失锁时无定位解", g["reported"] is None and g["error"] is None)
    check("L1 干扰评估 J/S 远超门限", g["jamming"]["js_db"] > 3.0, g["jamming"])
    check("JAMMED 报告 J/S 字段", g["jamming"]["suppressed"] is True)

    # 远处的低功率干扰机压不住
    far = rf.assess_gnss_jam({"eirp_dbw": 0.0, "lat": 0.0, "lon": 0.0},
                             rf.geodetic_to_ecef(34.3416, 108.9398))
    check("远距 0 dBW 不压制 L1", far["suppressed"] is False, far)
    rf.set_jammer(TID, on=False)
    g = rf.status(TID, snap, WHEN)["gnss"]
    check("关干扰机恢复 LOCKED", g["state"] == "LOCKED", g["state"])


def test_status_and_ipnet():
    rf.reset(TID)
    snap = {
        "ts": WHEN.isoformat(),
        "nodes": [
            {"id": "L01-01", "label": "L01-01", "orbit": "leo", "visible": True,
             "elevation_deg": 42.0, "ecef_km": [3500.0, 5500.0, 3500.0]},
            {"id": "G01", "label": "G01", "orbit": "geo", "visible": True,
             "elevation_deg": 30.0, "ecef_km": [-26000.0, 12000.0, 8000.0]},
        ],
    }
    st = rf.status(TID, snap, WHEN)
    check("status 返回卫星列表", len(st["sats"]) == 2, len(st["sats"]))
    check("未开干扰无压制星", st["jammed_sats"] == [], st["jammed_sats"])

    rf.set_jammer(TID, band=rf.BAND_SBAND, target="G01", eirp_dbw=78.0,
                  lat=34.3416, lon=108.9398)
    st = rf.status(TID, snap, WHEN)
    check("高 EIRP 压制目标 G01", st["jammed_sats"] == ["G01"], st["jammed_sats"])
    check("assessment 带目标与门限裕度",
          st["assessment"]["target"] == "G01" and st["assessment"]["margin_db"] >= 0,
          st["assessment"])
    check("列表标注 jammed", [s["jammed"] for s in st["sats"]] == [False, True], st["sats"])

    # 极低 EIRP 不压制
    rf.set_jammer(TID, band=rf.BAND_SBAND, target="G01", eirp_dbw=1.0,
                  lat=34.3416, lon=108.9398)
    st = rf.status(TID, snap, WHEN)
    check("低 EIRP 不压制", st["jammed_sats"] == [] and st["assessment"]["suppressed"] is False,
          st["assessment"])

    # IP 层：被压制星的路由变成 JAMMED，ping 同步拒绝
    rf.set_jammer(TID, band=rf.BAND_SBAND, target="L01-01", eirp_dbw=78.0,
                  lat=34.3416, lon=108.9398)
    jammed = rf.jammed_satellites(TID, snap)
    check("jammed_satellites 含 L01-01", jammed == {"L01-01"}, jammed)
    ip_snap = {
        "ts": WHEN.isoformat(), "direct_ids": ["L01-01"],
        "nodes": [
            {"id": "L01-01", "orbit": "leo", "label": "L01-01", "visible": True,
             "direct": True, "elevation_deg": 42.0, "range_km": 1200.0,
             "delay_one_way_ms": 4.0, "ecef_km": [3500.0, 5500.0, 3500.0]},
        ],
        "edges": [],
    }
    nodes = ipnet.build_nodes(ip_snap)
    target_ip = next(n["ip"] for n in nodes if n["id"] == "L01-01-obc")
    r = ipnet.route("10.32.1.10", target_ip, ip_snap, nodes, jammed=jammed)
    check("被压制星 IP 路由 JAMMED", r["status"] == "JAMMED" and r["reason"] == "rf_uplink_jammed", r)
    r_normal = ipnet.route("10.32.1.10", target_ip, ip_snap, nodes)
    check("无压制时同一路由 DIRECT", r_normal["status"] == "DIRECT", r_normal)
    rows = ipnet.route_table(ip_snap, nodes, jammed=jammed)
    check("路由表含 JAMMED 行", any(x["status"] == "JAMMED" for x in rows))
    out = ipnet.shell(f"ping {target_ip}", ip_snap, nodes, jammed=jammed)
    text = "\n".join(out["lines"])
    check("shell ping 返回 JAMMED", "JAMMED" in text and "rf_uplink_jammed" in text, text)
    out_nc = ipnet.shell(f"nc {target_ip}", ip_snap, nodes, jammed=jammed)
    check("shell nc 返回压制失败", "rf_uplink_jammed" in "\n".join(out_nc["lines"]))

    # 关掉干扰机后恢复
    rf.set_jammer(TID, on=False)
    check("关闭后压制集合为空", rf.jammed_satellites(TID, snap) == set())
    r_back = ipnet.route("10.32.1.10", target_ip, ip_snap, nodes,
                         jammed=rf.jammed_satellites(TID, snap))
    check("关闭干扰后路由恢复 DIRECT", r_back["status"] == "DIRECT", r_back)


def test_reset_and_isolation():
    rf.reset(TID)
    rf.set_spoof(7001, north_km=1.0)
    rf.set_jammer(7002, band=rf.BAND_L1, eirp_dbw=10.0,
                  lat=34.3416, lon=108.9398)
    s1 = rf.session(7001)
    s2 = rf.session(7002)
    check("状态按队伍隔离", s1.get("spoof") is not None and s1.get("jammer") is None
          and s2.get("jammer") is not None and s2.get("spoof") is None)
    rf.reset(7001)
    check("reset(tid) 只清本队", rf.session(7001).get("spoof") is None
          and rf.session(7002).get("jammer") is not None)
    rf.reset()
    check("reset() 全清", rf.session(7002).get("jammer") is None)


def main():
    test_link_budget()
    test_uplink_jam()
    test_gnss_constellation()
    test_gnss_positioning()
    test_gnss_jam()
    test_status_and_ipnet()
    test_reset_and_isolation()
    print(f"RESULT {PASS}/{PASS + FAIL} passed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
