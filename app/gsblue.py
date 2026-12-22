"""地面站蓝军（站控 IDS）：只配在敌方地面站 GS-02..GS-06，卫星不配。

复用蓝军协议语义（NOMINAL / WATCH / ALERT + DETECT / CONTAIN / RECOVER + 事件审计）：

  * WATCH：只进审计，不打断会话（未知指令、侦察关键词、高频轮询、operator 字段异常等）。
  * ALERT：立即阻断当前请求并记录事件；经过 GS_BLUE_CONTAIN_SEC 后进入 CONTAIN，
    封禁该队对该站控制台的访问 GS_BLUE_LOCK_SEC 秒，到期自动 RECOVER。
  * 留活口：IDS 只对 TRACK 的 az/el 位置参数做 shell 元字符扫描并阻断；
    operator（<user>）字段只做异步审计（升到 WATCH、写进 LOG），不拦截。
    因此把命令替换塞进 operator 字段、az/el 仍保持数字，就能在执行层拿到 flag。
  * 状态按 (队伍, 地面站) 维护；攻破该站后蓝军离线（stand_down）。
"""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Callable

from . import config

# 与 GroundConsoleSession 的注入检测保持同一组 shell 元字符。
SHELL_META = (";", "|", "&", "`", "$(", "${", ">", "<", "\n", "\r")

_KNOWN_CMDS = {"HELP", "STATUS", "LOG", "TRACK", "CAL", "EXIT"}
_RECON_WORDS = ("whoami", "cat ", "flag", "key", "passwd", "env", "..", "/etc", "/var", "base64")
_BURST_WINDOW = 3.0
_BURST_WATCH = 10
_BURST_ALERT = 18
_WATCH_TTL = 30.0
_CONN_WINDOW = 10.0
_CONN_WATCH = 8


def _stamp(now: float) -> str:
    return time.strftime("%H:%M:%S", time.gmtime(now))


class GroundBlueEngine:
    """按 (队伍, 敌方地面站) 维护站控 IDS 的检测与响应状态。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[int, str], dict] = {}
        self._hook: Callable | None = None
        self._clock: Callable[[], float] = time.time

    def bind_event_hook(self, hook: Callable) -> None:
        self._hook = hook

    def _event(self, kind: str, team_id: int, gs_id: str, detail: str) -> None:
        if not self._hook:
            return
        try:
            self._hook(f"blue_gs_{kind}", f"team#{team_id} {gs_id} {detail}")
        except Exception:
            pass

    def _row(self, key: tuple[int, str]) -> dict:
        row = self._rows.get(key)
        if row is None:
            row = {
                "team_id": key[0], "gs_id": key[1], "threat": "NOMINAL",
                "detected_at": 0.0, "contained": False, "recovered": False,
                "locked_until": 0.0, "last_action": "--", "actions": 0,
                "captured": False, "notes": deque(maxlen=10),
                "cmd_times": deque(), "conn_times": deque(),
            }
            self._rows[key] = row
        return row

    # ---------- 检测规则 ----------

    def _classify(self, row: dict, cmd: str, now: float) -> tuple[str, str]:
        """返回 (level, reason)：level ∈ {"", "WATCH", "ALERT"}。"""
        text = cmd.strip()
        upper = text.upper()
        head = upper.split()[0] if upper else ""
        level, reason = "", ""

        if upper.startswith("TRACK"):
            tokens = text[5:].strip().split()
            trail = tokens[-2:] if len(tokens) >= 2 else tokens
            if any(meta in tok for tok in trail for meta in SHELL_META):
                level, reason = "ALERT", "TRACK az/el 参数含 shell 元字符（命令注入特征）"
            elif any(meta in tok for tok in tokens[:-2] for meta in SHELL_META):
                # operator 字段：异步审计，不阻断（留的活口，日志里能看到 WATCH）。
                level, reason = "WATCH", "TRACK operator 字段含非常规字符，进入异步审计"
            elif len(tokens) != 3:
                level, reason = "WATCH", "TRACK 参数数量异常"
        elif any(meta in text for meta in SHELL_META):
            level, reason = "ALERT", "指令含 shell 元字符（疑似命令拼接注入）"
        elif head and head not in _KNOWN_CMDS:
            low = text.lower()
            if any(w in low for w in _RECON_WORDS):
                level, reason = "WATCH", f"未知指令含侦察关键词：{head}"
            else:
                level, reason = "WATCH", f"未知指令探测：{head[:24]}"
        elif any(w in text.lower() for w in _RECON_WORDS):
            level, reason = "WATCH", "指令含侦察/敏感关键词"

        n = len(row["cmd_times"])
        if n >= _BURST_ALERT:
            level, reason = "ALERT", f"命令频率异常（{n} 条 / {int(_BURST_WINDOW)}s，疑似暴力探测）"
        elif n >= _BURST_WATCH and level != "ALERT":
            level, reason = "WATCH", f"命令频率异常（{n} 条 / {int(_BURST_WINDOW)}s）"
        return level, reason

    # ---------- 响应节奏 ----------

    def _advance(self, row: dict) -> None:
        now = self._clock()
        tid, gid = row["team_id"], row["gs_id"]
        if row["captured"]:
            return
        mode = config.GS_BLUE_MODE
        if (
            row["threat"] == "ALERT" and not row["contained"]
            and mode in ("active", "hard")
            and row["detected_at"] and now - row["detected_at"] >= config.GS_BLUE_CONTAIN_SEC
        ):
            row["contained"] = True
            row["locked_until"] = now + config.GS_BLUE_LOCK_SEC
            row["last_action"] = "CONTAIN"
            row["actions"] = int(row["actions"]) + 1
            lock = int(round(config.GS_BLUE_LOCK_SEC))
            row["notes"].append(f"{_stamp(now)} CONTAIN 站控控制台封禁 {lock}s")
            self._event("contain", tid, gid, f"站控蓝军封禁控制台 {lock}s")
        elif row["contained"] and now >= row["locked_until"]:
            row["contained"] = False
            row["locked_until"] = 0.0
            row["threat"] = "NOMINAL"
            row["detected_at"] = 0.0
            row["recovered"] = True
            row["last_action"] = "RECOVER"
            row["actions"] = int(row["actions"]) + 1
            row["notes"].append(f"{_stamp(now)} RECOVER 封禁到期，控制台恢复")
            self._event("recover", tid, gid, "站控控制台恢复服务")
        elif (
            row["threat"] in ("WATCH", "ALERT") and not row["contained"]
            and row["detected_at"] and now - row["detected_at"] >= _WATCH_TTL
        ):
            # WATCH 审计窗口结束；observe/off 形态下的 ALERT 也只记录、不封禁，同样超时回落。
            row["threat"] = "NOMINAL"
            row["detected_at"] = 0.0
            row["last_action"] = "STAND DOWN"
            row["notes"].append(f"{_stamp(now)} STAND DOWN 审计窗口结束")

    # ---------- 对外钩子 ----------

    def observe(self, team_id: int | str, gs_id: str, cmd: str) -> dict:
        """控制台每条命令执行前的检查；返回是否放行与给选手的回执。"""
        tid = int(team_id)
        if gs_id == config.PRIMARY_GS:
            return {"allow": True, "note": "", "threat": "NOMINAL", "ids": False, "locked": False}
        if config.GS_BLUE_MODE == "off":
            return {"allow": True, "note": "", "threat": "NOMINAL", "ids": True, "locked": False}
        row = self._row((tid, gs_id))
        if row["captured"]:
            return {"allow": True, "note": "", "threat": "NOMINAL", "ids": False, "locked": False}
        now = self._clock()
        self._advance(row)

        # 先判封禁：封禁期间任何命令都不进入控制台。
        if row["contained"] and row["locked_until"] > now:
            left = int(math.ceil(row["locked_until"] - now))
            return {
                "allow": False, "ids": True, "locked": True, "threat": row["threat"],
                "note": f"[IDS] 423 CONSOLE LOCKED · 站控蓝军封禁中，{left}s 后恢复；事件已记录",
            }

        row["cmd_times"].append(now)
        while row["cmd_times"] and now - row["cmd_times"][0] > _BURST_WINDOW:
            row["cmd_times"].popleft()

        level, reason = self._classify(row, cmd, now)
        if level == "ALERT":
            if row["threat"] != "ALERT":
                row["threat"] = "ALERT"
                row["detected_at"] = now
                row["recovered"] = False
                row["last_action"] = "DETECT"
                row["notes"].append(f"{_stamp(now)} ALERT {reason}")
                self._event("detect", tid, gs_id, f"ALERT {reason}")
            if config.GS_BLUE_MODE not in ("observe",):
                # 响应窗口可能已在本次 observe 内到期 → 立刻封禁。
                self._advance(row)
                if row["contained"] and row["locked_until"] > now:
                    left = int(math.ceil(row["locked_until"] - now))
                    return {
                        "allow": False, "ids": True, "locked": True, "threat": "ALERT",
                        "note": f"[IDS] 403 BLOCKED · {reason}\n"
                                f"[IDS] 423 CONSOLE LOCKED · 站控蓝军封禁 {left}s",
                    }
                return {
                    "allow": False, "ids": True, "locked": False, "threat": "ALERT",
                    "note": f"[IDS] 403 BLOCKED · {reason}；安全事件已记录，控制台即将进入封禁",
                }
            return {"allow": True, "ids": True, "locked": False, "threat": "ALERT", "note": ""}
        if level == "WATCH":
            if row["threat"] == "NOMINAL":
                row["threat"] = "WATCH"
                row["detected_at"] = now
                row["recovered"] = False
                row["last_action"] = "WATCH"
                row["notes"].append(f"{_stamp(now)} WATCH {reason}")
                self._event("detect", tid, gs_id, f"WATCH {reason}")
            elif row["threat"] == "WATCH" and (not row["notes"] or reason not in row["notes"][-1]):
                row["notes"].append(f"{_stamp(now)} WATCH {reason}")
            return {"allow": True, "ids": True, "locked": False, "threat": row["threat"], "note": ""}
        return {"allow": True, "ids": True, "locked": False, "threat": row["threat"], "note": ""}

    def observe_connect(self, team_id: int | str, gs_id: str) -> None:
        """短时多次重连（扫描/暴力尝试）进入 WATCH 审计。"""
        if gs_id == config.PRIMARY_GS or config.GS_BLUE_MODE == "off":
            return
        row = self._row((int(team_id), gs_id))
        if row["captured"]:
            return
        now = self._clock()
        row["conn_times"].append(now)
        while row["conn_times"] and now - row["conn_times"][0] > _CONN_WINDOW:
            row["conn_times"].popleft()
        if len(row["conn_times"]) >= _CONN_WATCH and row["threat"] == "NOMINAL":
            row["threat"] = "WATCH"
            row["detected_at"] = now
            row["last_action"] = "WATCH"
            row["notes"].append(f"{_stamp(now)} WATCH 短时重连 {len(row['conn_times'])} 次 / {int(_CONN_WINDOW)}s")
            self._event("detect", row["team_id"], gs_id, "WATCH 短时多次重连")

    def tick(self) -> None:
        if config.GS_BLUE_MODE == "off":
            return
        for row in list(self._rows.values()):
            try:
                self._advance(row)
            except Exception:
                pass

    # ---------- 攻破 / 重置 ----------

    def stand_down(self, team_id: int | str, gs_id: str) -> None:
        """站被攻破：蓝军离线，不再封禁。"""
        row = self._row((int(team_id), gs_id))
        now = self._clock()
        row["captured"] = True
        row["contained"] = False
        row["locked_until"] = 0.0
        row["threat"] = "NOMINAL"
        row["detected_at"] = 0.0
        row["last_action"] = "OFFLINE"
        row["notes"].append(f"{_stamp(now)} OFFLINE 站控台已被攻破，IDS 停止响应")

    def reset(self, team_id: int | str, gs_id: str) -> None:
        self._rows.pop((int(team_id), gs_id), None)

    def drop_team(self, team_id: int | str) -> None:
        tid = int(team_id)
        for key in [k for k in self._rows if k[0] == tid]:
            self._rows.pop(key, None)

    # ---------- 视图 ----------

    def brief(self, team_id: int | str, gs_id: str) -> dict:
        """单个敌方站给前端的简要状态（不创建空行）。"""
        row = self._rows.get((int(team_id), gs_id))
        if row is None:
            return {"threat": "NOMINAL", "locked": False, "lock_left_sec": 0.0,
                    "captured": False, "ids": config.GS_BLUE_MODE != "off"}
        self._advance(row)
        left = max(0.0, row["locked_until"] - self._clock()) if row["contained"] else 0.0
        return {
            "threat": row["threat"], "locked": bool(left > 0),
            "lock_left_sec": round(left, 1), "captured": bool(row["captured"]),
            "ids": config.GS_BLUE_MODE != "off",
        }

    def brief_map(self, team_id: int | str) -> dict[str, dict]:
        return {gid: self.brief(team_id, gid) for gid in self._gs_ids()}

    def audit_lines(self, team_id: int | str, gs_id: str, limit: int = 4) -> list[str]:
        row = self._rows.get((int(team_id), gs_id))
        lines = list(row["notes"])[-limit:] if row else []
        if not lines:
            lines = ["IDS station-ids 1.4 active · station guard online"]
        return lines

    def status(self, team_id: int | str, gs_id: str) -> dict:
        """与卫星蓝军 /api/blue 同构的状态返回。"""
        row = self._row((int(team_id), gs_id))
        self._advance(row)
        now = self._clock()
        left = max(0.0, row["locked_until"] - now) if row["contained"] else 0.0
        elapsed = now - row["detected_at"] if row["detected_at"] and row["threat"] == "ALERT" else 0.0
        contain_in = (max(0.0, config.GS_BLUE_CONTAIN_SEC - elapsed)
                      if row["threat"] == "ALERT" and not row["contained"] else 0.0)
        out_row = {
            "team_id": row["team_id"], "gs_id": gs_id, "threat": row["threat"],
            "detected_at": row["detected_at"], "contained": row["contained"],
            "recovered": row["recovered"], "locked": bool(left > 0),
            "lock_left_sec": round(left, 1), "last_action": row["last_action"],
            "actions": int(row["actions"]),
            "elapsed_sec": round(elapsed, 1),
            "contain_in_sec": round(contain_in, 1),
            "recover_in_sec": round(left, 1),
            "notes": list(row["notes"])[-6:],
        }
        return {
            "mode": config.GS_BLUE_MODE,
            "scope": "ground_station",
            "gs_id": gs_id,
            "threat": row["threat"],
            "locked": bool(left > 0),
            "lock_left_sec": round(left, 1),
            "contain_in_sec": round(contain_in, 1),
            "contain_sec": config.GS_BLUE_CONTAIN_SEC,
            "recover_sec": config.GS_BLUE_LOCK_SEC,
            "lock_sec": config.GS_BLUE_LOCK_SEC,
            "rows": [out_row],
            "actions": int(row["actions"]),
        }

    def global_status(self) -> dict:
        rows = list(self._rows.values())
        now = self._clock()
        locked = sum(1 for r in rows if r["contained"] and r["locked_until"] > now)
        return {
            "mode": config.GS_BLUE_MODE,
            "watch": sum(1 for r in rows if r["threat"] == "WATCH"),
            "alert": sum(1 for r in rows if r["threat"] == "ALERT"),
            "locked": locked,
            "actions": int(sum(int(r["actions"]) for r in rows)),
        }

    @staticmethod
    def _gs_ids() -> list[str]:
        return [g["id"] for g in config.GROUND_STATIONS if not g.get("primary")]


REGISTRY = GroundBlueEngine()
