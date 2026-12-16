"""蓝军内核：星务自主故障检测、遏制与恢复。

红队把载荷/通信/姿控打穿之后，蓝军不是记分板上的“防守方”，而是这颗星自己的
FDIR 与看门狗：

1. 检测：三舱被接管、姿态漂移、指向吃穿余量、占领宣告进入保持窗口。
2. 遏制：打开安全模式，让“排他性”不再成立；红队必须重新关掉它。
3. 恢复：姿态复位并轮换总线凭据，旧口令与旧会话当场作废。

所有动作都写进事件审计，态势接口只暴露威胁等级与动作状态，不暴露载荷类型。
"""

from __future__ import annotations

import time
from typing import Callable

from . import bus as satbus
from . import config

SEVERITY = {"NOMINAL": 0, "WATCH": 1, "ALERT": 2}
ACTIVE_MODES = {"active", "hard"}


class BlueEngine:
    """按 (队伍, 卫星) 维护蓝军检测与响应状态，动作落在星务总线上。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[int, str], dict] = {}
        self._hook: Callable | None = None

    def bind_event_hook(self, hook: Callable) -> None:
        self._hook = hook

    def _event(self, kind: str, team_id: int, sat_id: str, detail: str) -> None:
        if not self._hook:
            return
        try:
            self._hook(f"blue_{kind}", f"team#{team_id} {sat_id} {detail}")
        except Exception:
            pass

    def _row(self, key: tuple[int, str]) -> dict:
        row = self._rows.get(key)
        if row is None:
            row = {
                "team_id": key[0], "sat_id": key[1], "threat": "NOMINAL",
                "detected_at": 0.0, "contained": False, "recovered": False,
                "last_action": "--", "actions": 0,
            }
            self._rows[key] = row
        return row

    @staticmethod
    def _capture_state(team_id: int, sat_id: str) -> str:
        try:
            from . import capture as satcapture
            row = satcapture.REGISTRY._rows.get((int(team_id), sat_id)) or {}
            return str(row.get("state", "NOMINAL"))
        except Exception:
            return "NOMINAL"

    def threat_of(self, bus) -> str:
        q = bus.quality()
        if (
            bus.state == "LOST"
            or q["link_margin_db"] < 0
            or self._capture_state(bus.team_id, bus.sat_id) in ("CONTENDING", "CAPTURED")
        ):
            return "ALERT"
        if (
            bus.payload_owned or bus.comms_stage or bus.adcs_stage
            or bus.state == "DRIFT" or q["pointing_error_deg"] > 1.5
        ):
            return "WATCH"
        return "NOMINAL"

    @staticmethod
    def _release(team_id: int, sat_id: str, reason: str) -> None:
        try:
            from . import capture as satcapture
            satcapture.REGISTRY.release(team_id, sat_id, reason)
        except Exception:
            pass

    def tick(self) -> None:
        if config.BLUE_MODE == "off":
            return
        now = time.time()
        for bus in satbus.REGISTRY.all_buses():
            key = (int(bus.team_id), bus.sat_id)
            row = self._row(key)
            threat = self.threat_of(bus)

            if threat == "NOMINAL":
                if row["threat"] != "NOMINAL":
                    row.update({
                        "threat": "NOMINAL", "detected_at": 0.0,
                        "contained": False, "recovered": False,
                        "last_action": "STAND DOWN",
                    })
                    self._event("stand_down", key[0], key[1], "威胁解除，FDIR 回到监视态")
                continue

            # WATCH 只进审计，不启动响应窗口：载荷被碰到不等于任务已经失效。
            # 真正的 FDIR 计数从 ALERT（姿态吃穿余量或占领宣告）开始。
            if threat == "WATCH":
                if row["threat"] != "WATCH":
                    self._event("detect", key[0], key[1], "WATCH")
                row.update({
                    "threat": "WATCH", "detected_at": 0.0,
                    "contained": False, "recovered": False,
                    "last_action": "WATCH",
                })
                continue

            if row["threat"] != "ALERT" or not row["detected_at"]:
                row.update({
                    "detected_at": now, "contained": False,
                    "recovered": False, "threat": "ALERT",
                    "last_action": "DETECT",
                })
                self._event("detect", key[0], key[1], "ALERT")
            else:
                row["threat"] = "ALERT"

            elapsed = now - float(row["detected_at"])
            if config.BLUE_MODE not in ACTIVE_MODES:
                continue

            if not row["contained"] and elapsed >= config.BLUE_CONTAIN_SEC:
                if not bus.safe_mode:
                    bus.safe_mode = True
                    bus.last_action = "FDIR: 安全模式已由星务自主开启"
                    self._release(key[0], key[1], "blue FDIR: safe mode")
                # 级联遏制：先摘载荷桥，comms 路由与 adcs 指令同时失效；
                # 凭据要等看门狗才轮换，所以玩家看得见"上游一断、全链不通"。
                if not bus.chain_isolated:
                    bus.isolate_chain("FDIR: 载荷桥断开，通信/姿控级联隔离")
                    self._event("contain", key[0], key[1],
                                "载荷桥下线：三舱级联失效，排他性丧失")
                row["contained"] = True
                row["last_action"] = "CONTAIN"
                row["actions"] = int(row["actions"]) + 1

            if not row["recovered"] and elapsed >= config.BLUE_RECOVER_SEC:
                bus.blue_recover("FDIR: 看门狗复位并轮换总线凭据")
                self._release(key[0], key[1], "blue FDIR: watchdog recovery")
                row["recovered"] = True
                row["last_action"] = "RECOVER"
                row["actions"] = int(row["actions"]) + 1
                self._event("recover", key[0], key[1], "姿态复位，总线凭据轮换")

    def status(self, team_id: int | str, sat_id: str | None = None) -> dict:
        tid = int(team_id)
        rows = [
            dict(r) for (owner, _), r in self._rows.items()
            if owner == tid and (sat_id is None or r["sat_id"] == sat_id)
        ]
        for row in rows:
            elapsed = time.time() - float(row["detected_at"]) if row["detected_at"] else 0.0
            row["elapsed_sec"] = round(elapsed, 1)
            row["contain_in_sec"] = max(0.0, round(config.BLUE_CONTAIN_SEC - elapsed, 1))
            row["recover_in_sec"] = max(0.0, round(config.BLUE_RECOVER_SEC - elapsed, 1))
        return {
            "mode": config.BLUE_MODE,
            "contain_sec": config.BLUE_CONTAIN_SEC,
            "recover_sec": config.BLUE_RECOVER_SEC,
            "threat": rows[0]["threat"] if sat_id and rows else (
                "ALERT" if any(r["threat"] == "ALERT" for r in rows)
                else "WATCH" if any(r["threat"] == "WATCH" for r in rows)
                else "NOMINAL"
            ),
            "rows": rows,
            "actions": int(sum(int(r["actions"]) for r in rows)),
        }

    def global_status(self) -> dict:
        threats = [r["threat"] for r in self._rows.values()]
        return {
            "mode": config.BLUE_MODE,
            "watch": threats.count("WATCH"),
            "alert": threats.count("ALERT"),
            "actions": int(sum(int(r["actions"]) for r in self._rows.values())),
        }


REGISTRY = BlueEngine()
