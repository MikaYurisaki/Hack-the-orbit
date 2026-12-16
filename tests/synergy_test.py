"""三舱协同回归（A+B 层，离线可跑）。

A：链路余量/带宽/丢包、三舱续活链必须在终端回显与状态里可见。
B：comms/adcs 只给进度分，60 分组合分只在三舱同时在线时结算；
   上游掉线时下游命令当场拒绝；蓝军遏制先摘载荷桥造成级联失效。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import blue as satblue  # noqa: E402
from app import bus as satbus  # noqa: E402
from app import capture as satcapture  # noqa: E402

TEAM = 9901
SAT = "G02"

results: list[tuple[bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((bool(cond), name))
    print(("[PASS] " if cond else "[FAIL] ") + name + (f" :: {detail}" if detail else ""))


def fresh() -> tuple[satbus.SatBus, list]:
    satbus.REGISTRY._buses.pop(f"{TEAM}|{SAT}", None)
    awards: list = []
    satbus.REGISTRY.bind_stage_hook(
        lambda team, sat, stage, points: awards.append((stage, points))
    )
    bus = satbus.REGISTRY.get(TEAM, SAT)
    return bus, awards


def main() -> int:
    bus, awards = fresh()
    check("初始链路回执可见", "UPLINK OK" in bus.quality()["uplink_note"],
          bus.quality()["uplink_note"])
    check("初始三舱未协同", not bus.chain_status()["coordinated"])

    satbus.REGISTRY.mark_payload(TEAM, SAT)
    old_comms = bus.comms_token
    r = satbus.handle_command(TEAM, SAT, f"BUS LOGIN comms {old_comms}")
    check("载荷打通后才能进通信舱", "COMMS MODULE" in (r or ""))
    check("单舱阶段只有进度分 15", ("comms", 15) in awards, str(awards))
    check("三舱未齐不结算组合分", all(s != "sync" for s, _ in awards), str(awards))

    r = satbus.handle_command(TEAM, SAT, "BUS COMMS STATUS")
    check("通信舱回显载荷桥与链路回执",
          "载荷桥" in (r or "") and "UPLINK" in (r or ""), (r or "")[-120:])

    old_adcs = bus.adcs_token
    r = satbus.handle_command(TEAM, SAT, f"BUS LOGIN adcs {old_adcs}")
    check("三舱打通后进入姿控舱", "ADCS MODULE" in (r or ""))
    check("adcs 进度分 25", ("adcs", 25) in awards, str(awards))
    check("协同组合分 60 一次性结算",
          sum(p for s, p in awards if s == "sync") == 60, str(awards))
    check("三舱总额仍是 100", sum(p for _, p in awards) == 100, str(awards))

    r = satbus.handle_command(TEAM, SAT, "BUS ADCS STATUS")
    check("姿控舱回显续活链与链路回执",
          "chain" in (r or "") and "uplink" in (r or ""), (r or "")[-160:])
    check("总线摘要带三舱续活",
          "三舱续活" in bus.overview_text() and "UPLINK" in bus.overview_text())

    # 姿态偏差要同时体现在增益/带宽/丢包与"DEGRADED"文本里。
    bus.bias_deg = 4.0
    satbus.REGISTRY.tick(5.0)
    q = bus.quality()
    check("姿态偏差触发 DEGRADED", q["degraded"] and "DEGRADED" in q["uplink_note"],
          q["uplink_note"])
    check("带宽被压低且余量下降", q["bandwidth_scale"] < 1
          and q["link_margin_db"] < q["nominal_margin_db"],
          f"margin={q['link_margin_db']} bw={q['bandwidth_scale']}")
    bus.bias_deg = 7.0
    satbus.REGISTRY.tick(5.0)
    q2 = bus.quality()
    check("余量吃穿后产生额外丢包", q2["extra_loss"] > 0,
          f"loss={q2['extra_loss']} margin={q2['link_margin_db']}")
    r = satbus.handle_command(TEAM, SAT, "BUS ADCS PARAM bias 4")
    check("写姿控参数当场回执链路退化", "DEGRADED" in (r or ""), (r or "")[-120:])

    # 蓝军遏制：先摘载荷桥，comms/adcs 级联失效，capture 的 sustainable 掉下去。
    bus.isolate_chain("test: contain")
    check("级联隔离后三舱不协同", not bus.chain_status()["coordinated"])
    r = satbus.handle_command(TEAM, SAT, "BUS COMMS STATUS")
    check("上游断开后通信舱拒绝", "级联隔离" in (r or ""), (r or "")[:80])
    r = satbus.handle_command(TEAM, SAT, "BUS ADCS PARAM kp 1000000")
    check("上游断开后姿控指令拒绝", "被拒" in (r or ""), (r or "")[:80])
    cond = satcapture.REGISTRY.conditions(TEAM, SAT)
    check("占领可持续性随级联失效", not cond["sustainable"] and cond["chain"]["isolated"],
          str(cond["chain"]))

    # 看门狗复位：清级联隔离、轮换凭据，旧凭据当场无效。
    bus.blue_recover("test: watchdog")
    check("看门狗清除级联隔离", not bus.chain_isolated)
    check("看门狗轮换通信凭据", bus.comms_token != old_comms)
    r = satbus.handle_command(TEAM, SAT, f"BUS LOGIN comms {old_comms}")
    check("旧凭据重放失败", "拒绝" in (r or ""), (r or "")[:80])

    # 重新打通全链也不再发第二次组合分。
    before = sum(p for _, p in awards)
    satbus.REGISTRY.mark_payload(TEAM, SAT)
    satbus.handle_command(TEAM, SAT, f"BUS LOGIN comms {bus.comms_token}")
    satbus.handle_command(TEAM, SAT, f"BUS LOGIN adcs {bus.adcs_token}")
    check("组合分不可重复刷取", sum(p for _, p in awards) == before,
          f"before={before} after={sum(p for _, p in awards)}")

    # 蓝军模块在 contain 阶段确实会摘桥。
    bus2, _ = fresh()
    satbus.REGISTRY.mark_payload(TEAM, SAT)
    # 指向误差吃穿余量 → 蓝军判 ALERT（WATCH 不启动 FDIR 时钟）。
    bus2.pointing_error_deg = 8.0
    satblue.REGISTRY._row((TEAM, SAT)).update({
        "threat": "ALERT", "detected_at": 1.0, "contained": False, "recovered": False,
    })
    import time as _time
    import app.config as config
    old_mode = config.BLUE_MODE
    config.BLUE_MODE = "hard"
    try:
        satblue.REGISTRY._row((TEAM, SAT))["detected_at"] = (
            _time.time() - config.BLUE_CONTAIN_SEC - 1.0
        )
        satblue.REGISTRY.tick()
        check("蓝军遏制自动触发级联隔离", bus2.chain_isolated, bus2.last_action)
    finally:
        config.BLUE_MODE = old_mode
        satblue.REGISTRY._rows.pop((TEAM, SAT), None)

    bad = [name for ok, name in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
