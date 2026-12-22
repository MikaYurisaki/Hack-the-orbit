"""站控蓝军（敌方地面站 IDS）单测：不依赖服务端与真实等待。

覆盖：入口站不设防、明显注入立即阻断 → 响应窗口后封禁 → 到期恢复、
operator 字段注入只记 WATCH 且放行（留活口）、高频命令触发 ALERT、
短时重连记 WATCH、攻破后蓝军离线、重置清空状态。
"""
from __future__ import annotations

import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, gsblue  # noqa: E402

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


def main() -> int:
    old_mode, old_contain, old_lock = (config.GS_BLUE_MODE, config.GS_BLUE_CONTAIN_SEC,
                                       config.GS_BLUE_LOCK_SEC)
    config.GS_BLUE_MODE, config.GS_BLUE_CONTAIN_SEC, config.GS_BLUE_LOCK_SEC = "active", 4.0, 12.0
    try:
        now = [1000.0]
        events = []

        def engine():
            eng = gsblue.GroundBlueEngine()
            eng._clock = lambda: now[0]
            eng.bind_event_hook(lambda t, p: events.append((t, p)))
            return eng

        # 1) 入口站 GS-01 不设防
        eng = engine()
        r = eng.observe(1, "GS-01", "TRACK $(cat /var/lib/antctrl/station.key) 10 20")
        check("入口站 GS-01 不触发站控蓝军", r["allow"] is True and r["ids"] is False, r)

        # 2) 正常命令 NOMINAL
        eng = engine()
        r = eng.observe(1, "GS-02", "HELP")
        st = eng.status(1, "GS-02")
        check("正常 HELP 放行且 NOMINAL",
              r["allow"] is True and st["threat"] == "NOMINAL" and not st["locked"], st)

        # 3) 明显注入（az/el 位置）→ 立即阻断 ALERT
        eng = engine()
        r = eng.observe(1, "GS-02", "TRACK ops 10 $(cat /var/lib/antctrl/station.key)")
        check("az/el 位置注入被阻断并返回 403 BLOCKED",
              r["allow"] is False and "403 BLOCKED" in r["note"], r)
        st = eng.status(1, "GS-02")
        check("阻断后 threat=ALERT 且尚在响应窗口（未封禁）",
              st["threat"] == "ALERT" and st["locked"] is False and st["contain_in_sec"] > 0.0, st)
        # 响应窗口内任何命令仍放行？不——封禁尚未生效，但威胁保持 ALERT。
        now[0] += 4.05
        eng.tick()
        st = eng.status(1, "GS-02")
        check("响应窗口到期 → CONTAIN 封禁控制台",
              st["locked"] is True and st["lock_left_sec"] > 0 and st["rows"][0]["last_action"] == "CONTAIN", st)
        r = eng.observe(1, "GS-02", "HELP")
        check("封禁期间命令被拒（423 CONSOLE LOCKED）",
              r["allow"] is False and "423" in r["note"] and "LOCKED" in r["note"], r)
        # 到期恢复
        now[0] += 12.05
        eng.tick()
        st = eng.status(1, "GS-02")
        check("封禁到期自动 RECOVER 且回 NOMINAL",
              not st["locked"] and st["threat"] == "NOMINAL" and st["rows"][0]["last_action"] == "RECOVER", st)
        r = eng.observe(1, "GS-02", "HELP")
        check("恢复后命令放行", r["allow"] is True, r)
        check("审计事件含 detect/contain/recover",
              {"blue_gs_detect", "blue_gs_contain", "blue_gs_recover"} <= {e[0] for e in events},
              [e[0] for e in events])

        # 4) 留活口：payload 放 operator 字段、az/el 保持数字 → 只记 WATCH，放行
        eng = engine()
        r = eng.observe(1, "GS-04", "TRACK $(cat /var/lib/antctrl/station.key) 10 20")
        st = eng.status(1, "GS-04")
        check("operator 字段注入放行（留活口）",
              r["allow"] is True and st["threat"] == "WATCH" and not st["locked"], (r, st["threat"]))
        audit = "\n".join(eng.audit_lines(1, "GS-04"))
        check("operator 字段注入进入 LOG 审计（WATCH）", "operator" in audit and "WATCH" in audit, audit)
        # 反例：paylod 放在 el（最后一个参数）应被识别为 ALERT
        eng2 = engine()
        r2 = eng2.observe(1, "GS-04", "TRACK ops 10 $(cat /var/lib/antctrl/station.key)")
        check("payload 放在 el 位置（末尾参数）被阻断",
              r2["allow"] is False and "BLOCKED" in r2["note"], r2)

        # 5) 未知指令只记 WATCH，不阻断
        eng = engine()
        r = eng.observe(1, "GS-03", "SCAN")
        check("未知指令 SCAN 放行并记 WATCH",
              r["allow"] is True and eng.status(1, "GS-03")["threat"] == "WATCH")

        # 6) 高频命令（18 条 / 3s）触发 ALERT 阻断
        eng = engine()
        results = [eng.observe(1, "GS-05", f"CAL {i:02X}") for i in range(18)]
        check("高频命令触发 ALERT 并阻断",
              results[-1]["allow"] is False and "频率" in results[-1]["note"],
              results[-1])
        st = eng.status(1, "GS-05")
        check("高频触发后 threat=ALERT", st["threat"] == "ALERT", st["threat"])

        # 7) 短时多次重连记 WATCH（只审计不掐连接）
        eng = engine()
        for _ in range(8):
            eng.observe_connect(2, "GS-06")
        st = eng.status(2, "GS-06")
        check("短时重连 8 次 → WATCH 审计", st["threat"] == "WATCH" and not st["locked"], st)

        # 8) WATCH 30s 后自动回落 NOMINAL
        now[0] += 31.0
        eng.tick()
        check("WATCH 超时自动 STAND DOWN 回 NOMINAL",
              eng.status(2, "GS-06")["threat"] == "NOMINAL", eng.status(2, "GS-06")["threat"])

        # 9) 攻破后蓝军离线：不再封禁
        eng = engine()
        eng.observe(1, "GS-02", "TRACK ops 10 $(cat /var/lib/antctrl/station.key)")
        now[0] += 4.05
        eng.tick()
        check("封禁生效", eng.status(1, "GS-02")["locked"] is True)
        eng.stand_down(1, "GS-02")
        st = eng.status(1, "GS-02")
        check("攻破后蓝军离线（解锁且 last_action=OFFLINE）",
              not st["locked"] and st["rows"][0]["last_action"] == "OFFLINE", st)
        r = eng.observe(1, "GS-02", "TRACK $(cat x) 1 2")
        check("离线后命令不再被拦截", r["allow"] is True, r)

        # 10) 重置清空状态
        eng.reset(1, "GS-02")
        st = eng.status(1, "GS-02")
        check("重置后回到全新 NOMINAL 状态",
              st["threat"] == "NOMINAL" and not st["locked"] and st["actions"] == 0, st)

        # 11) brief_map 只列敌方站
        bm = eng.brief_map(1)
        check("brief_map 只包含 5 个敌方站（不含 GS-01）",
              sorted(bm) == ["GS-02", "GS-03", "GS-04", "GS-05", "GS-06"], sorted(bm))
    finally:
        config.GS_BLUE_MODE, config.GS_BLUE_CONTAIN_SEC, config.GS_BLUE_LOCK_SEC = (
            old_mode, old_contain, old_lock)

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
